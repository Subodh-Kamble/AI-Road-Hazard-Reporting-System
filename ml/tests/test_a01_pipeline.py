"""Unit tests for A01 label mapping, VOC/YOLO conversion, and dataset audit checks."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image

ML_SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(ML_SCRIPTS))

from audit_dataset import audit_yolo_dataset  # noqa: E402
from common import CONFIGS_DIR, load_yaml  # noqa: E402
from convert_voc_to_yolo import (  # noqa: E402
    build_label_lookup,
    convert_all_sources,
    parse_voc_xml,
    parse_yolo_label_file,
)
from fetch_wikimedia import (  # noqa: E402
    QuerySpec,
    build_attribution,
    extract_candidate_metadata,
    is_permitted_wikimedia_license,
)


def _save_test_image(path: Path, color: tuple[int, int, int] = (90, 120, 150)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (400, 400), color=color)
    for x in range(20, 380, 16):
        for y in range(20, 380, 16):
            img.putpixel((x, y), (20, 20, 20))
    img.save(path, format="JPEG")


def test_label_mapping_covers_all_unified_categories_and_hard_negatives() -> None:
    classes_cfg = load_yaml(CONFIGS_DIR / "classes.yaml")
    name_to_id, raw_to_target = build_label_lookup(classes_cfg)

    for expected_name in (
        "pothole",
        "damaged_road",
        "waterlogging",
        "broken_streetlight",
        "damaged_traffic_signal",
        "fallen_utility_pole",
        "leaning_utility_pole",
    ):
        assert expected_name in name_to_id

    assert raw_to_target["D40"] == "pothole"
    assert raw_to_target["Pothole"] == "pothole"
    assert raw_to_target["D00"] == "damaged_road"
    assert raw_to_target["D10"] == "damaged_road"
    assert raw_to_target["D20"] == "damaged_road"
    assert raw_to_target["crack"] == "damaged_road"
    assert raw_to_target["Crack-damage-hole"] == "damaged_road"
    assert raw_to_target["street light broken"] == "broken_streetlight"
    assert raw_to_target["traffic light broken"] == "damaged_traffic_signal"
    assert raw_to_target["Drain Hole"] == "background_negative"
    assert raw_to_target["Sewer Cover"] == "background_negative"
    assert raw_to_target["manhole"] == "background_negative"
    assert raw_to_target["Straight_Pole"] == "background_negative"

    valid_targets = set(name_to_id.keys()) | {"background_negative", "ignore"}
    for raw_label, target in raw_to_target.items():
        assert target in valid_targets, f"Invalid target {target} for {raw_label}"


def test_voc_and_yolo_conversion_produce_valid_boxes_and_hard_negatives(tmp_path: Path) -> None:
    classes_cfg = load_yaml(CONFIGS_DIR / "classes.yaml")
    name_to_id, raw_to_target = build_label_lookup(classes_cfg)

    # 1. VOC XML with D40 pothole, D10 crack, and out-of-bounds clamp
    xml_path = tmp_path / "sample.xml"
    xml_path.write_text(
        """<annotation>
          <object><name>D40</name><bndbox><xmin>40</xmin><ymin>80</ymin><xmax>200</xmax><ymax>240</ymax></bndbox></object>
          <object><name>D10</name><bndbox><xmin>-10</xmin><ymin>0</ymin><xmax>410</xmax><ymax>100</ymax></bndbox></object>
          <object><name>UnknownThing</name><bndbox><xmin>10</xmin><ymin>10</ymin><xmax>50</xmax><ymax>50</ymax></bndbox></object>
        </annotation>""",
        encoding="utf-8",
    )
    boxes, raw_seen, unmapped, _ = parse_voc_xml(
        xml_path,
        img_width=400,
        img_height=400,
        name_to_id=name_to_id,
        raw_to_target=raw_to_target,
    )
    assert len(boxes) == 2
    assert boxes[0].unified_label == "pothole"
    assert boxes[0].x_center == 0.3
    assert boxes[0].y_center == 0.4
    assert boxes[0].width == 0.4
    assert boxes[0].height == 0.4
    assert boxes[1].unified_label == "damaged_road"
    assert boxes[1].was_clamped is True
    assert 0.0 <= boxes[1].x_center <= 1.0 and 0.0 < boxes[1].width <= 1.0
    assert raw_seen == ["D40", "D10", "UnknownThing"]
    assert unmapped == ["UnknownThing"]

    # 2. Polygon segmentation + hard negative YOLO file
    seg_lbl = tmp_path / "seg.txt"
    seg_lbl.write_text(
        "0 0.1 0.2 0.5 0.2 0.5 0.6 0.1 0.6\n1 0.2 0.2 0.1 0.1\n",
        encoding="utf-8",
    )
    y_boxes, _, _, has_bg = parse_yolo_label_file(
        seg_lbl,
        class_names=["waterlogging", "Sewer Cover"],
        name_to_id=name_to_id,
        raw_to_target=raw_to_target,
    )
    assert len(y_boxes) == 1
    assert y_boxes[0].unified_label == "waterlogging"
    assert y_boxes[0].x_center == 0.3
    assert y_boxes[0].y_center == 0.4
    assert has_bg is True


def test_audit_detects_corrupt_file_invalid_box_and_duplicates(tmp_path: Path) -> None:
    ds_dir = tmp_path / "dataset"
    imgs = ds_dir / "images"
    lbls = ds_dir / "labels"
    meta = ds_dir / "metadata"
    imgs.mkdir(parents=True)
    lbls.mkdir(parents=True)
    meta.mkdir(parents=True)

    # Img 1 + exact duplicate Img 2 across another source
    _save_test_image(imgs / "src_a__train__img1.jpg", color=(80, 110, 140))
    _save_test_image(imgs / "src_b__train__img2.jpg", color=(80, 110, 140))
    # Img 3 with invalid box (width <= 0)
    _save_test_image(imgs / "src_a__train__badbox.jpg", color=(200, 150, 90))
    # Img 4 corrupt JPEG bytes
    (imgs / "src_a__train__corrupt.jpg").write_bytes(b"not-a-valid-jpeg-image")

    (lbls / "src_a__train__img1.txt").write_text("0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
    (lbls / "src_b__train__img2.txt").write_text("0 0.5 0.5 0.2 0.2\n", encoding="utf-8")
    (lbls / "src_a__train__badbox.txt").write_text("0 0.5 0.5 0.0 0.2\n", encoding="utf-8")

    with (meta / "records.jsonl").open("w", encoding="utf-8") as fh:
        for fn, sid in [
            ("src_a__train__img1.jpg", "src_a"),
            ("src_b__train__img2.jpg", "src_b"),
            ("src_a__train__badbox.jpg", "src_a"),
            ("src_a__train__corrupt.jpg", "src_a"),
        ]:
            fh.write(json.dumps({"image_file": fn, "source_id": sid}) + "\n")

    reports_dir = tmp_path / "reports"
    report = audit_yolo_dataset(
        dataset_root=ds_dir,
        reports_root=reports_dir,
        max_samples_per_class=5,
    )
    assert report["total_images"] == 4
    assert report["corrupt_images_count"] == 1
    assert report["corrupt_files"] == ["src_a__train__corrupt.jpg"]
    assert report["invalid_boxes_count"] == 1
    assert report["duplicates"]["exact_cross_source_extra_copies"] >= 1
    assert (reports_dir / "samples" / "pothole").exists()


def test_end_to_end_tiny_converter_and_audit(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    interim = tmp_path / "interim"
    sources_yaml = tmp_path / "sources.yaml"
    sources_yaml.write_text(
        """sources:
  - id: tiny_yolo
    status: VERIFIED_ACCEPT
