"""AI-assisted pre-labelling using IDEA-Research/grounding-dino-base (Apache-2.0)."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from common import CONFIGS_DIR, DATA_DIR, REPORTS_DIR, load_yaml

INGESTED_DIR = DATA_DIR / "ingested_public"
PRELABEL_DIR = DATA_DIR / "prelabelled_for_review"

# Order prioritizes underrepresented hazard categories before majority categories and contrast buckets.
DEFAULT_PRIORITY_BUCKETS = (
    "fallen_utility_pole",
    "damaged_traffic_signal",
    "broken_streetlight",
    "waterlogging",
    "damaged_road",
    "pothole",
    "contrast_streetlight",
    "contrast_traffic_signal",
    "contrast_utility_pole",
    "contrast_wet_road",
    "contrast_manhole_cover",
)

CONTRAST_PROMPTS: dict[str, dict[str, Any]] = {
    "contrast_streetlight": {
        "target_label": "streetlight_ok",
        "prompts": ["intact street light", "working lamp post"],
        "box_threshold": 0.32,
        "text_threshold": 0.25,
    },
    "contrast_traffic_signal": {
        "target_label": "signal_ok",
        "prompts": ["traffic light", "traffic signal"],
        "box_threshold": 0.32,
        "text_threshold": 0.25,
    },
    "contrast_utility_pole": {
        "target_label": "pole_upright",
        "prompts": ["upright utility pole", "telephone pole"],
        "box_threshold": 0.32,
        "text_threshold": 0.25,
    },
}


def clamp_box_xyxy_to_yolo(
    x1: float, y1: float, x2: float, y2: float, img_w: int, img_h: int
) -> tuple[float, float, float, float] | None:
    """Convert pixel `(x1, y1, x2, y2)` to clamped normalized `(xc, yc, w, h)`."""
    if img_w <= 0 or img_h <= 0:
        return None
    cx1 = max(0.0, min(float(img_w), x1))
    cy1 = max(0.0, min(float(img_h), y1))
    cx2 = max(0.0, min(float(img_w), x2))
    cy2 = max(0.0, min(float(img_h), y2))
    bw = cx2 - cx1
    bh = cy2 - cy1
    if bw < 8.0 or bh < 8.0:
        return None
    return (
        round(((cx1 + cx2) / 2.0) / img_w, 6),
        round(((cy1 + cy2) / 2.0) / img_h, 6),
        round(bw / img_w, 6),
        round(bh / img_h, 6),
    )


def build_bucket_prompt_spec(
    bucket: str,
    proposal_cfg: dict[str, Any],
) -> tuple[str, str, float, float] | None:
    """Return `(target_label, text_prompt, box_threshold, text_threshold)` for a bucket, or None if background-only."""
    class_prompts = proposal_cfg.get("class_prompts", {})
    if bucket in class_prompts:
        entry = class_prompts[bucket]
        prompts = [str(p).strip() for p in entry.get("prompts", []) if str(p).strip()]
        if not prompts:
            return None
        # Grounding DINO expects lower-cased dot-separated queries.
        text_prompt = ". ".join(p.lower().rstrip(".") for p in prompts) + "."
        return (
            bucket,
            text_prompt,
            float(entry.get("box_threshold", 0.30)),
            float(entry.get("text_threshold", 0.25)),
        )
    if bucket in CONTRAST_PROMPTS:
        c = CONTRAST_PROMPTS[bucket]
        text_prompt = ". ".join(p.lower().rstrip(".") for p in c["prompts"]) + "."
        return (
            str(c["target_label"]),
            text_prompt,
            float(c["box_threshold"]),
            float(c["text_threshold"]),
        )
    return None


def resolve_torch_device() -> str:
    """Use CUDA RTX GPU when available, otherwise CPU fallback."""
    import torch

    return "cuda" if torch.cuda.is_available() else "cpu"


def run_grounding_dino_batch(
    *,
    ingested_dir: Path = INGESTED_DIR,
    prelabel_dir: Path = PRELABEL_DIR,
    proposal_path: Path = CONFIGS_DIR / "annotation_proposal.yaml",
    reports_dir: Path = REPORTS_DIR,
    max_images: int | None = None,
    buckets_filter: set[str] | None = None,
) -> dict[str, Any]:
    """Generate pending_review AI candidate boxes over ingested Wikimedia photographs."""
    import torch
    from transformers import AutoModelForZeroShotObjectDetection, AutoProcessor

    proposal_cfg = load_yaml(proposal_path)
    model_id = str(proposal_cfg.get("prelabeller", {}).get("recommended_model", "IDEA-Research/grounding-dino-base"))

    manifest_path = ingested_dir / "manifest.jsonl"
    if not manifest_path.exists():
        raise FileNotFoundError(f"Missing ingested manifest: {manifest_path}")

    records = [json.loads(line) for line in manifest_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    priority_rank = {b: i for i, b in enumerate(DEFAULT_PRIORITY_BUCKETS)}
    records.sort(key=lambda r: (priority_rank.get(r.get("bucket", ""), 99), r.get("id", "")))

    if buckets_filter:
        records = [r for r in records if r.get("bucket") in buckets_filter]
    if max_images is not None:
        records = records[:max_images]

    device = resolve_torch_device()
    print(f"[prelabel] Loading {model_id} on device={device}...", flush=True)
    processor = AutoProcessor.from_pretrained(model_id)
    model = AutoModelForZeroShotObjectDetection.from_pretrained(model_id).to(device)
    model.eval()

    labels_out_dir = prelabel_dir / "labels"
    previews_dir = prelabel_dir / "previews"
    labels_out_dir.mkdir(parents=True, exist_ok=True)
    previews_dir.mkdir(parents=True, exist_ok=True)

    proposals: list[dict[str, Any]] = []
    stats_by_bucket: dict[str, dict[str, int]] = defaultdict(lambda: {"images": 0, "with_proposals": 0, "boxes": 0})
    rendered_sheets: dict[str, list[tuple[Path, list[dict[str, Any]]]]] = defaultdict(list)

    for idx, rec in enumerate(records, start=1):
        bucket = str(rec.get("bucket") or "misc")
        img_path = ingested_dir / "images" / rec["image_file"]
        if not img_path.exists():
            continue

        spec = build_bucket_prompt_spec(bucket, proposal_cfg)
        proposed_boxes: list[dict[str, Any]] = []

        if spec is not None:
            target_label, text_prompt, box_thr, text_thr = spec
            with Image.open(img_path) as im:
                rgb = im.convert("RGB")
                w, h = rgb.size
                inputs = processor(images=rgb, text=text_prompt, return_tensors="pt").to(device)
                with torch.no_grad():
                    outputs = model(**inputs)
                results = processor.post_process_grounded_object_detection(
                    outputs,
                    inputs.input_ids,
                    threshold=box_thr,
                    text_threshold=text_thr,
                    target_sizes=[(h, w)],
                )[0]

            label_seq = results.get("text_labels") if "text_labels" in results else results["labels"]
            for box_tensor, score_tensor, label_text in zip(
                results["boxes"], results["scores"], label_seq
            ):
                x1, y1, x2, y2 = (float(v) for v in box_tensor.tolist())
                yolo_coords = clamp_box_xyxy_to_yolo(x1, y1, x2, y2, w, h)
                if yolo_coords is None:
                    continue
                xc, yc, bw, bh = yolo_coords
                proposed_boxes.append(
                    {
                        "label": target_label,
                        "confidence": round(float(score_tensor.item()), 4),
                        "matched_phrase": str(label_text),
                        "bbox_yolo": [xc, yc, bw, bh],
                    }
                )
        else:
            with Image.open(img_path) as im:
                w, h = im.size

        lbl_file = labels_out_dir / f"{rec['id']}.json"
        lbl_file.write_text(json.dumps(proposed_boxes, indent=2), encoding="utf-8")

        stats_by_bucket[bucket]["images"] += 1
        if proposed_boxes:
            stats_by_bucket[bucket]["with_proposals"] += 1
            stats_by_bucket[bucket]["boxes"] += len(proposed_boxes)

        if len(rendered_sheets[bucket]) < 12:
            rendered_sheets[bucket].append((img_path, proposed_boxes))

        proposals.append(
            {
                "id": rec["id"],
                "source_id": rec["source_id"],
                "bucket": bucket,
                "candidate_category": rec.get("candidate_category"),
                "is_contrast": bool(rec.get("is_contrast")),
                "image_file": rec["image_file"],
                "ingested_path": rec["ingested_path"],
                "proposal_file": f"labels/{rec['id']}.json",
                "image_group": rec["image_group"],
                "ingested_sha256": rec["ingested_sha256"],
                "width": w,
                "height": h,
                "proposed_box_count": len(proposed_boxes),
                "review_status": "pending_review",
                "verified_ground_truth": False,
                "model_id": model_id,
            }
        )
        if idx % 100 == 0:
            print(f"[prelabel] Processed {idx} / {len(records)} candidates...", flush=True)

    # Render up to 12 proposed overlay thumbnails per bucket for quick inspection
    for bucket, items in rendered_sheets.items():
        cols, cell = 4, (320, 240)
        rows = (len(items) + cols - 1) // cols
        if rows == 0:
            continue
        canvas = Image.new("RGB", (cols * cell[0], rows * cell[1]), (22, 22, 22))
        draw = ImageDraw.Draw(canvas)
        for i, (ip, boxes) in enumerate(items):
            r_i, c_i = divmod(i, cols)
            x0, y0 = c_i * cell[0], r_i * cell[1]
            with Image.open(ip) as im:
                rgb = im.convert("RGB")
                iw, ih = rgb.size
                scale = min((cell[0] - 8) / iw, (cell[1] - 24) / ih)
                nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
                canvas.paste(rgb.resize((nw, nh)), (x0 + 4, y0 + 20))
                for b in boxes:
                    xc, yc, bw, bh = b["bbox_yolo"]
                    bx1 = x0 + 4 + (xc - bw / 2.0) * nw
                    by1 = y0 + 20 + (yc - bh / 2.0) * nh
                    bx2 = x0 + 4 + (xc + bw / 2.0) * nw
                    by2 = y0 + 20 + (yc + bh / 2.0) * nh
                    draw.rectangle([bx1, by1, bx2, by2], outline=(255, 200, 40), width=2)
                    draw.text((bx1 + 2, max(y0 + 20, by1 + 2)), f"{b['label']} {b['confidence']:.2f}", fill=(255, 255, 100))
                draw.text((x0 + 4, y0 + 4), f"{ip.name[:26]} ({len(boxes)})", fill=(220, 220, 220))
        canvas.save(previews_dir / f"{bucket}.jpg", quality=88)

    (prelabel_dir / "proposals.jsonl").write_text(
        "\n".join(json.dumps(p, ensure_ascii=False) for p in proposals) + ("\n" if proposals else ""),
        encoding="utf-8",
    )

    summary = {
        "model_id": model_id,
        "device_used": device,
        "total_processed": len(proposals),
        "total_proposed_boxes": sum(p["proposed_box_count"] for p in proposals),
        "review_status": "pending_review",
        "by_bucket": {k: dict(v) for k, v in sorted(stats_by_bucket.items())},
    }
    reports_dir.mkdir(parents=True, exist_ok=True)
    (reports_dir / "prelabel_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Pre-label ingested public photos with Grounding DINO.")
    parser.add_argument("--ingested-dir", type=Path, default=INGESTED_DIR)
    parser.add_argument("--prelabel-dir", type=Path, default=PRELABEL_DIR)
    parser.add_argument("--max-images", type=int, default=None)
    parser.add_argument("--bucket", dest="buckets", action="append", help="Filter to specific bucket(s)")
    args = parser.parse_args()
    summary = run_grounding_dino_batch(
        ingested_dir=args.ingested_dir,
        prelabel_dir=args.prelabel_dir,
        max_images=args.max_images,
        buckets_filter=set(args.buckets) if args.buckets else None,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
