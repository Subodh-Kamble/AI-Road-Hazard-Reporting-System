"""Unify audited + reviewed annotations into leak-free ml/data/processed/ splits with readiness gate."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shutil
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import yaml
from common import CONFIGS_DIR, DATA_DIR, INTERIM_DIR, REPORTS_DIR, load_yaml
from PIL import Image, ImageOps

PROCESSED_DIR = DATA_DIR / "processed"
INGESTED_DIR = DATA_DIR / "ingested_public"
PRELABEL_DIR = DATA_DIR / "prelabelled_for_review"
REVIEWED_DIR = DATA_DIR / "reviewed"

# Sources strictly isolated for external_test (citizen-style / independent street sources; never in train/val/test).
DEFAULT_EXTERNAL_TEST_SOURCES = (
    "mendeley_tp95cdvgm8_potholes",
    "john_saint_suarnaba_damages",
    "roboflow_waterlogging_cityops",
)
# Additional independent hard-negative source slice (upright-pole Indian smartphone negatives only) for external_test.
EXTERNAL_NEGATIVE_SOURCE = "epdcl_pd_defect"
EXTERNAL_NEGATIVE_GROUP_CAP = 120

READINESS_MIN_TRAIN_INSTANCES = 300
READINESS_MIN_VAL_INSTANCES = 50
READINESS_MIN_TEST_INSTANCES = 50
READINESS_MIN_EXTERNAL_TEST_IMAGES = 50

SPLIT_RATIOS = (0.70, 0.15, 0.15)
RANDOM_SEED = 42


def _safe_strip_exif_copy_or_link(src_img: Path, dst_img: Path) -> bool:
    """Copy pixel data cleanly without EXIF/GPS tags when EXIF exists; hardlink clean JPEGs otherwise."""
    dst_img.parent.mkdir(parents=True, exist_ok=True)
    if dst_img.exists():
        dst_img.unlink()

    stripped = False
    try:
        with Image.open(src_img) as im:
            has_exif = bool(im.info.get("exif") or len(im.getexif()) > 0)
            if has_exif:
                rgb = ImageOps.exif_transpose(im).convert("RGB")
                clean = Image.new("RGB", rgb.size)
                clean.paste(rgb)
                clean.save(dst_img, format="JPEG", quality=92)
                stripped = True
                return stripped
    except Exception:
        pass

    try:
        os.link(src_img, dst_img)
    except OSError:
        shutil.copy2(src_img, dst_img)
    return stripped


def _parse_interim_boxes(lbl_path: Path, id_to_name: dict[int, str]) -> tuple[list[tuple[str, float, float, float, float]], int]:
    """Parse validated YOLO boxes from interim labels, dropping out-of-range boxes."""
    if not lbl_path.exists():
        return [], 0
    boxes: list[tuple[str, float, float, float, float]] = []
    invalid = 0
    for line in lbl_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        parts = line.strip().split()
        if len(parts) != 5:
            if parts:
                invalid += 1
            continue
        try:
            cid = int(parts[0])
            xc, yc, bw, bh = (float(v) for v in parts[1:])
        except ValueError:
            invalid += 1
            continue
        cname = id_to_name.get(cid)
        if not cname:
            invalid += 1
            continue
        if bw <= 0.0 or bh <= 0.0 or not (0.0 <= xc <= 1.0 and 0.0 <= yc <= 1.0):
            invalid += 1
            continue
        if (xc - bw / 2.0) < -1e-4 or (yc - bh / 2.0) < -1e-4 or (xc + bw / 2.0) > 1.0 + 1e-4 or (yc + bh / 2.0) > 1.0 + 1e-4:
            invalid += 1
            continue
        boxes.append((cname, round(xc, 6), round(yc, 6), round(bw, 6), round(bh, 6)))
    return boxes, invalid


def _normalize_class_alias(label: str) -> str:
    aliases = {
        "streetlight_damaged": "broken_streetlight",
        "signal_damaged": "damaged_traffic_signal",
        "pole_fallen": "fallen_utility_pole",
    }
    return aliases.get(label, label)


def collect_verified_records(
    *,
    interim_dir: Path = INTERIM_DIR,
    ingested_dir: Path = INGESTED_DIR,
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
    classes_path: Path = CONFIGS_DIR / "classes.yaml",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Load audited interim records + strictly human-reviewed candidates (rejecting all pending_review)."""
    classes_cfg = load_yaml(classes_path)
    id_to_name = {int(k): str(v["name"]) for k, v in classes_cfg["unified_classes"].items()}

    candidates: list[dict[str, Any]] = []
    exclusions: dict[str, Any] = {
        "pending_review_excluded": 0,
        "review_rejected_excluded": 0,
        "exact_sha256_duplicates_removed": 0,
        "invalid_boxes_dropped": 0,
        "awaiting_class_only_excluded": 0,
    }
    seen_shas: set[str] = set()

    # 1. Load audited interim records
    records_path = interim_dir / "metadata" / "records.jsonl"
    if records_path.exists():
        for line in records_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            img_path = interim_dir / "images" / rec["image_file"]
            lbl_path = interim_dir / "labels" / rec["label_file"]
            if not img_path.exists():
                continue
            sha = rec.get("sha256") or hashlib.sha256(img_path.read_bytes()).hexdigest()
            if sha in seen_shas:
                exclusions["exact_sha256_duplicates_removed"] += 1
                continue
            seen_shas.add(sha)

            boxes, inv = _parse_interim_boxes(lbl_path, id_to_name)
            exclusions["invalid_boxes_dropped"] += inv
            is_bg = bool(rec.get("is_background_negative")) and len(boxes) == 0
            candidates.append(
                {
                    "id": Path(rec["image_file"]).stem,
                    "source_id": rec["source_id"],
                    "domain": rec.get("domain", "unknown"),
                    "image_path": img_path,
                    "image_file": rec["image_file"],
                    "image_group": str(rec.get("image_group") or Path(rec["image_file"]).stem),
                    "sha256": sha,
                    "boxes": boxes,
                    "is_background_negative": is_bg,
                    "is_contrast": False,
                    "annotation_provenance": "audited_public_dataset",
                    "verified_ground_truth": True,
                }
            )

    # 2. Enforce strict exclusion of unreviewed proposals; accept ONLY human-reviewed entries
    proposals = []
    prop_path = prelabel_dir / "proposals.jsonl"
    if prop_path.exists():
        proposals = [json.loads(line) for line in prop_path.read_text(encoding="utf-8").splitlines() if line.strip()]

    reviews: dict[str, dict[str, Any]] = {}
    rev_path = reviewed_dir / "reviews.jsonl"
    if rev_path.exists():
        for line in rev_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                reviews[r["id"]] = r

    for prop in proposals:
        if prop["id"] not in reviews:
            exclusions["pending_review_excluded"] += 1

    ingested_manifest = {}
    ing_m_path = ingested_dir / "manifest.jsonl"
    if ing_m_path.exists():
        for line in ing_m_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                ingested_manifest[r["id"]] = r

    for rid, rev in sorted(reviews.items()):
        if not rev.get("verified_ground_truth") or rev.get("decision") == "rejected" or not str(rev.get("reviewed_by", "")).strip():
            exclusions["review_rejected_excluded"] += 1
            continue
        ing = ingested_manifest.get(rid)
        if not ing:
            continue
        img_path = ingested_dir / "images" / ing["image_file"]
        if not img_path.exists():
            continue
        sha = ing.get("ingested_sha256") or hashlib.sha256(img_path.read_bytes()).hexdigest()
        if sha in seen_shas:
            exclusions["exact_sha256_duplicates_removed"] += 1
            continue
        seen_shas.add(sha)

        boxes: list[tuple[str, float, float, float, float]] = []
        is_contrast = bool(rev.get("is_contrast") or rev.get("decision") == "confirmed_contrast")
        is_bg = rev.get("decision") in {"confirmed_background", "confirmed_contrast"}
        if not is_bg:
            for b in rev.get("boxes", []):
                cname = _normalize_class_alias(str(b["label"]))
                xc, yc, bw, bh = (float(v) for v in b["bbox_yolo"])
                if cname in {"streetlight_ok", "signal_ok", "pole_upright"}:
                    is_contrast = True
                    continue
                if bw <= 0.0 or bh <= 0.0:
                    exclusions["invalid_boxes_dropped"] += 1
                    continue
                boxes.append((cname, round(xc, 6), round(yc, 6), round(bw, 6), round(bh, 6)))
            if len(boxes) == 0:
                # Only treat as negative if explicitly marked background/contrast; otherwise exclude
                exclusions["awaiting_class_only_excluded"] += 1
                continue

        candidates.append(
            {
                "id": rid,
                "source_id": ing["source_id"],
                "domain": "wikimedia_public",
                "image_path": img_path,
                "image_file": f"{rid}.jpg",
                "image_group": str(ing.get("image_group") or rid),
                "sha256": sha,
                "boxes": boxes,
                "is_background_negative": len(boxes) == 0,
                "is_contrast": is_contrast,
                "annotation_provenance": f"human_reviewed_{rev['decision']}",
                "verified_ground_truth": True,
            }
        )

    return candidates, exclusions