""",
        encoding="utf-8",
    )
    ds = raw / "tiny_yolo"
    (ds / "train" / "images").mkdir(parents=True)
    (ds / "train" / "labels").mkdir(parents=True)
    (ds / "data.yaml").write_text("names: ['Pothole', 'Sewer Cover']\n", encoding="utf-8")

    _save_test_image(ds / "train" / "images" / "one.jpg")
    (ds / "train" / "labels" / "one.txt").write_text("0 0.5 0.5 0.25 0.25\n", encoding="utf-8")
    _save_test_image(ds / "train" / "images" / "neg.jpg", color=(150, 90, 90))
    (ds / "train" / "labels" / "neg.txt").write_text("1 0.4 0.4 0.2 0.2\n", encoding="utf-8")

    summary = convert_all_sources(
        raw_root=raw,
        interim_root=interim,
        sources_path=sources_yaml,
    )
    assert summary["total_images"] == 2
    assert summary["total_boxes"] == 1
    assert summary["total_background_negatives"] == 1
    assert (interim / "labels" / "tiny_yolo__train__neg.txt").read_text(encoding="utf-8") == ""


def test_wikimedia_license_whitelist_and_attribution() -> None:
    for ok_lic in ("CC0 1.0", "CC BY 4.0", "CC BY-SA 2.0", "CC-BY-3.0", "Public domain", "PD-self"):
        permitted, normalized = is_permitted_wikimedia_license(ok_lic)
        assert permitted is True, f"Expected permissive licence to pass: {ok_lic}"
        assert normalized

    for bad_lic in ("CC BY-NC 4.0", "CC BY-NC-SA 3.0", "CC BY-ND 4.0", "Fair use", "Copyrighted", ""):
        permitted, _ = is_permitted_wikimedia_license(bad_lic)
        assert permitted is False, f"Expected restricted licence to be rejected: {bad_lic}"

    attr = build_attribution(
        "File:Broken_lamp.jpg",
        "Alice Doe",
        "CC BY-SA 4.0",
        "https://commons.wikimedia.org/wiki/File:Broken_lamp.jpg",
    )
    assert "Alice Doe" in attr
    assert "CC BY-SA 4.0" in attr
    assert "commons.wikimedia.org" in attr


def test_wikimedia_metadata_quarantine_and_contrast_flags() -> None:
    hazard_spec = QuerySpec(
        bucket="broken_streetlight",
        candidate_category="broken_streetlight",
        is_contrast=False,
    )
    contrast_spec = QuerySpec(
        bucket="contrast_streetlight",
        candidate_category="normal_streetlight",
        is_contrast=True,
    )
    page = {
        "title": "File:Broken_lamp_street.jpg",
        "imageinfo": [
            {
                "mime": "image/jpeg",
                "width": 1024,
                "height": 768,
                "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Broken_lamp_street.jpg",
                "thumburl": "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Broken_lamp_street.jpg/1280px.jpg",
                "descriptionurl": "https://commons.wikimedia.org/wiki/File:Broken_lamp_street.jpg",
                "extmetadata": {
                    "LicenseShortName": {"value": "CC BY-SA 4.0"},
                    "Artist": {"value": "<a href='#'>Bob Photographer</a>"},
                    "ImageDescription": {"value": "Damaged street light pole after storm"},
                    "GPSLatitude": {"value": "18.5204"},
                    "GPSLongitude": {"value": "73.8567"},
                    "DateTimeOriginal": {"value": "2024-08-15 10:00:00"},
                    "Categories": {"value": "Damaged street lights"},
                },
            }
        ],
    }

    hazard_meta = extract_candidate_metadata(page, hazard_spec, "Category:Damaged_street_lights")
    assert hazard_meta is not None
    assert hazard_meta["annotation_status"] == "unlabelled_candidate"
    assert hazard_meta["confirmed_negative"] is False
    assert hazard_meta["is_contrast"] is False
    assert hazard_meta["author"] == "Bob Photographer"
    assert hazard_meta["location_metadata"]["gps_latitude"] == "18.5204"
    assert "Bob Photographer" in hazard_meta["attribution"]

    contrast_meta = extract_candidate_metadata(page, contrast_spec, "search:street light night")
    assert contrast_meta is not None
    assert contrast_meta["is_contrast"] is True
    assert contrast_meta["annotation_status"] == "contrast_candidate"
    assert contrast_meta["confirmed_negative"] is False

    # Reject non-commercial or watermarked stock
    nc_page = json.loads(json.dumps(page))
    nc_page["imageinfo"][0]["extmetadata"]["LicenseShortName"]["value"] = "CC BY-NC 4.0"
    assert extract_candidate_metadata(nc_page, hazard_spec, "q") is None

    stock_page = json.loads(json.dumps(page))
    stock_page["imageinfo"][0]["extmetadata"]["Artist"]["value"] = "Alamy Stock contributor"
    assert extract_candidate_metadata(stock_page, hazard_spec, "q") is None


def test_converter_deduplication_and_image_group_preservation(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    interim = tmp_path / "interim"
    sources_yaml = tmp_path / "sources.yaml"
    sources_yaml.write_text(
        """sources:
  - id: primary_phone
    status: VERIFIED_ACCEPT
    domain: phone_and_street
    images_subdir: IMG
    labels_subdir: TXT
    yolo_class_names: [pothole, crack, manhole]
  - id: rf_pack
    status: VERIFIED_ACCEPT
    domain: mixed
