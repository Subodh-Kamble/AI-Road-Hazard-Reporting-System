"""Convert raw VOC XML, YOLO bbox, and YOLO segmentation datasets into unified ml/data/interim/."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from common import CONFIGS_DIR, INTERIM_DIR, RAW_DIR, load_yaml
from PIL import Image, UnidentifiedImageError

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


@dataclass(frozen=True)
class ConvertedBox:
    """Single normalized YOLO detection box with provenance metadata."""

    class_id: int
    unified_label: str
    raw_label: str
    x_center: float
    y_center: float
    width: float
    height: float
    was_clamped: bool = False


def normalize_raw_label(label: str) -> str:
    """Trim whitespace and control characters like trailing CR seen in Roboflow exports."""
    return label.strip().replace("\r", "").replace("\n", "")


def build_label_lookup(classes_cfg: dict[str, Any]) -> tuple[dict[str, int], dict[str, str]]:
    """Return (unified_name -> class_id, normalized_raw_label -> target_name)."""
    name_to_id: dict[str, int] = {}
    for cid, meta in classes_cfg["unified_classes"].items():
        name_to_id[str(meta["name"])] = int(cid)

    raw_to_target: dict[str, str] = {}
    for raw_label, target in classes_cfg["source_mappings"].items():
        raw_to_target[normalize_raw_label(str(raw_label))] = str(target)
    return name_to_id, raw_to_target


def parse_voc_xml(
    xml_path: Path,
    *,
    img_width: int,
    img_height: int,
    name_to_id: dict[str, int],
    raw_to_target: dict[str, str],
) -> tuple[list[ConvertedBox], list[str], list[str], bool]:
    """Parse one Pascal VOC XML file into normalized YOLO boxes.

    Returns `(boxes, raw_labels_seen, unmapped_labels, has_background_negative)`.
    """
    tree = ET.parse(xml_path)
    root = tree.getroot()
    boxes: list[ConvertedBox] = []
    raw_seen: list[str] = []
    unmapped: list[str] = []
    has_bg_neg = False

    if img_width <= 0 or img_height <= 0:
        return boxes, raw_seen, unmapped, has_bg_neg

    for obj in root.findall("object"):
        name_el = obj.find("name")
        if name_el is None or not name_el.text:
            continue
        raw_label = normalize_raw_label(name_el.text)
        raw_seen.append(raw_label)

        target = raw_to_target.get(raw_label)
        if target is None:
            unmapped.append(raw_label)
            continue
        if target == "ignore":
            continue
        if target == "background_negative":
            has_bg_neg = True
            continue

        bnd = obj.find("bndbox")
        if bnd is None:
            continue
        try:
            xmin = float(bnd.findtext("xmin", "0"))
            ymin = float(bnd.findtext("ymin", "0"))
            xmax = float(bnd.findtext("xmax", "0"))
            ymax = float(bnd.findtext("ymax", "0"))
        except ValueError:
            continue

        clamped = (
            xmin < 0
            or ymin < 0
            or xmax > img_width
            or ymax > img_height
        )
        xmin = max(0.0, min(float(img_width), xmin))
        ymin = max(0.0, min(float(img_height), ymin))
        xmax = max(0.0, min(float(img_width), xmax))
        ymax = max(0.0, min(float(img_height), ymax))

        bw = xmax - xmin
        bh = ymax - ymin
        if bw <= 0.0 or bh <= 0.0:
            continue

        xc = ((xmin + xmax) / 2.0) / img_width
        yc = ((ymin + ymax) / 2.0) / img_height
        wn = bw / img_width
        hn = bh / img_height
        boxes.append(
            ConvertedBox(
                class_id=name_to_id[target],
                unified_label=target,
                raw_label=raw_label,
                x_center=round(xc, 6),
                y_center=round(yc, 6),
                width=round(wn, 6),
                height=round(hn, 6),
                was_clamped=clamped,
            )
        )

    return boxes, raw_seen, unmapped, has_bg_neg


def parse_yolo_label_file(
    label_path: Path,
    *,
    class_names: list[str],
    name_to_id: dict[str, int],
    raw_to_target: dict[str, str],
) -> tuple[list[ConvertedBox], list[str], list[str], bool]:
    """Parse YOLO bbox (5-col) or polygon segmentation (>5 cols) file into YOLO detection boxes."""
    boxes: list[ConvertedBox] = []
    raw_seen: list[str] = []
    unmapped: list[str] = []
    has_bg_neg = False

    if not label_path.exists():
        return boxes, raw_seen, unmapped, has_bg_neg

    for raw_line in label_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = raw_line.strip().split()
        if len(parts) < 5:
            continue
        try:
            src_cls_idx = int(float(parts[0]))
            coords = [float(x) for x in parts[1:]]
        except ValueError:
            continue
        if src_cls_idx < 0 or src_cls_idx >= len(class_names):
            unmapped.append(f"index:{src_cls_idx}")
            continue

        raw_label = normalize_raw_label(class_names[src_cls_idx])
        raw_seen.append(raw_label)

        target = raw_to_target.get(raw_label)
        if target is None:
            unmapped.append(raw_label)
            continue
        if target == "ignore":
            continue
        if target == "background_negative":
            has_bg_neg = True
            continue

        clamped = False
        if len(coords) == 4:
            xc, yc, wn, hn = coords
            xmin = xc - wn / 2.0
            ymin = yc - hn / 2.0
            xmax = xc + wn / 2.0
            ymax = yc + hn / 2.0
        elif len(coords) >= 6 and len(coords) % 2 == 0:
            xs = coords[0::2]
            ys = coords[1::2]
            xmin, xmax = min(xs), max(xs)
            ymin, ymax = min(ys), max(ys)
        else:
            continue

        if xmin < 0.0 or ymin < 0.0 or xmax > 1.0 or ymax > 1.0:
            clamped = True
            xmin = max(0.0, min(1.0, xmin))
            ymin = max(0.0, min(1.0, ymin))
            xmax = max(0.0, min(1.0, xmax))
            ymax = max(0.0, min(1.0, ymax))

        bw = xmax - xmin
        bh = ymax - ymin
        if bw <= 0.0 or bh <= 0.0:
            continue

        boxes.append(
            ConvertedBox(
                class_id=name_to_id[target],
                unified_label=target,
                raw_label=raw_label,
                x_center=round((xmin + xmax) / 2.0, 6),
                y_center=round((ymin + ymax) / 2.0, 6),
                width=round(bw, 6),
                height=round(bh, 6),
                was_clamped=clamped,
            )
        )

    return boxes, raw_seen, unmapped, has_bg_neg


def _read_image_size(path: Path) -> tuple[int, int] | None:
    try:
        with Image.open(path) as img:
            return img.size
    except (UnidentifiedImageError, OSError):
        return None


def _load_yolo_names(data_yaml: Path) -> list[str]:
    cfg = yaml.safe_load(data_yaml.read_text(encoding="utf-8"))
    names = cfg.get("names", [])
    if isinstance(names, dict):
        max_k = max(int(k) for k in names) if names else -1
        out = [""] * (max_k + 1)
        for k, v in names.items():
            out[int(k)] = str(v)
        return out
    return [str(v) for v in names]


def _write_yolo_record(
    *,
    src_img: Path,
    source_id: str,
    split_tag: str,
    boxes: list[ConvertedBox],
    raw_labels: list[str],
    is_bg_neg: bool,
    out_images_dir: Path,
    out_labels_dir: Path,
    records_fh: Any,
    seen_out_names: set[str],
) -> None:
    stem = f"{source_id}__{split_tag}__{src_img.stem}"
    if stem in seen_out_names:
        suffix = 2
        while f"{stem}_{suffix}" in seen_out_names:
            suffix += 1
        stem = f"{stem}_{suffix}"
    seen_out_names.add(stem)

    out_img = out_images_dir / f"{stem}{src_img.suffix.lower()}"
    out_lbl = out_labels_dir / f"{stem}.txt"

    try:
        if out_img.exists():
            out_img.unlink()
        os.link(src_img, out_img)
    except OSError:
        shutil.copy2(src_img, out_img)

    lines = [
        f"{b.class_id} {b.x_center:.6f} {b.y_center:.6f} {b.width:.6f} {b.height:.6f}"
        for b in boxes
    ]
    out_lbl.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    records_fh.write(
        json.dumps(
            {
                "image_file": out_img.name,
                "label_file": out_lbl.name,
                "source_id": source_id,
                "original_split": split_tag,
                "original_path": str(src_img),
                "raw_labels": sorted(set(raw_labels)),
                "unified_labels": sorted({b.unified_label for b in boxes}),
                "box_count": len(boxes),
                "is_background_negative": is_bg_neg and len(boxes) == 0,
            }
        )
        + "\n"
    )


def convert_all_sources(
    *,
    raw_root: Path = RAW_DIR,
    interim_root: Path = INTERIM_DIR,
    classes_path: Path = CONFIGS_DIR / "classes.yaml",
    sources_path: Path = CONFIGS_DIR / "sources.yaml",
) -> dict[str, Any]:
    """Convert all downloaded eligible raw datasets into unified ml/data/interim/."""
    classes_cfg = load_yaml(classes_path)
    sources_cfg = load_yaml(sources_path)
    name_to_id, raw_to_target = build_label_lookup(classes_cfg)

    if interim_root.exists():
        shutil.rmtree(interim_root)
    out_images = interim_root / "images"
    out_labels = interim_root / "labels"
    out_meta = interim_root / "metadata"
    out_images.mkdir(parents=True, exist_ok=True)
    out_labels.mkdir(parents=True, exist_ok=True)
    out_meta.mkdir(parents=True, exist_ok=True)

    summary: dict[str, Any] = {
        "sources": {},
        "unmapped_labels": {},
        "total_images": 0,
        "total_boxes": 0,
        "total_background_negatives": 0,
        "corrupt_skipped": 0,
    }
    seen_names: set[str] = set()

    with (out_meta / "records.jsonl").open("w", encoding="utf-8") as records_fh:
        for src in sources_cfg.get("sources", []):
            if src.get("status") not in {"VERIFIED_ACCEPT", "VERIFIED_AUXILIARY"}:
                continue
            source_id = src["id"]
            src_dir = raw_root / source_id
            if not src_dir.exists():
                continue

            src_stats: dict[str, Any] = {
                "images": 0,
                "boxes": 0,
                "background_negatives": 0,
                "corrupt_images": 0,
                "unannotated_skipped": 0,
                "unmapped_labels": {},
            }

            if source_id == "rdd2022_india":
                xml_dirs = list(src_dir.rglob("xmls"))
                xml_map: dict[str, Path] = {}
                for xd in xml_dirs:
                    for xp in xd.glob("*.xml"):
                        xml_map[xp.stem] = xp

                for img_path in sorted(src_dir.rglob("*")):
                    if not img_path.is_file() or img_path.suffix.lower() not in IMAGE_EXTS:
                        continue
                    xml_path = xml_map.get(img_path.stem)
                    if xml_path is None:
                        src_stats["unannotated_skipped"] += 1
                        continue
                    dims = _read_image_size(img_path)
                    if dims is None:
                        src_stats["corrupt_images"] += 1
                        summary["corrupt_skipped"] += 1
                        continue
                    boxes, raw_seen, unmapped, has_bg_neg = parse_voc_xml(
                        xml_path,
                        img_width=dims[0],
                        img_height=dims[1],
                        name_to_id=name_to_id,
                        raw_to_target=raw_to_target,
                    )
                    for u in unmapped:
                        src_stats["unmapped_labels"][u] = src_stats["unmapped_labels"].get(u, 0) + 1
                        summary["unmapped_labels"][u] = summary["unmapped_labels"].get(u, 0) + 1
                    split_tag = img_path.parent.parent.name
                    if not boxes and not has_bg_neg:
                        has_bg_neg = True
                    _write_yolo_record(
                        src_img=img_path,
                        source_id=source_id,
                        split_tag=split_tag,
                        boxes=boxes,
                        raw_labels=raw_seen,
                        is_bg_neg=has_bg_neg,
                        out_images_dir=out_images,
                        out_labels_dir=out_labels,
                        records_fh=records_fh,
                        seen_out_names=seen_names,
                    )
                    src_stats["images"] += 1
                    src_stats["boxes"] += len(boxes)
                    if len(boxes) == 0 and has_bg_neg:
                        src_stats["background_negatives"] += 1
            else:
                data_yamls = sorted(src_dir.rglob("data.yaml"))
                if not data_yamls:
                    continue
                class_names = _load_yolo_names(data_yamls[0])
                for img_path in sorted(src_dir.rglob("*")):
                    if not img_path.is_file() or img_path.suffix.lower() not in IMAGE_EXTS:
                        continue
                    # Locate paired labels/<stem>.txt adjacent to images/
                    lbl_candidates = [
                        img_path.parent.parent / "labels" / f"{img_path.stem}.txt",
                        img_path.with_suffix(".txt"),
                    ]
                    lbl_path = next((p for p in lbl_candidates if p.exists()), None)
                    dims = _read_image_size(img_path)
                    if dims is None:
                        src_stats["corrupt_images"] += 1
                        summary["corrupt_skipped"] += 1
                        continue
                    if lbl_path is None:
                        boxes, raw_seen, unmapped, has_bg_neg = [], [], [], True
                    else:
                        boxes, raw_seen, unmapped, has_bg_neg = parse_yolo_label_file(
                            lbl_path,
                            class_names=class_names,
                            name_to_id=name_to_id,
                            raw_to_target=raw_to_target,
                        )
                    for u in unmapped:
                        src_stats["unmapped_labels"][u] = src_stats["unmapped_labels"].get(u, 0) + 1
                        summary["unmapped_labels"][u] = summary["unmapped_labels"].get(u, 0) + 1

                    if not boxes and not has_bg_neg:
                        # Dropped all-ignored boxes; treat empty label image only if negative
                        if raw_seen:
                            has_bg_neg = False
                            continue
                        has_bg_neg = True

                    split_tag = (
                        img_path.parent.parent.name
                        if img_path.parent.name == "images"
                        else img_path.parent.name
                    )
                    _write_yolo_record(
                        src_img=img_path,
                        source_id=source_id,
                        split_tag=split_tag,
                        boxes=boxes,
                        raw_labels=raw_seen,
                        is_bg_neg=has_bg_neg,
                        out_images_dir=out_images,
                        out_labels_dir=out_labels,
                        records_fh=records_fh,
                        seen_out_names=seen_names,
                    )
                    src_stats["images"] += 1
                    src_stats["boxes"] += len(boxes)
                    if len(boxes) == 0 and has_bg_neg:
                        src_stats["background_negatives"] += 1

            summary["sources"][source_id] = src_stats
            summary["total_images"] += src_stats["images"]
            summary["total_boxes"] += src_stats["boxes"]
            summary["total_background_negatives"] += src_stats["background_negatives"]

    data_yaml = {
        "path": str(interim_root),
        "train": "images",
        "val": "images",
        "nc": len(classes_cfg["unified_classes"]),
        "names": {int(k): str(v["name"]) for k, v in classes_cfg["unified_classes"].items()},
    }
    (interim_root / "data.yaml").write_text(yaml.safe_dump(data_yaml, sort_keys=False), encoding="utf-8")
    (out_meta / "conversion_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8"
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert raw datasets to unified YOLO interim layout.")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--interim-dir", type=Path, default=INTERIM_DIR)
    args = parser.parse_args()
    summary = convert_all_sources(raw_root=args.raw_dir, interim_root=args.interim_dir)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