def assign_splits_leak_free(
    candidates: list[dict[str, Any]],
    *,
    external_sources: tuple[str, ...] = DEFAULT_EXTERNAL_TEST_SOURCES,
    seed: int = RANDOM_SEED,
) -> dict[str, list[dict[str, Any]]]:
    """Reserve source-isolated external_test BEFORE stratified 70/15/15 image_group splitting."""
    ext_source_set = set(external_sources)

    # Identify clean background groups from EXTERNAL_NEGATIVE_SOURCE (only zero-box confirmed negatives)
    ext_neg_groups: list[str] = []
    for rec in candidates:
        if rec["source_id"] == EXTERNAL_NEGATIVE_SOURCE and rec["is_background_negative"]:
            if rec["image_group"] not in ext_neg_groups:
                ext_neg_groups.append(rec["image_group"])
    rng = random.Random(seed)
    rng.shuffle(ext_neg_groups)
    reserved_ext_neg_groups = set(ext_neg_groups[:EXTERNAL_NEGATIVE_GROUP_CAP])

    external_test: list[dict[str, Any]] = []
    remaining: list[dict[str, Any]] = []

    for rec in candidates:
        if rec["source_id"] in ext_source_set or rec["image_group"] in reserved_ext_neg_groups:
            external_test.append(rec)
        elif rec["source_id"].startswith("wikimedia_"):
            # Reviewed Wikimedia images go to external_test when marked or evenly without cross-split leak
            external_test.append(rec)
        else:
            remaining.append(rec)

    # Group remaining items strictly by image_group
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in remaining:
        groups[rec["image_group"]].append(rec)

    # Determine primary stratum per group for balanced 70/15/15 assignment (rarest hazard class first)
    rarity_order = (
        "fallen_utility_pole",
        "damaged_traffic_signal",
        "broken_streetlight",
        "waterlogging",
        "damaged_road",
        "pothole",
        "leaning_utility_pole",
    )
    strata: dict[str, list[str]] = defaultdict(list)
    for gid in sorted(groups):
        cls_present = {b[0] for item in groups[gid] for b in item["boxes"]}
        primary = next((c for c in rarity_order if c in cls_present), "background_negative")
        strata[primary].append(gid)

    split_buckets: dict[str, list[dict[str, Any]]] = {
        "train": [],
        "val": [],
        "test": [],
        "external_test": external_test,
    }
    for stratum_name in sorted(strata):
        gids = strata[stratum_name]
        rng.shuffle(gids)
        n = len(gids)
        n_train = int(round(n * SPLIT_RATIOS[0]))
        n_val = int(round(n * SPLIT_RATIOS[1]))
        if n >= 3 and n_train == n:
            n_train = n - 2
            n_val = 1
        train_g = gids[:n_train]
        val_g = gids[n_train : n_train + n_val]
        test_g = gids[n_train + n_val :]
        for gid in train_g:
            split_buckets["train"].extend(groups[gid])
        for gid in val_g:
            split_buckets["val"].extend(groups[gid])
        for gid in test_g:
            split_buckets["test"].extend(groups[gid])

    return split_buckets