""",
        encoding="utf-8",
    )

    p_img = raw / "primary_phone" / "IMG"
    p_lbl = raw / "primary_phone" / "TXT"
    p_img.mkdir(parents=True)
    p_lbl.mkdir(parents=True)
    _save_test_image(p_img / "street_001.jpg", color=(60, 100, 160))
    (p_lbl / "street_001.txt").write_text("1 0.5 0.5 0.3 0.2\n", encoding="utf-8")
    _save_test_image(p_img / "manhole_002.jpg", color=(180, 170, 70))
    (p_lbl / "manhole_002.txt").write_text("2 0.5 0.5 0.2 0.2\n", encoding="utf-8")

    rf_dir = raw / "rf_pack"
    (rf_dir / "train" / "images").mkdir(parents=True)
    (rf_dir / "train" / "labels").mkdir(parents=True)
    (rf_dir / "data.yaml").write_text("names: ['pothole']\n", encoding="utf-8")
    # Exact byte duplicate of street_001 + redundant .rf. augmented duplicate
    _save_test_image(rf_dir / "train" / "images" / "dup_jpg.rf.aaa111.jpg", color=(60, 100, 160))
    (rf_dir / "train" / "labels" / "dup_jpg.rf.aaa111.txt").write_text("0 0.5 0.5 0.3 0.2\n", encoding="utf-8")
    _save_test_image(rf_dir / "train" / "images" / "dup_jpg.rf.bbb222.jpg", color=(60, 100, 160))
    (rf_dir / "train" / "labels" / "dup_jpg.rf.bbb222.txt").write_text("0 0.5 0.5 0.3 0.2\n", encoding="utf-8")

    summary = convert_all_sources(
        raw_root=raw,
        interim_root=interim,
        sources_path=sources_yaml,
        deduplicate=True,
    )
    assert summary["deduplication"]["collapsed_rf_augmented"] == 1
    assert summary["deduplication"]["removed_exact_sha256"] == 1
    assert summary["total_images"] == 2
    assert summary["total_background_negatives"] == 1

    records = [
        json.loads(line)
        for line in (interim / "metadata" / "records.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(records) == 2
    for rec in records:
        assert rec["image_group"].startswith("grp_")
        assert len(rec["sha256"]) == 64
        assert rec["is_phone_style"] is True
        assert rec["source_id"] == "primary_phone"
