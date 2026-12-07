"""Convert raw VOC XML and YOLO datasets into deduplicated unified ml/data/interim/."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import imagehash
import yaml
from common import CONFIGS_DIR, INTERIM_DIR, RAW_DIR, load_yaml
from PIL import Image, ImageOps, UnidentifiedImageError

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


@dataclass
class StagedRecord:
    """In-memory candidate image record prior to deduplication and writing."""

    src_img: Path
    source_id: str
    source_order: int
    domain: str
    split_tag: str
    boxes: list[ConvertedBox]
    raw_labels: list[str]
    is_bg_neg: bool
    sha256: str = ""
    phash: str = ""
    base_stem: str = ""
    is_rf_augmented: bool = False
    image_group: str = ""
    extra_notes: dict[str, Any] = field(default_factory=dict)


class _UnionFind:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, x: int) -> int:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: int, b: int) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def normalize_raw_label(label: str) -> str:
    """Trim whitespace and control characters like trailing CR seen in Roboflow exports."""
    return label.strip().replace("\r", "").replace("\n", "")


def extract_base_stem(stem: str) -> tuple[str, bool]:
    """Strip Roboflow `.rf.<hash>` suffix and report whether it was pre-augmented."""
    if ".rf." in stem:
        return stem.split(".rf.", 1)[0], True
    return stem, False


def build_label_lookup(classes_cfg: dict[str, Any]) -> tuple[dict[str, int], dict[str, str]]:
    """Return `(unified_name -> class_id, normalized_raw_label -> target_name)`."""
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
    """Parse one Pascal VOC XML file into normalized YOLO boxes."""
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

        clamped = xmin < 0 or ymin < 0 or xmax > img_width or ymax > img_height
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


def _read_image_fingerprint(path: Path) -> tuple[int, int, str, str] | None:
    """Validate readability and return `(width, height, sha256_hex, phash_hex)`."""
    try:
        raw_bytes = path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        with Image.open(path) as img:
            img.load()
            rgb = ImageOps.exif_transpose(img).convert("RGB")
            w, h = rgb.size
            ph = str(imagehash.phash(rgb))
        return w, h, sha, ph
    except (UnidentifiedImageError, OSError, ValueError):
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


def _preference_key(rec: StagedRecord) -> tuple[int, int, int, int, str]:
    """Lower tuple wins when deduplicating (prefer non-augmented primary datasets & richer boxes)."""
    is_rf_source = 1 if (rec.is_rf_augmented or rec.source_id.startswith(("roboflow_", "bharat"))) else 0
    is_phone = 0 if str(rec.domain).startswith("phone") else 1
    split_pref = {"train": 0, "valid": 1, "val": 1, "test": 2}.get(rec.split_tag.lower(), 3)
    return (is_rf_source, is_phone, -len(rec.boxes), split_pref, str(rec.src_img))


def deduplicate_and_group_records(
    records: list[StagedRecord],
    *,
    deduplicate: bool = True,
    phash_threshold: int = 6,
) -> tuple[list[StagedRecord], dict[str, int]]:
    """Deduplicate `.rf.` copies, exact SHA-256 duplicates, cross-source pHash near-dups, and assign image_group."""
    stats = {
        "before_dedup_images": len(records),
        "collapsed_rf_augmented": 0,
        "removed_exact_sha256": 0,
        "removed_cross_source_phash": 0,
        "after_dedup_images": len(records),
        "unique_image_groups": 0,
    }
    if not records:
        return [], stats

    working = records
    if deduplicate:
        # 1. Collapse pre-baked Roboflow `.rf.<hash>` augmented duplicates sharing (source_id, base_stem)
        rf_groups: dict[tuple[str, str], list[StagedRecord]] = defaultdict(list)
        no_rf_passthrough: list[StagedRecord] = []
        for r in working:
            if r.is_rf_augmented:
                rf_groups[(r.source_id, r.base_stem)].append(r)
            else:
                no_rf_passthrough.append(r)
        step1: list[StagedRecord] = list(no_rf_passthrough)
        for grp_items in rf_groups.values():
            grp_items.sort(key=_preference_key)
            step1.append(grp_items[0])
            stats["collapsed_rf_augmented"] += len(grp_items) - 1

        # 2. Exact SHA-256 deduplication across all sources
        by_sha: dict[str, list[StagedRecord]] = defaultdict(list)
        for r in step1:
            by_sha[r.sha256].append(r)
        step2: list[StagedRecord] = []
        for sha_items in by_sha.values():
            sha_items.sort(key=_preference_key)
            step2.append(sha_items[0])
            stats["removed_exact_sha256"] += len(sha_items) - 1

        # 3. Cross-source pHash near-duplicate removal using 4x16-bit band buckets
        step2.sort(key=_preference_key)
        band_buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        kept: list[StagedRecord] = []
        kept_hashes: list[imagehash.ImageHash] = []
        for r in step2:
            ph_obj = imagehash.hex_to_hash(r.phash)
            bits = int(r.phash, 16)
            is_cross_dup = False
            checked: set[int] = set()
            for band in range(4):
                key = (band, (bits >> (band * 16)) & 0xFFFF)
                for k_idx in band_buckets[key]:
                    if k_idx in checked:
                        continue
                    checked.add(k_idx)
                    if kept[k_idx].source_id != r.source_id and (ph_obj - kept_hashes[k_idx]) <= phash_threshold:
                        is_cross_dup = True
                        break
                if is_cross_dup:
                    break
            if is_cross_dup:
                stats["removed_cross_source_phash"] += 1
                continue
            new_idx = len(kept)
            kept.append(r)
            kept_hashes.append(ph_obj)
            for band in range(4):
                band_buckets[(band, (bits >> (band * 16)) & 0xFFFF)].append(new_idx)
        working = kept

    # Assign connected-component image_group IDs across surviving records
    uf = _UnionFind(len(working))
    stem_first: dict[tuple[str, str], int] = {}
    band_buckets_all: dict[tuple[int, int], list[int]] = defaultdict(list)
    ph_objs = [imagehash.hex_to_hash(r.phash) for r in working]
    for idx, r in enumerate(working):
        stem_key = (r.source_id, r.base_stem)
        if stem_key in stem_first:
            uf.union(stem_first[stem_key], idx)
        else:
            stem_first[stem_key] = idx

        bits = int(r.phash, 16)
        checked_all: set[int] = set()
        for band in range(4):
            bkey = (band, (bits >> (band * 16)) & 0xFFFF)
            for prev_idx in band_buckets_all[bkey]:
                if prev_idx in checked_all:
                    continue
                checked_all.add(prev_idx)
                if (ph_objs[idx] - ph_objs[prev_idx]) <= phash_threshold:
                    uf.union(prev_idx, idx)
            band_buckets_all[bkey].append(idx)

    root_to_gid: dict[int, str] = {}
    for idx, r in enumerate(working):
        root = uf.find(idx)
        if root not in root_to_gid:
            root_to_gid[root] = f"grp_{len(root_to_gid) + 1:05d}"
        r.image_group = root_to_gid[root]

    stats["after_dedup_images"] = len(working)
    stats["unique_image_groups"] = len(root_to_gid)
    return working, stats


def _write_yolo_record(
    *,
    rec: StagedRecord,
    out_images_dir: Path,
    out_labels_dir: Path,
    records_fh: Any,
    seen_out_names: set[str],
) -> None:
    stem = f"{rec.source_id}__{rec.split_tag}__{rec.src_img.stem}"
    if stem in seen_out_names:
        suffix = 2
        while f"{stem}_{suffix}" in seen_out_names:
            suffix += 1
        stem = f"{stem}_{suffix}"
    seen_out_names.add(stem)

    out_img = out_images_dir / f"{stem}{rec.src_img.suffix.lower()}"
    out_lbl = out_labels_dir / f"{stem}.txt"

    try:
        if out_img.exists():
            out_img.unlink()
        os.link(rec.src_img, out_img)
    except OSError:
        shutil.copy2(rec.src_img, out_img)

    lines = [
        f"{b.class_id} {b.x_center:.6f} {b.y_center:.6f} {b.width:.6f} {b.height:.6f}"
        for b in rec.boxes
    ]
    out_lbl.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

    records_fh.write(
        json.dumps(
            {
                "image_file": out_img.name,
                "label_file": out_lbl.name,
                "source_id": rec.source_id,
                "domain": rec.domain,
                "is_phone_style": str(rec.domain).startswith("phone"),
                "original_split": rec.split_tag,
                "original_path": str(rec.src_img),
                "image_group": rec.image_group,
                "base_stem": rec.base_stem,
                "sha256": rec.sha256,
                "phash": rec.phash,
                "raw_labels": sorted(set(rec.raw_labels)),
                "unified_labels": sorted({b.unified_label for b in rec.boxes}),
                "box_count": len(rec.boxes),
                "is_background_negative": rec.is_bg_neg and len(rec.boxes) == 0,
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
    deduplicate: bool = True,
    phash_threshold: int = 6,
) -> dict[str, Any]:
    """Convert, deduplicate, and group all eligible raw datasets into ml/data/interim/."""
    classes_cfg = load_yaml(classes_path)
    sources_cfg = load_yaml(sources_path)
    name_to_id, raw_to_target = build_label_lookup(classes_cfg)

    staged: list[StagedRecord] = []
    unmapped_total: dict[str, int] = {}
    corrupt_by_source: dict[str, int] = {}
    unannotated_by_source: dict[str, int] = {}
    excluded_by_source: dict[str, int] = {}

    for src_order, src in enumerate(sources_cfg.get("sources", [])):
        if src.get("status") not in {"VERIFIED_ACCEPT", "VERIFIED_AUXILIARY"}:
            continue
        source_id = src["id"]
        src_dir = raw_root / source_id
        if not src_dir.exists():
            continue

        domain = str(src.get("domain", "unknown"))
        exclude_subs = [str(s) for s in src.get("exclude_filename_substrings", [])]

        if source_id == "rdd2022_india":
            xml_map = {xp.stem: xp for xd in src_dir.rglob("xmls") for xp in xd.glob("*.xml")}
            for img_path in sorted(src_dir.rglob("*")):
                if not img_path.is_file() or img_path.suffix.lower() not in IMAGE_EXTS:
                    continue
                if any(sub in img_path.name for sub in exclude_subs):
                    excluded_by_source[source_id] = excluded_by_source.get(source_id, 0) + 1
                    continue
                xml_path = xml_map.get(img_path.stem)
                if xml_path is None:
                    unannotated_by_source[source_id] = unannotated_by_source.get(source_id, 0) + 1
                    continue
                fp = _read_image_fingerprint(img_path)
                if fp is None:
                    corrupt_by_source[source_id] = corrupt_by_source.get(source_id, 0) + 1
                    continue
                w, h, sha, ph = fp
                boxes, raw_seen, unmapped, has_bg_neg = parse_voc_xml(
                    xml_path, img_width=w, img_height=h, name_to_id=name_to_id, raw_to_target=raw_to_target
                )
                for u in unmapped:
                    unmapped_total[u] = unmapped_total.get(u, 0) + 1
                if not boxes and not has_bg_neg:
                    has_bg_neg = True
                base_stem, is_rf = extract_base_stem(img_path.stem)
                staged.append(
                    StagedRecord(
                        src_img=img_path,
                        source_id=source_id,
                        source_order=src_order,
                        domain=domain,
                        split_tag=img_path.parent.parent.name,
                        boxes=boxes,
                        raw_labels=raw_seen,
                        is_bg_neg=has_bg_neg,
                        sha256=sha,
                        phash=ph,
                        base_stem=base_stem,
                        is_rf_augmented=is_rf,
                    )
                )
        else:
            explicit_names = src.get("yolo_class_names")
            data_yamls = sorted(src_dir.rglob("data.yaml"))
            if explicit_names:
                class_names = [str(c) for c in explicit_names]
            elif data_yamls:
                class_names = _load_yolo_names(data_yamls[0])
            else:
                continue

            images_sub = src.get("images_subdir")
            labels_sub = src.get("labels_subdir")
            search_root = (src_dir / images_sub) if images_sub else src_dir
            explicit_labels_root = (src_dir / labels_sub) if labels_sub else None

            for img_path in sorted(search_root.rglob("*")):
                if not img_path.is_file() or img_path.suffix.lower() not in IMAGE_EXTS:
                    continue
                if any(sub in img_path.name for sub in exclude_subs):
                    excluded_by_source[source_id] = excluded_by_source.get(source_id, 0) + 1
                    continue

                lbl_candidates = []
                if explicit_labels_root is not None:
                    lbl_candidates.append(explicit_labels_root / f"{img_path.stem}.txt")
                lbl_candidates.extend(
                    [
                        img_path.parent.parent / "labels" / f"{img_path.stem}.txt",
                        img_path.with_suffix(".txt"),
                    ]
                )
                lbl_path = next((p for p in lbl_candidates if p.exists()), None)

                fp = _read_image_fingerprint(img_path)
                if fp is None:
                    corrupt_by_source[source_id] = corrupt_by_source.get(source_id, 0) + 1
                    continue
                _, _, sha, ph = fp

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
                    unmapped_total[u] = unmapped_total.get(u, 0) + 1

                if not boxes and not has_bg_neg:
                    if raw_seen:
                        continue
                    has_bg_neg = True

                split_tag = (
                    img_path.parent.parent.name if img_path.parent.name == "images" else img_path.parent.name
                )
                base_stem, is_rf = extract_base_stem(img_path.stem)
                staged.append(
                    StagedRecord(
                        src_img=img_path,
                        source_id=source_id,
                        source_order=src_order,
                        domain=domain,
                        split_tag=split_tag,
                        boxes=boxes,
                        raw_labels=raw_seen,
                        is_bg_neg=has_bg_neg,
                        sha256=sha,
                        phash=ph,
                        base_stem=base_stem,
                        is_rf_augmented=is_rf,
                    )
                )

    before_by_class: dict[str, int] = defaultdict(int)
    for r in staged:
        for cname in {b.unified_label for b in r.boxes}:
            before_by_class[cname] += 1

    final_records, dedup_stats = deduplicate_and_group_records(
        staged, deduplicate=deduplicate, phash_threshold=phash_threshold
    )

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
        "unmapped_labels": unmapped_total,
        "excluded_by_source": excluded_by_source,
        "deduplication": dedup_stats,
        "positive_images_by_class_before_dedup": dict(before_by_class),
        "positive_images_by_class_after_dedup": {},
        "total_images": 0,
        "total_boxes": 0,
        "total_background_negatives": 0,
        "corrupt_skipped": sum(corrupt_by_source.values()),
    }

    seen_names: set[str] = set()
    after_by_class: dict[str, int] = defaultdict(int)
    per_source: dict[str, dict[str, int]] = defaultdict(
        lambda: {"images": 0, "boxes": 0, "background_negatives": 0, "corrupt_images": 0, "unannotated_skipped": 0}
    )

    with (out_meta / "records.jsonl").open("w", encoding="utf-8") as records_fh:
        for rec in final_records:
            _write_yolo_record(
                rec=rec,
                out_images_dir=out_images,
                out_labels_dir=out_labels,
                records_fh=records_fh,
                seen_out_names=seen_names,
            )
            st = per_source[rec.source_id]
            st["images"] += 1
            st["boxes"] += len(rec.boxes)
            if len(rec.boxes) == 0 and rec.is_bg_neg:
                st["background_negatives"] += 1
            for cname in {b.unified_label for b in rec.boxes}:
                after_by_class[cname] += 1

    for sid, c_cnt in corrupt_by_source.items():
        per_source[sid]["corrupt_images"] = c_cnt
    for sid, u_cnt in unannotated_by_source.items():
        per_source[sid]["unannotated_skipped"] = u_cnt

    summary["sources"] = dict(per_source)
    summary["positive_images_by_class_after_dedup"] = dict(after_by_class)
    summary["total_images"] = len(final_records)
    summary["total_boxes"] = sum(len(r.boxes) for r in final_records)
    summary["total_background_negatives"] = sum(1 for r in final_records if len(r.boxes) == 0 and r.is_bg_neg)

    data_yaml = {
        "path": str(interim_root),
        "train": "images",
        "val": "images",
        "nc": len(classes_cfg["unified_classes"]),
        "names": {int(k): str(v["name"]) for k, v in classes_cfg["unified_classes"].items()},
    }
    (interim_root / "data.yaml").write_text(yaml.safe_dump(data_yaml, sort_keys=False), encoding="utf-8")
    (out_meta / "conversion_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert and deduplicate raw datasets to unified YOLO interim layout.")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR)
    parser.add_argument("--interim-dir", type=Path, default=INTERIM_DIR)
    parser.add_argument("--no-dedup", action="store_true")
    args = parser.parse_args()
    summary = convert_all_sources(
        raw_root=args.raw_dir,
        interim_root=args.interim_dir,
        deduplicate=not args.no_dedup,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