def evaluate_readiness_gate(
    split_buckets: dict[str, list[dict[str, Any]]],
    classes_cfg: dict[str, Any],
    *,
    min_train_instances: int = READINESS_MIN_TRAIN_INSTANCES,
    min_val_instances: int = READINESS_MIN_VAL_INSTANCES,
    min_test_instances: int = READINESS_MIN_TEST_INSTANCES,
    min_ext_images: int = READINESS_MIN_EXTERNAL_TEST_IMAGES,
) -> tuple[dict[str, Any], list[str]]:
    """Compute per-class split/source metrics and determine A03 eligible training classes."""
    per_class: dict[str, Any] = {}
    eligible_classes: list[str] = []

    target_classes = []
    for cid in sorted(int(k) for k in classes_cfg["unified_classes"]):
        meta = classes_cfg["unified_classes"][cid] if cid in classes_cfg["unified_classes"] else classes_cfg["unified_classes"][str(cid)]
        target_classes.append((str(meta["name"]), meta))

    for cname, meta in target_classes:
        counts: dict[str, dict[str, int]] = {}
        sources_seen: set[str] = set()
        for split_name in ("train", "val", "test", "external_test"):
            imgs = 0
            insts = 0
            for rec in split_buckets[split_name]:
                c_boxes = [b for b in rec["boxes"] if b[0] == cname]
                if c_boxes:
                    imgs += 1
                    insts += len(c_boxes)
                    sources_seen.add(rec["source_id"])
            counts[split_name] = {"images": imgs, "instances": insts}

        reasons: list[str] = []
        if meta.get("auxiliary_only"):
            reasons.append("auxiliary_only_class_never_auto_promoted_to_fallen_pole")
        if counts["train"]["instances"] < min_train_instances:
            reasons.append(f"train_instances {counts['train']['instances']} < {min_train_instances}")
        if counts["val"]["instances"] < min_val_instances:
            reasons.append(f"val_instances {counts['val']['instances']} < {min_val_instances}")
        if counts["test"]["instances"] < min_test_instances:
            reasons.append(f"test_instances {counts['test']['instances']} < {min_test_instances}")
        if counts["external_test"]["images"] < min_ext_images:
            reasons.append(f"external_test_images {counts['external_test']['images']} < {min_ext_images}")

        is_eligible = len(reasons) == 0
        if is_eligible:
            eligible_classes.append(cname)

        per_class[cname] = {
            "category_code": str(meta.get("category_code", cname)),
            "auxiliary_only": bool(meta.get("auxiliary_only", False)),
            "splits": counts,
            "independent_sources": sorted(sources_seen),
            "eligible": is_eligible,
            "status": "ELIGIBLE" if is_eligible else "AWAITING DATA",
            "blocking_reasons": reasons,
        }

    report = {
        "thresholds": {
            "min_train_instances": min_train_instances,
            "min_val_instances": min_val_instances,
            "min_test_instances": min_test_instances,
            "min_external_test_images": min_ext_images,
        },
        "eligible_classes": eligible_classes,
        "awaiting_data_classes": [c for c, v in per_class.items() if not v["eligible"]],
        "manual_only_classes": ["other"],
        "classes": per_class,
    }
    return report, eligible_classes


