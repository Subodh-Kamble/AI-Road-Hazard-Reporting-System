# Road Hazard Dataset Acquisition, Annotation & Evaluation Protocol (A01.1)

This document supersedes the initial field-collection plan. By team decision, **mandatory physical field photography by team members is replaced** with an automated, reproducible workflow combining permissively licensed public datasets, Wikimedia Commons real-world photo acquisition, AI-assisted pre-labelling proposals, and computer-based human verification.

---

## 1. Automated Public Photo & Dataset Acquisition Policy

1. **Labelled Object-Detection Datasets**
   - Acquired exclusively from auditable public repositories (Kaggle, Roboflow Universe, Mendeley Data, Hugging Face) via scripted fetchers (`ml/scripts/fetch_kaggle.py`, `ml/scripts/fetch_roboflow.py`, `ml/scripts/fetch_mendeley.py`).
   - Only datasets with verified permissive licences (`CC0`, `CC BY *`, `CC BY-SA *`, `MIT`, `Apache-2.0`) and visual contact-sheet confirmation are marked `VERIFIED_ACCEPT` or `VERIFIED_AUXILIARY` in [sources.yaml](file:///e:/BE%20PROJECT/ml/configs/sources.yaml).
   - Datasets exhibiting normal-object label conflation (e.g., intact daytime streetlamps tagged as broken), watermarked stock scrapes (`Alamy`, `Shutterstock`, `GettyImages`, `CanStock`), off-domain imagery (indoor plumbing, river floods, microscopic texture patches), or `NC`/`ND` restrictions are logged as `VERIFIED_REJECT`.

2. **Wikimedia Commons Open-Photo Acquisition (`ml/scripts/fetch_wikimedia.py`)**
   - Uses the official MediaWiki Action API (`https://commons.wikimedia.org/w/api.php`) with rate-limiting and a descriptive `User-Agent`.
   - **Never scrapes** Google Images, proprietary stock libraries, or copyrighted news portals, and rejects synthetic/AI-generated imagery.
   - Enforces a strict open-licence whitelist (`CC0`, `CC BY *`, `CC BY-SA *`, `Public domain`), rejecting any `NC`, `ND`, `Fair use`, or unverified copyright status.
   - Saves raster bitmap images (`>= 320x240`) into `ml/data/unlabelled_candidates/<bucket>/` and records full provenance in `ml/data/unlabelled_candidates/manifest.jsonl`:
     - `source_url`, `original_file_url`, `download_url`, `author`, `credit`, `license`, `attribution`
     - `sha256`, `width`, `height`, `mime`
     - `event_metadata` (`date_time_original`, `categories`, `description`)
     - `location_metadata` (`gps_latitude`, `gps_longitude`)
     - `candidate_category`, `bucket`, `is_contrast`, `annotation_status`, `confirmed_negative`

---

## 2. Quarantine & Negative-Sample Safety Rules

- **No unannotated hazard candidate is ever treated as a negative background.** Every image in hazard candidate buckets (`broken_streetlight`, `damaged_traffic_signal`, `fallen_utility_pole`, `waterlogging`, `pothole`, `damaged_road`) has `annotation_status: "unlabelled_candidate"` and `confirmed_negative: false` until reviewed and annotated by a human annotator.
- **Confirmed negative / contrast sources** come from two clean paths:
  1. Verified negative labels inside labelled datasets (e.g., `RDD2022 India` zero-hazard frames, `EPDCL` `Straight_Pole`, `lorenzoarcioni` `manhole`-only frames, `Drain Hole` / `Sewer Cover`).
  2. Wikimedia `contrast_*` buckets (`contrast_streetlight`, `contrast_traffic_signal`, `contrast_utility_pole`, `contrast_wet_road`, `contrast_manhole_cover`, `is_contrast: true`), which are curated as contrast candidates and still require human verification before inclusion in A02 training/evaluation negatives.

---

## 3. Computer-Based AI Pre-Labelling & Human Review Workflow (Prepared for A02)

Configuration is defined in [annotation_proposal.yaml](file:///e:/BE%20PROJECT/ml/configs/annotation_proposal.yaml) (no pre-labelling weights or heavy inference packages are installed in A01.1):

1. **Batch Pre-Labelling (A02 prep)**: Run zero-shot open-vocabulary detection (`IDEA-Research/grounding-dino-base`) over `ml/data/unlabelled_candidates/` using per-class text prompts and thresholds (`0.28–0.32`).
2. **Mandatory Human Review (Label Studio / CVAT)**:
   - Import candidate images + YOLO pre-label boxes into a local desktop review queue.
   - Human reviewers **must inspect, adjust box boundaries, correct class names, or reject false detections** on every image before promotion. Raw AI predictions are **never** accepted directly as ground truth.
   - Specific trap checks:
     - `broken_streetlight`: reject normal unlit daytime streetlamps; keep physically broken, shattered, dangling, or knocked-down fixtures.
     - `damaged_traffic_signal`: keep bent, hanging, shattered, or downed signals; reject undamaged multi-aspect traffic lights.
     - `fallen_utility_pole`: distinguish collapsed/snapped/severely leaning poles from intact straight poles (`contrast_utility_pole`).
3. **Privacy & Attribution Hygiene**:
   - Blur or exclude close-up readable faces and licence plates prior to external dataset redistribution.
   - Preserve the formatted Wikimedia `attribution` string from `manifest.jsonl` whenever publishing derived checkpoints/reports relying on `CC BY` / `CC BY-SA` media.

---

## 4. Deduplication & Split-Leakage Prevention (`image_group`)

- `ml/scripts/convert_voc_to_yolo.py` collapses redundant Roboflow `.rf.` pre-augmented copies per base stem, removes cross-dataset exact `SHA-256` duplicates, and removes cross-source perceptual-hash (`pHash <= 6`) duplicates.
- Surviving records are clustered via Union-Find on `(source_id, base_stem)` and within-source `pHash <= 6` into deterministic `image_group` IDs (`grp_00001`, ...).
- When creating A02 splits (no final A02 train/val/test split is created in A01.1), **all images sharing an `image_group` or Wikimedia upload event/burst** must stay in the same split to prevent scene leakage.

---

## 5. Independent External Holdout Evaluation Strategy (A02/A04)

- Because no physical field collection was conducted, **Pune-specific local phone field evaluation has NOT been performed** and must be reported honestly as a domain limitation until local validation media is voluntarily added.
- Instead, **A02/A04** will evaluate cross-source smartphone/street generalization by reserving a strictly isolated `external_test` holdout composed of:
  1. Held-out phone/street `image_group` clusters from independent primary sources (`mendeley_tp95cdvgm8_potholes`, `kaggle_lorenzoarcioni_road_damage` handheld `YYYYMMDD_*` frames, `epdcl_pd_defect`).
  2. Independently sourced, human-verified Wikimedia Commons street hazard and contrast photos (`unlabelled_candidates/` after A02 human annotation).
- Optional future street photographs captured voluntarily can be appended directly using the `manifest.jsonl` schema and ingested into `external_test` without modifying backend or training code.
