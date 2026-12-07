"""Unit and integration tests for Task A02 ingestion, review quarantine, splits, EXIF stripping, and readiness."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import yaml
from PIL import Image

ML_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ML_SCRIPTS))

from common import CONFIGS_DIR, load_yaml  # noqa: E402
from ingest_public_photos import blur_regions, ingest_public_candidates  # noqa: E402
from prelabel_candidates import build_bucket_prompt_spec, clamp_box_xyxy_to_yolo  # noqa: E402
from prepare_a02_dataset import build_processed_dataset  # noqa: E402
from review_annotations import record_review_decision, summarize_review_queue  # noqa: E402


def _save_jpeg_with_fake_gps(path: Path, color: tuple[int, int, int] = (90, 130, 170)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (640, 480), color=color)
    # Vary texture deterministically per color so pHash distinguishes synthetic scenes when desired.
    for x in range(10, 630, 24):
        for y in range(10, 470, 24):
            img.putpixel((x, y), ((x + color[0]) % 255, (y + color[1]) % 255, color[2]))
    exif = Image.Exif()
    exif[0x010F] = "TestCamera"
    exif[0x8825] = {1: "N", 2: (18.0, 31.0, 12.0), 3: "E", 4: (73.0, 51.0, 20.0)}
    img.save(path, format="JPEG", exif=exif.tobytes())


def test_classes_yaml_compatibility_with_backend_categories() -> None:
    classes_cfg = load_yaml(CONFIGS_DIR / "classes.yaml")
    backend_codes = {
        "pothole",
        "damaged_road",
        "waterlogging",
        "broken_streetlight",
        "damaged_traffic_signal",
        "fallen_utility_pole",
    }
    mapped_codes = {str(meta["category_code"]) for meta in classes_cfg["unified_classes"].values()}
    assert backend_codes.issubset(mapped_codes)
    assert "other" not in {str(meta["name"]) for meta in classes_cfg["unified_classes"].values()}
    assert "contrast_classes" in classes_cfg
    assert {"streetlight_ok", "signal_ok", "pole_upright"} == set(classes_cfg["contrast_classes"])


def test_ingest_strips_exif_gps_and_blurs_regions(tmp_path: Path) -> None:
    arr = np.full((120, 120, 3), 200, dtype=np.uint8)
    arr[50:70, 50:70] = [10, 10, 10]
    blurred = blur_regions(arr, [(40, 40, 40, 40)], pad_ratio=0.0)
    assert blurred.shape == arr.shape
    assert not np.array_equal(blurred[40:80, 40:80], arr[40:80, 40:80])

    unlabelled = tmp_path / "unlabelled"
    ingested = tmp_path / "ingested"
    img_in = unlabelled / "broken_streetlight" / "sample_gps.jpg"
    _save_jpeg_with_fake_gps(img_in)
    # Confirm input truly carries EXIF tags before ingestion
    with Image.open(img_in) as src_im:
        assert len(src_im.getexif()) > 0

    (unlabelled / "manifest.jsonl").write_text(
        json.dumps(
            {
                "local_path": str(img_in.relative_to(tmp_path)).replace("\\", "/"),
                "bucket": "broken_streetlight",
                "candidate_category": "broken_streetlight",
                "is_contrast": False,
                "source_url": "https://commons.wikimedia.org/wiki/File:Test.jpg",
                "original_file_url": "https://upload.wikimedia.org/test.jpg",
                "author": "Tester",
                "license": "CC BY 4.0",
                "attribution": "Test attribution",
                "event_metadata": {"date_time_original": "2025-05-01 12:00:00"},
                "location_metadata": {"gps_latitude": "18.52", "gps_longitude": "73.85"},
            }
        )
        + "\n",
        encoding="utf-8",
    )

    summary = ingest_public_candidates(
        unlabelled_dir=unlabelled,
        ingested_dir=ingested,
        reports_dir=tmp_path / "reports",
    )
    assert summary["ingested_count"] == 1
    assert summary["exif_gps_stripped_all"] is True

    out_rec = json.loads((ingested / "manifest.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert "gps_latitude" not in out_rec["location_metadata"]
    assert "gps_longitude" not in out_rec["location_metadata"]
    out_img = ingested / "images" / out_rec["image_file"]
    with Image.open(out_img) as clean_im:
        exif = clean_im.getexif()
        assert len(exif) == 0
        assert 0x8825 not in exif


def test_prelabel_helper_and_review_quarantine(tmp_path: Path) -> None:
    cfg = load_yaml(CONFIGS_DIR / "annotation_proposal.yaml")
    spec = build_bucket_prompt_spec("broken_streetlight", cfg)
    assert spec is not None
    assert spec[0] == "broken_streetlight"
    assert build_bucket_prompt_spec("contrast_streetlight", cfg)[0] == "streetlight_ok"
    assert clamp_box_xyxy_to_yolo(10.0, 20.0, 210.0, 220.0, 400, 400) == (0.275, 0.3, 0.5, 0.5)
    assert clamp_box_xyxy_to_yolo(0.0, 0.0, 4.0, 4.0, 400, 400) is None

    ingested = tmp_path / "ingested"
    prelabel = tmp_path / "prelabel"
    reviewed = tmp_path / "reviewed"
    (prelabel / "labels").mkdir(parents=True)
    (ingested / "images" / "waterlogging").mkdir(parents=True)
    _save_jpeg_with_fake_gps(ingested / "images" / "waterlogging" / "w1.jpg", color=(30, 80, 120))
    _save_jpeg_with_fake_gps(ingested / "images" / "waterlogging" / "w2.jpg", color=(60, 140, 200))

    (ingested / "manifest.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "w1",
                        "source_id": "wikimedia_waterlogging",
                        "image_file": "waterlogging/w1.jpg",
                        "ingested_path": "ingested/images/waterlogging/w1.jpg",
                        "bucket": "waterlogging",
                        "is_contrast": False,
                        "image_group": "wg_1",
                        "ingested_sha256": "sha_w1",
                    }
                ),
                json.dumps(
                    {
                        "id": "w2",
                        "source_id": "wikimedia_waterlogging",
                        "image_file": "waterlogging/w2.jpg",
                        "ingested_path": "ingested/images/waterlogging/w2.jpg",
                        "bucket": "waterlogging",
                        "is_contrast": False,
                        "image_group": "wg_2",
                        "ingested_sha256": "sha_w2",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (prelabel / "labels" / "w1.json").write_text(
        json.dumps([{"label": "waterlogging", "confidence": 0.65, "bbox_yolo": [0.5, 0.6, 0.4, 0.3]}]),
        encoding="utf-8",
    )
    (prelabel / "labels" / "w2.json").write_text(
        json.dumps([{"label": "waterlogging", "confidence": 0.55, "bbox_yolo": [0.4, 0.5, 0.3, 0.3]}]),
        encoding="utf-8",
    )
    (prelabel / "proposals.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "id": "w1",
                        "source_id": "wikimedia_waterlogging",
                        "bucket": "waterlogging",
                        "is_contrast": False,
                        "image_file": "waterlogging/w1.jpg",
                        "proposal_file": "labels/w1.json",
                        "image_group": "wg_1",
                        "ingested_sha256": "sha_w1",
                        "review_status": "pending_review",
                    }
                ),
                json.dumps(
                    {
                        "id": "w2",
                        "source_id": "wikimedia_waterlogging",
                        "bucket": "waterlogging",
                        "is_contrast": False,
                        "image_file": "waterlogging/w2.jpg",
                        "proposal_file": "labels/w2.json",
                        "image_group": "wg_2",
                        "ingested_sha256": "sha_w2",
                        "review_status": "pending_review",
                    }
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    # Review w1 as accepted; leave w2 pending_review
    saved = record_review_decision(
        item_id="w1",
        decision="accepted",
        reviewer="alice",
        prelabel_dir=prelabel,
        reviewed_dir=reviewed,
    )
    assert saved["verified_ground_truth"] is True
    q_status = summarize_review_queue(prelabel_dir=prelabel, reviewed_dir=reviewed, reports_dir=tmp_path / "reports")
    assert q_status["reviewed_count"] == 1
    assert q_status["pending_review_count"] == 1


def test_leak_free_splits_external_isolation_readiness_and_exif(tmp_path: Path) -> None:
    interim = tmp_path / "interim"
    (interim / "images").mkdir(parents=True)
    (interim / "labels").mkdir(parents=True)
    (interim / "metadata").mkdir(parents=True)

    # Build tiny synthetic multi-source corpus:
    # - pothole passes lowered readiness thresholds (12 train / 2 val / 2 test / 3 ext_test)
    # - broken_streetlight only has 2 train -> excluded by readiness gate as AWAITING DATA
    # - w_pending is pending_review and must NEVER enter processed/
    records = []
    idx = 0

    def add_sample(source_id: str, group_id: str, cls_id: int | None, n_boxes: int = 1, gps: bool = False) -> None:
        nonlocal idx
        idx += 1
        fname = f"{source_id}__{idx:04d}.jpg"
        lname = f"{source_id}__{idx:04d}.txt"
        img_p = interim / "images" / fname
        color = ((idx * 37) % 240, (idx * 53) % 240, (idx * 71) % 240)
        if gps:
            _save_jpeg_with_fake_gps(img_p, color=color)
        else:
            Image.new("RGB", (320, 320), color=color).save(img_p, format="JPEG")
        if cls_id is not None:
            box_lines = [f"{cls_id} 0.5 0.5 0.25 0.25" for _ in range(n_boxes)]
            (interim / "labels" / lname).write_text("\n".join(box_lines) + "\n", encoding="utf-8")
        else:
            (interim / "labels" / lname).write_text("", encoding="utf-8")
        records.append(
            {
                "image_file": fname,
                "label_file": lname,
                "source_id": source_id,
                "domain": "dashcam",
                "image_group": group_id,
                "sha256": f"sha_{idx:04d}",
                "is_background_negative": cls_id is None,
            }
        )

    # 12 pothole groups in train-eligible pool (so ~8 train, ~2 val, ~2 test)
    for g in range(14):
        # Put 2 images inside group g=0 to verify group never splits across train/val/test
        add_sample("rdd2022_india", f"grp_p_{g}", cls_id=0, n_boxes=2, gps=(g == 0))
        if g == 0:
            add_sample("rdd2022_india", f"grp_p_{g}", cls_id=0, n_boxes=1)

    # 4 confirmed background negatives in rdd2022_india
    for g in range(4):
        add_sample("rdd2022_india", f"grp_neg_{g}", cls_id=None)

    # 2 broken_streetlight samples (too small for gate -> must become AWAITING DATA and excluded)
    add_sample("other_src", "grp_sl_1", cls_id=3, n_boxes=1)
    add_sample("other_src", "grp_sl_2", cls_id=3, n_boxes=1)

    # 3 independent pothole images in external_test source
    for g in range(3):
        add_sample("mendeley_tp95cdvgm8_potholes", f"grp_ext_{g}", cls_id=0, n_boxes=1, gps=True)

    (interim / "metadata" / "records.jsonl").write_text(
        "\n".join(json.dumps(r) for r in records) + "\n",
        encoding="utf-8",
    )

    # Stage an unreviewed prelabel proposal that MUST be excluded
    ingested = tmp_path / "ingested"
    prelabel = tmp_path / "prelabel"
    reviewed = tmp_path / "reviewed"
    (ingested / "images" / "pothole").mkdir(parents=True)
    (prelabel / "labels").mkdir(parents=True)
    _save_jpeg_with_fake_gps(ingested / "images" / "pothole" / "unrev.jpg")
    (ingested / "manifest.jsonl").write_text(
        json.dumps(
            {
                "id": "unrev_1",
                "source_id": "wikimedia_pothole",
                "image_file": "pothole/unrev.jpg",
                "image_group": "grp_unrev_1",
                "ingested_sha256": "sha_unrev_1",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (prelabel / "labels" / "unrev_1.json").write_text(
        json.dumps([{"label": "pothole", "confidence": 0.9, "bbox_yolo": [0.5, 0.5, 0.3, 0.3]}]),
        encoding="utf-8",
    )
    (prelabel / "proposals.jsonl").write_text(
        json.dumps(
            {
                "id": "unrev_1",
                "source_id": "wikimedia_pothole",
                "bucket": "pothole",
                "image_file": "pothole/unrev.jpg",
                "proposal_file": "labels/unrev_1.json",
                "image_group": "grp_unrev_1",
                "ingested_sha256": "sha_unrev_1",
                "review_status": "pending_review",
            }
        )
        + "\n",
        encoding="utf-8",
    )

    processed = tmp_path / "processed"
    reports = tmp_path / "reports"
    summary = build_processed_dataset(
        interim_dir=interim,
        ingested_dir=ingested,
        prelabel_dir=prelabel,
        reviewed_dir=reviewed,
        processed_dir=processed,
        reports_dir=reports,
        external_sources=("mendeley_tp95cdvgm8_potholes",),
        min_train_instances=8,
        min_val_instances=2,
        min_test_instances=2,
        min_ext_images=3,
    )

    assert summary["eligible_classes"] == ["pothole"]
    assert "broken_streetlight" in summary["awaiting_data_classes"]
    assert summary["exclusions"]["pending_review_excluded"] == 1
    assert summary["exclusions"]["awaiting_class_only_excluded"] == 2

    data_yaml = yaml.safe_load((processed / "data.yaml").read_text(encoding="utf-8"))
    assert data_yaml["nc"] == 1
    assert data_yaml["names"] == {0: "pothole"}

    groups_by_split: dict[str, set[str]] = {}
    ext_ids: set[str] = set()
    for sp in ("train", "val", "test", "external_test"):
        rows = [
            json.loads(line)
            for line in (processed / "manifests" / f"{sp}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        groups_by_split[sp] = {r["image_group"] for r in rows}
        for r in rows:
            assert r["id"] != "unrev_1"
            if sp == "external_test":
                ext_ids.add(r["id"])
                assert r["source_id"] == "mendeley_tp95cdvgm8_potholes"
            else:
                assert r["source_id"] != "mendeley_tp95cdvgm8_potholes"

            # Verify zero EXIF GPS and valid contiguous label boxes
            with Image.open(processed / r["image_file"]) as out_im:
                assert 0x8825 not in out_im.getexif()
            lbl_text = (processed / r["label_file"]).read_text(encoding="utf-8")
            for line in lbl_text.splitlines():
                if not line.strip():
                    continue
                parts = line.split()
                assert int(parts[0]) == 0
                xc, yc, bw, bh = (float(x) for x in parts[1:])
                assert 0.0 <= xc <= 1.0 and 0.0 <= yc <= 1.0 and 0.0 < bw <= 1.0 and 0.0 < bh <= 1.0

    # Zero group overlap across splits
    all_sp = list(groups_by_split.values())
    for i in range(len(all_sp)):
        for j in range(i + 1, len(all_sp)):
            assert all_sp[i].isdisjoint(all_sp[j])
    # Zero external_test ID overlap with train/val/test
    for sp in ("train", "val", "test"):
        train_ids = {
            json.loads(line)["id"]
            for line in (processed / "manifests" / f"{sp}.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        }
        assert ext_ids.isdisjoint(train_ids)
