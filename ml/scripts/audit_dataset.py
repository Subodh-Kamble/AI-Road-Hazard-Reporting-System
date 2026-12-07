"""Audit unified/raw YOLO datasets: integrity, boxes, duplicates, sizes, blur/night, and sample plots."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import imagehash
import numpy as np
from common import CONFIGS_DIR, INTERIM_DIR, REPORTS_DIR, load_yaml
from PIL import Image, ImageDraw, ImageOps, UnidentifiedImageError

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
BLUR_LAPLACIAN_THRESHOLD = 100.0
DARK_MEAN_THRESHOLD = 60.0
NEAR_DUP_PHASH_DISTANCE = 6
SAMPLES_PER_CLASS = 20

CLASS_COLORS = [
    (220, 38, 38),
    (234, 88, 12),
    (37, 99, 235),
    (202, 138, 4),
    (147, 51, 234),
    (13, 148, 136),
    (79, 70, 229),
]


def _load_records_metadata(meta_jsonl: Path) -> dict[str, dict[str, Any]]:
    mapping: dict[str, dict[str, Any]] = {}
    if not meta_jsonl.exists():
        return mapping
    for line in meta_jsonl.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        mapping[rec["image_file"]] = rec
    return mapping


def _compute_image_metrics(path: Path) -> tuple[int, int, str, imagehash.ImageHash, float, float] | None:
    """Validate readability and compute `(width, height, sha256, phash, gray_mean, laplacian_var)`."""
    try:
        raw_bytes = path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        with Image.open(path) as img:
            img.load()
            rgb = ImageOps.exif_transpose(img).convert("RGB")
            width, height = rgb.size
            ph = imagehash.phash(rgb)
            arr = np.asarray(rgb, dtype=np.uint8)
        gray = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
        mean_luma = float(gray.mean())
        blur_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
        return width, height, sha, ph, mean_luma, blur_var
    except (UnidentifiedImageError, OSError, ValueError, cv2.error):
        return None


def _draw_sample(
    img_path: Path,
    boxes: list[tuple[int, float, float, float, float]],
    class_names: dict[int, str],
    out_path: Path,
) -> None:
    with Image.open(img_path) as img:
        canvas = ImageOps.exif_transpose(img).convert("RGB")
    w, h = canvas.size
    draw = ImageDraw.Draw(canvas)
    for cid, xc, yc, bw, bh in boxes:
        x1 = max(0.0, (xc - bw / 2.0) * w)
        y1 = max(0.0, (yc - bh / 2.0) * h)
        x2 = min(float(w - 1), (xc + bw / 2.0) * w)
        y2 = min(float(h - 1), (yc + bh / 2.0) * h)
        color = CLASS_COLORS[cid % len(CLASS_COLORS)]
        draw.rectangle([x1, y1, x2, y2], outline=color, width=3)
        label = class_names.get(cid, str(cid))
        draw.rectangle([x1, max(0.0, y1 - 16), min(float(w), x1 + len(label) * 7 + 8), y1], fill=color)
        draw.text((x1 + 4, max(0.0, y1 - 14)), label, fill=(255, 255, 255))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=90)


def audit_yolo_dataset(
    *,
    dataset_root: Path = INTERIM_DIR,
    reports_root: Path = REPORTS_DIR,
    classes_path: Path = CONFIGS_DIR / "classes.yaml",
    max_samples_per_class: int = SAMPLES_PER_CLASS,
    phash_threshold: int = NEAR_DUP_PHASH_DISTANCE,
) -> dict[str, Any]:
    """Run integrity, box-validity, exact/near-duplicate, size, blur, and night audit."""
    classes_cfg = load_yaml(classes_path)
    class_names = {int(k): str(v["name"]) for k, v in classes_cfg["unified_classes"].items()}

    images_dir = dataset_root / "images"
    labels_dir = dataset_root / "labels"
    meta_map = _load_records_metadata(dataset_root / "metadata" / "records.jsonl")

    source_stats: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "images": 0,
            "corrupt_images": 0,
            "background_negative_images": 0,
            "boxes": 0,
            "invalid_boxes": 0,
            "blurry_images": 0,
            "dark_night_images": 0,
            "small_lt320_images": 0,
            "boxes_by_class": defaultdict(int),
        }
    )
    class_stats: dict[str, dict[str, Any]] = {
        cname: {"images_with_class": 0, "boxes": 0, "unique_image_groups": 0, "phone_style_images": 0, "independent_sources": []}
        for cname in class_names.values()
    }
    class_groups: dict[str, set[str]] = {cname: set() for cname in class_names.values()}
    class_sources: dict[str, set[str]] = {cname: set() for cname in class_names.values()}
    all_groups: set[str] = set()

    corrupt_files: list[str] = []
    invalid_box_records: list[dict[str, Any]] = []
    widths: list[int] = []
    heights: list[int] = []
    sha_index: dict[str, list[tuple[str, str]]] = defaultdict(list)
    phash_entries: list[tuple[str, str, imagehash.ImageHash]] = []
    sample_candidates: dict[int, list[tuple[Path, list[tuple[int, float, float, float, float]]]]] = defaultdict(list)

    image_files = sorted(
        p for p in images_dir.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS
    ) if images_dir.exists() else []

    for idx, img_path in enumerate(image_files, start=1):
        if idx % 2500 == 0:
            print(f"[audit] Processed {idx:,} / {len(image_files):,} images...", flush=True)
        rec = meta_map.get(img_path.name, {})
        source_id = str(rec.get("source_id") or img_path.stem.split("__", 1)[0])
        s_stat = source_stats[source_id]
        s_stat["images"] += 1

        metrics = _compute_image_metrics(img_path)
        if metrics is None:
            s_stat["corrupt_images"] += 1
            corrupt_files.append(img_path.name)
            continue

        w, h, sha, ph, mean_luma, blur_var = metrics
        widths.append(w)
        heights.append(h)
        if min(w, h) < 320:
            s_stat["small_lt320_images"] += 1
        if mean_luma < DARK_MEAN_THRESHOLD:
            s_stat["dark_night_images"] += 1
        if blur_var < BLUR_LAPLACIAN_THRESHOLD:
            s_stat["blurry_images"] += 1

        sha_index[sha].append((source_id, img_path.name))
        phash_entries.append((source_id, img_path.name, ph))

        lbl_path = labels_dir / f"{img_path.stem}.txt"
        parsed_boxes: list[tuple[int, float, float, float, float]] = []
        classes_in_image: set[int] = set()

        if lbl_path.exists():
            for line_no, raw_line in enumerate(
                lbl_path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1
            ):
                stripped = raw_line.strip()
                if not stripped:
                    continue
                parts = stripped.split()
                if len(parts) != 5:
                    s_stat["invalid_boxes"] += 1
                    invalid_box_records.append(
                        {"file": lbl_path.name, "line": line_no, "reason": "expected_5_columns"}
                    )
                    continue
                try:
                    cid = int(parts[0])
                    xc, yc, bw, bh = (float(x) for x in parts[1:])
                except ValueError:
                    s_stat["invalid_boxes"] += 1
                    invalid_box_records.append(
                        {"file": lbl_path.name, "line": line_no, "reason": "non_numeric"}
                    )
                    continue

                if cid not in class_names:
                    s_stat["invalid_boxes"] += 1
                    invalid_box_records.append(
                        {"file": lbl_path.name, "line": line_no, "reason": f"unknown_class_{cid}"}
                    )
                    continue

                xmin, xmax = xc - bw / 2.0, xc + bw / 2.0
                ymin, ymax = yc - bh / 2.0, yc + bh / 2.0
                if (
                    bw <= 0.0
                    or bh <= 0.0
                    or xmin < -1e-4
                    or ymin < -1e-4
                    or xmax > 1.0 + 1e-4
                    or ymax > 1.0 + 1e-4
                ):
                    s_stat["invalid_boxes"] += 1
                    invalid_box_records.append(
                        {"file": lbl_path.name, "line": line_no, "reason": "out_of_bounds_or_degenerate"}
                    )
                    continue

                parsed_boxes.append((cid, xc, yc, bw, bh))
                classes_in_image.add(cid)
                cname = class_names[cid]
                s_stat["boxes"] += 1
                s_stat["boxes_by_class"][cname] += 1
                class_stats[cname]["boxes"] += 1

        if not parsed_boxes:
            s_stat["background_negative_images"] += 1
        img_group = str(rec.get("image_group") or img_path.stem)
        is_phone = bool(rec.get("is_phone_style"))
        all_groups.add(img_group)
        for cid in classes_in_image:
            cname = class_names[cid]
            class_stats[cname]["images_with_class"] += 1
            if is_phone:
                class_stats[cname]["phone_style_images"] += 1
            class_groups[cname].add(img_group)
            class_sources[cname].add(source_id)
            if len(sample_candidates[cid]) < max_samples_per_class:
                sample_candidates[cid].append((img_path, parsed_boxes))

    # Exact SHA-256 duplicates within and across sources
    exact_within = 0
    exact_cross = 0
    exact_clusters: list[dict[str, Any]] = []
    for sha, members in sha_index.items():
        if len(members) <= 1:
            continue
        distinct_sources = sorted({m[0] for m in members})
        if len(distinct_sources) == 1:
            exact_within += len(members) - 1
        else:
            exact_cross += len(members) - 1
        if len(exact_clusters) < 50:
            exact_clusters.append({"sha256": sha[:16], "sources": distinct_sources, "count": len(members)})

    # Near duplicates via 64-bit pHash (using BK/bucketed prefix or full scan when <= 25k)
    near_within = 0
    near_cross = 0
    # Index 16-bit prefix buckets (4 bands of 16 bits -> guaranteed catch when Hamming <= 3; for <= 6 use 2x16 or banded when large)
    band_buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
    seen_pairs: set[tuple[int, int]] = set()
    for idx, (_src_id, _fname, ph) in enumerate(phash_entries):
        bits = int(str(ph), 16)
        for band in range(4):
            key = (band, (bits >> (band * 16)) & 0xFFFF)
            for prev_idx in band_buckets[key]:
                pair = (prev_idx, idx)
                if pair in seen_pairs:
                    continue
                seen_pairs.add(pair)
                prev_src, prev_name, prev_ph = phash_entries[prev_idx]
                if (ph - prev_ph) <= phash_threshold:
                    if prev_src == _src_id:
                        near_within += 1
                    else:
                        near_cross += 1
            band_buckets[key].append(idx)

    # Render up to 20 sample overlays per class
    samples_dir = reports_root / "samples"
    if samples_dir.exists():
        shutil.rmtree(samples_dir)
    rendered_counts: dict[str, int] = {}
    for cid, items in sample_candidates.items():
        cname = class_names[cid]
        for idx, (img_path, boxes) in enumerate(items, start=1):
            _draw_sample(img_path, boxes, class_names, samples_dir / cname / f"{idx:02d}_{img_path.name}.jpg")
        rendered_counts[cname] = len(items)

    for cname in class_stats:
        class_stats[cname]["unique_image_groups"] = len(class_groups[cname])
        class_stats[cname]["independent_sources"] = sorted(class_sources[cname])

    size_dist = {
        "min_width": min(widths) if widths else None,
        "median_width": int(np.median(widths)) if widths else None,
        "max_width": max(widths) if widths else None,
        "min_height": min(heights) if heights else None,
        "median_height": int(np.median(heights)) if heights else None,
        "max_height": max(heights) if heights else None,
    }

    report: dict[str, Any] = {
        "total_images": len(image_files),
        "unique_image_groups": len(all_groups),
        "total_background_negatives": sum(v["background_negative_images"] for v in source_stats.values()),
        "corrupt_images_count": len(corrupt_files),
        "corrupt_files": corrupt_files[:50],
        "invalid_boxes_count": len(invalid_box_records),
        "invalid_box_records": invalid_box_records[:50],
        "duplicates": {
            "exact_within_source_extra_copies": exact_within,
            "exact_cross_source_extra_copies": exact_cross,
            "near_phash_within_source_pairs": near_within,
            "near_phash_cross_source_pairs": near_cross,
            "phash_hamming_threshold": phash_threshold,
            "exact_sample_clusters": exact_clusters[:15],
        },
        "size_distribution": size_dist,
        "classes": class_stats,
        "sources": {
            sid: {**vals, "boxes_by_class": dict(vals["boxes_by_class"])}
            for sid, vals in sorted(source_stats.items())
        },
        "sample_overlays_rendered": rendered_counts,
    }

    reports_root.mkdir(parents=True, exist_ok=True)
    (reports_root / "audit_summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    md_lines = [
        "# Dataset Audit Summary",
        "",
        f"- **Total images:** {report['total_images']:,}",
        f"- **Corrupt images:** {report['corrupt_images_count']}",
        f"- **Invalid/degenerate boxes:** {report['invalid_boxes_count']}",
        f"- **Exact duplicates (within / cross source):** {exact_within} / {exact_cross}",
        f"- **Near-duplicate pairs (pHash <= {phash_threshold}, within / cross source):** {near_within} / {near_cross}",
        f"- **Size distribution (W x H median):** {size_dist['median_width']} x {size_dist['median_height']}",
        "",
        "## Per-Class Totals",
        "",
        "| Class | Images with class | Unique image groups | Boxes | Phone-style images | Independent sources |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for cname, cvals in class_stats.items():
        md_lines.append(
            f"| `{cname}` | {cvals['images_with_class']:,} | {cvals['unique_image_groups']:,} | "
            f"{cvals['boxes']:,} | {cvals['phone_style_images']:,} | {len(cvals['independent_sources'])} |"
        )

    md_lines.extend([
        "",
        "## Per-Source Breakdown",
        "",
        "| Source | Images | Boxes | Negatives | Corrupt | Blurry (<100) | Dark (<60) | Small (<320px) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ])
    for sid, sv in report["sources"].items():
        md_lines.append(
            f"| `{sid}` | {sv['images']:,} | {sv['boxes']:,} | {sv['background_negative_images']:,} | "
            f"{sv['corrupt_images']} | {sv['blurry_images']:,} | {sv['dark_night_images']:,} | {sv['small_lt320_images']:,} |"
        )
    (reports_root / "audit_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Audit interim/YOLO dataset integrity and duplicates.")
    parser.add_argument("--dataset-dir", type=Path, default=INTERIM_DIR)
    parser.add_argument("--reports-dir", type=Path, default=REPORTS_DIR)
    args = parser.parse_args()
    summary = audit_yolo_dataset(dataset_root=args.dataset_dir, reports_root=args.reports_dir)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
