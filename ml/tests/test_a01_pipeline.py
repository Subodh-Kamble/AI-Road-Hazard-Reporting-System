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