def compute_source_bias_report(split_buckets: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    """Summarize split x source x class distributions and highlight domain/contrast skew risks."""
    matrix: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    source_summary: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))

    for split_name, items in split_buckets.items():
        for rec in items:
            sid = rec["source_id"]
            source_summary[sid]["images"] += 1
            if rec["is_background_negative"]:
                matrix[split_name][sid]["background_negative"] += 1
                source_summary[sid]["background_negative"] += 1
            for cname in {b[0] for b in rec["boxes"]}:
                cnt = sum(1 for b in rec["boxes"] if b[0] == cname)
                matrix[split_name][sid][cname] += cnt
                source_summary[sid][cname] += cnt

    warnings: list[str] = []
    # Check whether any class has >80% positives from sources lacking same-source negatives
    for cname in ("pothole", "damaged_road", "waterlogging"):
        pos_total = sum(v.get(cname, 0) for v in source_summary.values())
        if pos_total == 0:
            continue
        pos_from_neg_free = sum(
            v.get(cname, 0) for v in source_summary.values() if v.get("background_negative", 0) == 0
        )
        ratio = pos_from_neg_free / float(pos_total)
        if ratio > 0.50:
            warnings.append(
                f"{cname}: {ratio:.1%} of bounding boxes come from positive-only sources lacking same-source negatives; monitor wet-road/contrast false positives carefully in A03."
            )

    return {
        "pune_local_phone_evaluation_performed": False,
        "notes": "No physical field collection performed; external_test uses independent verified public datasets.",
        "source_totals": {k: dict(v) for k, v in sorted(source_summary.items())},
        "by_split_and_source": {
            sp: {src: dict(cls_d) for src, cls_d in sorted(srcs.items())}
            for sp, srcs in matrix.items()
        },
        "source_bias_warnings": warnings,
    }


