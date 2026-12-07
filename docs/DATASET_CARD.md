# Road Hazard AI Dataset Card (Task A02)

## 1. Dataset Summary
Curated multi-source road hazard object-detection dataset for the **AI-Based Road Hazard Reporting and Verification System** (`ml/data/processed/`), built deterministically (`seed=42`) from audited public repositories with leak-free `image_group` splitting and a strict source-isolated `external_test` holdout.

- **Eligible Training Classes (`nc: 3`)**:
  - `0`: `pothole` (`category_code: pothole`)
  - `1`: `damaged_road` (`category_code: damaged_road`)
  - `2`: `waterlogging` (`category_code: waterlogging`)
- **Classes Marked `AWAITING DATA` (Excluded from A03 `data.yaml`)**:
  - `broken_streetlight` (`streetlight_damaged`): `51` labelled images (`john_saint_suarnaba_damages`) + `80` pre-labelled Wikimedia candidates (`pending_review`).
  - `damaged_traffic_signal` (`signal_damaged`): `13` labelled images (`john_saint_suarnaba_damages`) + `65` pre-labelled Wikimedia candidates (`pending_review`).
  - `fallen_utility_pole` (`pole_fallen`): `0` labelled images (`80` pre-labelled Wikimedia candidates `pending_review`; `657` `epdcl_pd_defect` leaning poles are auxiliary only and never promoted to fallen poles).
- **Manual-Only Class (`other`)**: Excluded from YOLO training; handled through manual citizen/admin/community workflows.
- **Total Processed Images**: `17,253` (`train: 11,314`, `val: 2,445`, `test: 2,403`, `external_test: 1,091`), `20,299` bounding boxes, `8,430` confirmed negative road/pole backgrounds.

---

## 2. Splits & Leak-Free Isolation

| Split | Images | Unique Groups | Boxes | Background Negatives | Isolation & Domain Notes |
|---|---:|---:|---:|---:|---|
| `train` | `11,314` | `10,763` | `12,904` | `5,811` | Grouped 70% stratified split over deduplicated `rdd2022_india`, `bharatpothole`, `kaggle_lorenzoarcioni`, `roboflow_abhay`, `epdcl_pd_defect` negatives, `roboflow_waterlogging_{xaltb,lw9t6,convergeone}` |
| `val` | `2,445` | `2,307` | `2,703` | `1,259` | Disjoint `image_group` 15% split (zero augmentations) |
| `test` | `2,403` | `2,305` | `2,751` | `1,239` | Disjoint `image_group` 15% internal evaluation split |
| `external_test` | `1,091` | `1,055` | `1,941` | `121` | **Source-isolated** independent holdout reserved *before* 70/15/15: `mendeley_tp95cdvgm8_potholes` (`pothole`), `john_saint_suarnaba_damages` (`damaged_road`), `roboflow_waterlogging_cityops` (`waterlogging`), `epdcl_pd_defect` (`Straight_Pole` negatives) |

- **Group Leakage Guarantee**: Zero `image_group` or `SHA-256` hash overlaps across any pair of splits; all `4,158` pre-baked Roboflow `.rf.` augmented copies and `45` cross-source `pHash <= 6` pairs were removed prior to splitting.

---

## 3. Privacy, EXIF, and Attribution Hygiene
- All `6,020` source JPEGs containing EXIF headers were rewritten cleanly without EXIF/GPS tags during export (`ml/data/processed/` contains zero EXIF GPS metadata).
- All `735` ingested Wikimedia Commons photographs in `ml/data/ingested_public/` underwent automated face (`227` regions) and licence-plate (`139` regions) Gaussian blurring, long-edge resizing (`max 1280 px`), EXIF/GPS removal, and full Creative Commons attribution logging (`manifest.jsonl`).

---

## 4. Known Limitations & Source-Bias Warnings
1. **No Pune Local Smartphone Field Evaluation**: By team decision, no physical Pune field collection was conducted. Generalization to local Pune citizen smartphone uploads has **not** been evaluated; `external_test` measures cross-source generalization using verified public street/handheld datasets (`Mendeley tp95cdvgm8`, `john-saint-suarnaba`, `cityops`, `EPDCL`).
2. **Waterlogging Negative Contrast Skew (`source_bias_report.json`)**: `74.5%` of `waterlogging` bounding boxes originate from positive-only Roboflow sources lacking same-source wet-road negatives (only `23` in-source background negatives exist in `roboflow_waterlogging_xaltb`). Dry road backgrounds mitigate generic false positives, but reflective wet asphalt false positives must be evaluated carefully during A03 threshold tuning using Wikimedia `contrast_wet_road` after review.
3. **Unreviewed Wikimedia Pre-Labels Excluded**: All `735` Wikimedia photographs pre-labelled with `IDEA-Research/grounding-dino-base` (`1,366` boxes) remain quarantined (`review_status: pending_review`) outside `ml/data/processed/` until reviewed in `ml/scripts/review_annotations.py`.

---

## 5. Licences & Intended Use
All included training/evaluation sources use permissive academic/open licences (`CC BY 4.0`, `CC BY-SA 4.0`, `MIT`); see [LICENCE_LOG.md](file:///e:/BE%20PROJECT/docs/LICENCE_LOG.md) and [ANNOTATION_GUIDE.md](file:///e:/BE%20PROJECT/docs/ANNOTATION_GUIDE.md). Models trained on this corpus serve strictly as decision-support assistance for road hazard triage alongside human/community verification.
