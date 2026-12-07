"""Ingest unlabelled public Wikimedia photos: validate, resize, strip EXIF GPS, and blur faces/plates."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import imagehash
import numpy as np
from PIL import Image, ImageOps, UnidentifiedImageError

from common import DATA_DIR, REPORTS_DIR

UNLABELLED_DIR = DATA_DIR / "unlabelled_candidates"
INGESTED_DIR = DATA_DIR / "ingested_public"
MAX_LONG_EDGE = 1280


def _load_cascades() -> tuple[list[cv2.CascadeClassifier], list[cv2.CascadeClassifier]]:
    """Load OpenCV Haar cascades for faces and licence plates if shipped in cv2.data."""
    hc_dir = Path(getattr(cv2.data, "haarcascades", ""))
    face_cascades: list[cv2.CascadeClassifier] = []
    plate_cascades: list[cv2.CascadeClassifier] = []

    for name in ("haarcascade_frontalface_default.xml", "haarcascade_profileface.xml"):
        p = hc_dir / name
        if p.exists():
            clf = cv2.CascadeClassifier(str(p))
            if not clf.empty():
                face_cascades.append(clf)

    for name in ("haarcascade_russian_plate_number.xml", "haarcascade_licence_plate_rus_16stages.xml"):
        p = hc_dir / name
        if p.exists():
            clf = cv2.CascadeClassifier(str(p))
            if not clf.empty():
                plate_cascades.append(clf)

    return face_cascades, plate_cascades


def blur_regions(
    bgr: np.ndarray,
    boxes: list[tuple[int, int, int, int]],
    pad_ratio: float = 0.1,
) -> np.ndarray:
    """Apply strong Gaussian blur to each `(x, y, w, h)` bounding region in place on a copy."""
    if not boxes:
        return bgr
    out = bgr.copy()
    img_h, img_w = out.shape[:2]
    for x, y, w, h in boxes:
        px = int(w * pad_ratio)
        py = int(h * pad_ratio)
        x1 = max(0, x - px)
        y1 = max(0, y - py)
        x2 = min(img_w, x + w + px)
        y2 = min(img_h, y + h + py)
        if x2 <= x1 or y2 <= y1:
            continue
        roi = out[y1:y2, x1:x2]
        k = max(21, ((min(x2 - x1, y2 - y1) // 3) | 1))
        out[y1:y2, x1:x2] = cv2.GaussianBlur(roi, (k, k), 0)
    return out


def apply_privacy_redaction(
    rgb_img: Image.Image,
    face_cascades: list[cv2.CascadeClassifier],
    plate_cascades: list[cv2.CascadeClassifier],
) -> tuple[Image.Image, int, int]:
    """Blur detected faces and licence plates and return `(clean_rgb_image, faces_count, plates_count)`."""
    arr_rgb = np.asarray(rgb_img, dtype=np.uint8)
    bgr = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2BGR)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)

    face_boxes: list[tuple[int, int, int, int]] = []
    for clf in face_cascades:
        dets = clf.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=5, minSize=(28, 28))
        for x, y, w, h in dets:
            face_boxes.append((int(x), int(y), int(w), int(h)))

    plate_boxes: list[tuple[int, int, int, int]] = []
    for clf in plate_cascades:
        dets = clf.detectMultiScale(gray, scaleFactor=1.12, minNeighbors=4, minSize=(40, 14))
        for x, y, w, h in dets:
            plate_boxes.append((int(x), int(y), int(w), int(h)))

    if face_boxes or plate_boxes:
        bgr = blur_regions(bgr, face_boxes + plate_boxes)
    clean_rgb = Image.fromarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    return clean_rgb, len(face_boxes), len(plate_boxes)


def resize_long_edge(img: Image.Image, max_long_edge: int = MAX_LONG_EDGE) -> tuple[Image.Image, bool]:
    """Downscale image preserving aspect ratio when longest edge exceeds `max_long_edge`."""
    w, h = img.size
    long_edge = max(w, h)
    if long_edge <= max_long_edge:
        return img, False
    scale = max_long_edge / float(long_edge)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    return img.resize((new_w, new_h), Image.Resampling.LANCZOS), True


def strip_exif_and_save_jpeg(rgb_img: Image.Image, dest_path: Path, quality: int = 92) -> None:
    """Save clean pixel buffer without EXIF/GPS/XMP metadata."""
    clean = Image.new("RGB", rgb_img.size)
    clean.paste(rgb_img)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    clean.save(dest_path, format="JPEG", quality=quality)


def _derive_session_key(rec: dict[str, Any]) -> str:
    """Build capture-session key from Wikimedia uploader + capture date (or URL fallback)."""
    author = re.sub(r"\W+", "_", str(rec.get("author") or "unknown").lower()).strip("_")[:32]
    date_raw = str((rec.get("event_metadata") or {}).get("date_time_original") or "")
    date_prefix = date_raw[:10] if re.match(r"^\d{4}[-:]\d{2}[-:]\d{2}", date_raw) else ""
    if date_prefix and author != "unknown":
        return f"wiki_{author}_{date_prefix}"
    return ""


def ingest_public_candidates(
    *,
    unlabelled_dir: Path = UNLABELLED_DIR,
    ingested_dir: Path = INGESTED_DIR,
    max_long_edge: int = MAX_LONG_EDGE,
    reports_dir: Path = REPORTS_DIR,
) -> dict[str, Any]:
    """Validate, strip EXIF GPS, privacy-blur, deduplicate exact copies, and group ingested Wikimedia photos."""
    manifest_in = unlabelled_dir / "manifest.jsonl"
    if not manifest_in.exists():
        raise FileNotFoundError(f"Missing unlabelled manifest: {manifest_in}")

    face_cascades, plate_cascades = _load_cascades()
    rows = [json.loads(line) for line in manifest_in.read_text(encoding="utf-8").splitlines() if line.strip()]

    ingested_images_dir = ingested_dir / "images"
    ingested_images_dir.mkdir(parents=True, exist_ok=True)

    seen_source_shas: set[str] = set()
    kept_records: list[dict[str, Any]] = []
    skipped_missing_or_corrupt = 0
    skipped_duplicate = 0
    resized_count = 0
    total_faces_blurred = 0
    total_plates_blurred = 0
    bucket_counts: dict[str, int] = defaultdict(int)

    # First pass for pHash + capture session grouping
    session_groups: dict[str, str] = {}
    phash_index: list[tuple[int, imagehash.ImageHash]] = []

    for rec in rows:
        rel = rec.get("local_path")
        if not rel:
            skipped_missing_or_corrupt += 1
            continue
        rel_p = Path(str(rel))
        candidates = [
            unlabelled_dir.parent.parent / rel_p,
            unlabelled_dir.parent / rel_p,
            unlabelled_dir / rel_p,
            DATA_DIR.parent / rel_p,
        ]
        src_path = next((p for p in candidates if p.exists()), rel_p)
        if not src_path.exists():
            skipped_missing_or_corrupt += 1
            continue

        src_sha = rec.get("sha256") or hashlib.sha256(src_path.read_bytes()).hexdigest()
        if src_sha in seen_source_shas:
            skipped_duplicate += 1
            continue

        try:
            with Image.open(src_path) as im:
                im.load()
                rgb = ImageOps.exif_transpose(im).convert("RGB")
        except (UnidentifiedImageError, OSError, ValueError):
            skipped_missing_or_corrupt += 1
            continue

        rgb, was_resized = resize_long_edge(rgb, max_long_edge=max_long_edge)
        if was_resized:
            resized_count += 1

        redacted_rgb, faces_n, plates_n = apply_privacy_redaction(rgb, face_cascades, plate_cascades)
        total_faces_blurred += faces_n
        total_plates_blurred += plates_n

        bucket = str(rec.get("bucket") or "misc")
        out_name = f"{bucket}__{Path(src_path.name).stem}.jpg"
        out_path = ingested_images_dir / bucket / out_name
        strip_exif_and_save_jpeg(redacted_rgb, out_path)

        ing_sha = hashlib.sha256(out_path.read_bytes()).hexdigest()
        ph_obj = imagehash.phash(redacted_rgb)

        # Assign group from near-duplicate pHash <= 6, Wikimedia capture session, or unique hash
        group_id = ""
        for prev_i, prev_ph in phash_index:
            if (ph_obj - prev_ph) <= 6:
                group_id = kept_records[prev_i]["image_group"]
                break
        if not group_id:
            sess_key = _derive_session_key(rec)
            if sess_key:
                if sess_key not in session_groups:
                    session_groups[sess_key] = f"wiki_grp_{len(session_groups) + 1:05d}"
                group_id = session_groups[sess_key]
            else:
                group_id = f"wiki_grp_{len(kept_records) + len(session_groups) + 1:05d}"

        phash_index.append((len(kept_records), ph_obj))
        seen_source_shas.add(src_sha)
        bucket_counts[bucket] += 1

        loc_meta = dict(rec.get("location_metadata") or {})
        loc_meta.pop("gps_latitude", None)
        loc_meta.pop("gps_longitude", None)
        loc_meta["exif_gps_stripped"] = True

        ingested_rel = (
            str(out_path.relative_to(ingested_dir.parent)).replace("\\", "/")
            if out_path.is_relative_to(ingested_dir.parent)
            else str(out_path).replace("\\", "/")
        )

        kept_records.append(
            {
                "id": f"{bucket}__{Path(src_path.name).stem}",
                "source_id": f"wikimedia_{bucket}",
                "image_file": f"{bucket}/{out_name}",
                "ingested_path": ingested_rel,
                "bucket": bucket,
                "candidate_category": rec.get("candidate_category"),
                "is_contrast": bool(rec.get("is_contrast")),
                "annotation_status": rec.get("annotation_status", "unlabelled_candidate"),
                "confirmed_negative": False,
                "source_url": rec.get("source_url"),
                "original_file_url": rec.get("original_file_url"),
                "author": rec.get("author"),
                "credit": rec.get("credit"),
                "license": rec.get("license"),
                "attribution": rec.get("attribution"),
                "event_metadata": rec.get("event_metadata"),
                "location_metadata": loc_meta,
                "source_sha256": src_sha,
                "ingested_sha256": ing_sha,
                "phash": str(ph_obj),
                "image_group": group_id,
                "width": redacted_rgb.size[0],
                "height": redacted_rgb.size[1],
                "privacy_redaction": {
                    "exif_stripped": True,
                    "resized": was_resized,
                    "faces_blurred": faces_n,
                    "plates_blurred": plates_n,
                },
            }
        )

    manifest_out = ingested_dir / "manifest.jsonl"
    manifest_out.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in kept_records) + ("\n" if kept_records else ""),
        encoding="utf-8",
    )

    summary = {
        "total_input_candidates": len(rows),
        "ingested_count": len(kept_records),
        "unique_image_groups": len({r["image_group"] for r in kept_records}),
        "skipped_missing_or_corrupt": skipped_missing_or_corrupt,
        "skipped_duplicate": skipped_duplicate,
        "resized_gt_1280": resized_count,
        "total_faces_blurred": total_faces_blurred,
        "total_plates_blurred": total_plates_blurred,
        "bucket_counts": dict(bucket_counts),
        "exif_gps_stripped_all": True,
    }
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "ingested_public_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest, strip EXIF GPS, and privacy-redact Wikimedia candidates.")
    parser.add_argument("--unlabelled-dir", type=Path, default=UNLABELLED_DIR)
    parser.add_argument("--ingested-dir", type=Path, default=INGESTED_DIR)
    parser.add_argument("--max-long-edge", type=int, default=MAX_LONG_EDGE)
    args = parser.parse_args()
    summary = ingest_public_candidates(
        unlabelled_dir=args.unlabelled_dir,
        ingested_dir=args.ingested_dir,
        max_long_edge=args.max_long_edge,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