def build_processed_dataset(
    *,
    interim_dir: Path = INTERIM_DIR,
    ingested_dir: Path = INGESTED_DIR,
    prelabel_dir: Path = PRELABEL_DIR,
    reviewed_dir: Path = REVIEWED_DIR,
    processed_dir: Path = PROCESSED_DIR,
    classes_path: Path = CONFIGS_DIR / "classes.yaml",
    reports_dir: Path = REPORTS_DIR,
    external_sources: tuple[str, ...] = DEFAULT_EXTERNAL_TEST_SOURCES,
    seed: int = RANDOM_SEED,
    min_train_instances: int = READINESS_MIN_TRAIN_INSTANCES,
    min_val_instances: int = READINESS_MIN_VAL_INSTANCES,
    min_test_instances: int = READINESS_MIN_TEST_INSTANCES,
    min_ext_images: int = READINESS_MIN_EXTERNAL_TEST_IMAGES,
) -> dict[str, Any]:
    """Run full A02 unification, leak-free split generation, EXIF stripping, readiness gate, and manifests."""
    classes_cfg = load_yaml(classes_path)
    candidates, exclusions = collect_verified_records(
        interim_dir=interim_dir,
        ingested_dir=ingested_dir,
        prelabel_dir=prelabel_dir,
        reviewed_dir=reviewed_dir,
        classes_path=classes_path,
    )
    split_buckets = assign_splits_leak_free(candidates, external_sources=external_sources, seed=seed)
    readiness, eligible_classes = evaluate_readiness_gate(
        split_buckets,
        classes_cfg,
        min_train_instances=min_train_instances,
        min_val_instances=min_val_instances,
        min_test_instances=min_test_instances,
        min_ext_images=min_ext_images,
    )
    if not eligible_classes:
        reports_dir.mkdir(parents=True, exist_ok=True)
        (reports_dir / "readiness.json").write_text(json.dumps(readiness, indent=2), encoding="utf-8")
        raise RuntimeError("No hazard class satisfied the A02 readiness gate thresholds; aborting data.yaml generation.")

    eligible_id_map = {cname: idx for idx, cname in enumerate(eligible_classes)}

    # Filter out images whose ONLY annotations belong to excluded/awaiting classes (never turn them into false negatives!)
    filtered_buckets: dict[str, list[dict[str, Any]]] = {}
    for split_name, items in split_buckets.items():
        kept_items: list[dict[str, Any]] = []
        for rec in items:
            kept_boxes = [b for b in rec["boxes"] if b[0] in eligible_id_map]
            if kept_boxes or rec["is_background_negative"]:
                kept_items.append({**rec, "eligible_boxes": kept_boxes})
            else:
                exclusions["awaiting_class_only_excluded"] += 1
        filtered_buckets[split_name] = kept_items

    if processed_dir.exists():
        shutil.rmtree(processed_dir)
    manifests_dir = processed_dir / "manifests"
    manifests_dir.mkdir(parents=True, exist_ok=True)

    exif_stripped_count = 0
    split_summary: dict[str, dict[str, Any]] = {}

    for split_name, items in filtered_buckets.items():
        img_out_dir = processed_dir / split_name / "images"
        lbl_out_dir = processed_dir / split_name / "labels"
        img_out_dir.mkdir(parents=True, exist_ok=True)
        lbl_out_dir.mkdir(parents=True, exist_ok=True)

        cls_box_counts: Counter[str] = Counter()
        neg_count = 0
        manifest_rows: list[str] = []

        for rec in items:
            fname = Path(rec["image_file"]).name
            out_img = img_out_dir / fname
            out_lbl = lbl_out_dir / f"{Path(fname).stem}.txt"
            if _safe_strip_exif_copy_or_link(rec["image_path"], out_img):
                exif_stripped_count += 1

            lines = [
                f"{eligible_id_map[cname]} {xc:.6f} {yc:.6f} {bw:.6f} {bh:.6f}"
                for cname, xc, yc, bw, bh in rec["eligible_boxes"]
            ]
            out_lbl.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")

            if lines:
                for cname, *_ in rec["eligible_boxes"]:
                    cls_box_counts[cname] += 1
            else:
                neg_count += 1

            manifest_rows.append(
                json.dumps(
                    {
                        "id": rec["id"],
                        "image_file": f"{split_name}/images/{fname}",
                        "label_file": f"{split_name}/labels/{out_lbl.name}",
                        "source_id": rec["source_id"],
                        "domain": rec["domain"],
                        "image_group": rec["image_group"],
                        "sha256": rec["sha256"],
                        "annotation_provenance": rec["annotation_provenance"],
                        "verified_ground_truth": rec["verified_ground_truth"],
                        "classes": sorted({b[0] for b in rec["eligible_boxes"]}),
                        "box_count": len(lines),
                        "is_background_negative": len(lines) == 0,
                    }
                )
            )

        (manifests_dir / f"{split_name}.jsonl").write_text(
            "\n".join(manifest_rows) + ("\n" if manifest_rows else ""), encoding="utf-8"
        )
        split_summary[split_name] = {
            "images": len(items),
            "unique_groups": len({r["image_group"] for r in items}),
            "boxes": sum(cls_box_counts.values()),
            "background_negatives": neg_count,
            "boxes_by_class": dict(cls_box_counts),
        }

    data_yaml = {
        "path": str(processed_dir),
        "train": "train/images",
        "val": "val/images",
        "test": "test/images",
        "external_test": "external_test/images",
        "nc": len(eligible_classes),
        "names": {idx: cname for idx, cname in enumerate(eligible_classes)},
    }
    (processed_dir / "data.yaml").write_text(yaml.safe_dump(data_yaml, sort_keys=False), encoding="utf-8")

    source_bias = compute_source_bias_report(filtered_buckets)
    exclusions["exif_stripped_during_export"] = exif_stripped_count

    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "readiness.json").write_text(json.dumps(readiness, indent=2), encoding="utf-8")
    (reports_dir / "source_bias_report.json").write_text(json.dumps(source_bias, indent=2), encoding="utf-8")
    (reports_dir / "a02_exclusions.json").write_text(json.dumps(exclusions, indent=2), encoding="utf-8")

    final_summary = {
        "random_seed": seed,
        "eligible_classes": eligible_classes,
        "awaiting_data_classes": readiness["awaiting_data_classes"],
        "splits": split_summary,
        "exclusions": exclusions,
    }
    (reports_dir / "a02_summary.json").write_text(json.dumps(final_summary, indent=2), encoding="utf-8")
    return final_summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Build leak-free A02 processed YOLO dataset and readiness report.")
    parser.add_argument("--interim-dir", type=Path, default=INTERIM_DIR)
    parser.add_argument("--processed-dir", type=Path, default=PROCESSED_DIR)
    parser.add_argument("--seed", type=int, default=RANDOM_SEED)
    args = parser.parse_args()
    summary = build_processed_dataset(
        interim_dir=args.interim_dir,
        processed_dir=args.processed_dir,
        seed=args.seed,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
