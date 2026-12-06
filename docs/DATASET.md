# Road Hazard Dataset Audit & Gap Report (Task A01)

All quantitative counts below are taken directly from verified runs of [convert_voc_to_yolo.py](file:///e:/BE%20PROJECT/ml/scripts/convert_voc_to_yolo.py) ([conversion_summary.json](file:///e:/BE%20PROJECT/ml/data/interim/metadata/conversion_summary.json)) and [audit_dataset.py](file:///e:/BE%20PROJECT/ml/scripts/audit_dataset.py) ([audit_summary.json](file:///e:/BE%20PROJECT/ml/reports/audit_summary.json)) on **2026-12-06**.

---

## 1. Environment & Hardware Record

- **OS:** Microsoft Windows 11 Home Single Language (`10.0.26300`, 64-bit)
- **ML Python Environment:** `ml/.venv` (`Python 3.12.12` via `uv`, isolated from `backend/.venv`)
- **Disk Space:** `E:` `92.5 GB` free (`12.04 GB` used); `C:` `31.95 GB` free
- **GPU:** `NVIDIA GeForce RTX 3050 6GB Laptop GPU` (`6,144 MiB VRAM`, NVIDIA driver `610.91`)
- **Credentials Verified:** Kaggle legacy token (`~/.kaggle/kaggle.json`) and `ROBOFLOW_API_KEY` verified via live authenticated API calls without logging secrets.

---

## 2. Per-Category Audit Table & Verdicts (All 7 Categories)

| Category | Verified Accepted Sources | Positive Images (with class) | Usable Instances (Boxes) | Background Negatives | Domain Match | Licence Status | Verdict | Team Local Phone Photos Still Needed (Positives + Contrast) |
|---|---|---:|---:|---:|---|---|---|---|
| **`pothole`** | `rdd2022_india`, `bharatpothole` | 5,726 (`rdd2022`: 1,531 est.*, `bharatpothole`: 4,196) | **15,408** (`rdd2022`: 3,187; `bharatpothole`: 12,221) | 7,361 combined | Dashcam / vehicle-mounted India roads (`640x640`–`720x720`) | Verified **CC BY-SA 4.0** | **`PARTIAL`** *(dashcam `SUFFICIENT`; phone-angle gap)* | **150+** citizen phone photos for `phone_test` + domain adaptation, plus **100** manhole / drain-cover / shadow contrast negatives |
| **`damaged_road`** | `rdd2022_india` (`D00`, `D10`, `D20` cracks) | 2,445 | **3,644** | 4,483 | Vehicle dashcam (India) — **cracks only**, missing broken road edges / subsided surface | Verified **CC BY-SA 4.0** | **`PARTIAL`** | **200** local phone photos of **broken pavement edges, collapsed asphalt & missing surface** + **100** intact road contrast negatives |
| **`waterlogging`** | `roboflow_waterlogging_cityops`, `convergeone`, `lw9t6`, `xaltb` | 2,238 | **4,434** | 294 (`xaltb`) | Mixed web/street & pre-augmented Roboflow crops/rotations (`47` cross-source pHash overlaps; some muddy non-road plots in `lw9t6`) | Verified **CC BY 4.0** | **`PARTIAL`** | **300** local Indian street phone photos across day, rain & night streetlamp glare + **150** wet-asphalt / drain contrast negatives |
| **`broken_streetlight`** | None usable (`filter/damaged-lamp` = car taillights/headlights + stock watermarks; `hackhive/damaged-lights` = intact unlit daytime streetlights) | **0** | **0** | 0 | No usable streetlamp physical-damage dataset found | Candidate pages checked (**CC BY 4.0**), **all rejected on content** | **`NONE`** | **200** local phone photos of **visibly damaged streetlights** (broken housing, hanging head, bent/snapped pole arm) + **150** intact working/daytime streetlight negatives. *If 200 genuine broken fixtures cannot be photographed locally, keep `broken_streetlight` manual.* |
| **`damaged_traffic_signal`** | None usable (`bosch_small_traffic_lights` & `dtld` are non-commercial and annotate signal colors `Red/Yellow/Green/Off` only; `Programmer-RD-AI` covers signs, no boxes) | **0** | **0** | 0 | No physical signal-damage dataset exists | Rejected (Non-Commercial / wrong task) | **`NONE`** | **150** local phone photos of **visibly damaged traffic signals** + **150** intact working/off signal contrast negatives. *Keep manual (`ai_supported=false`) if fewer than 100 real damaged signals can be collected.* |
| **`fallen_utility_pole`** | `epdcl_pd_defect` (`pole_lean_assessment/object_detection`, `Leaned_Pole` auxiliary only; `0` horizontally downed poles across roadways) | **0** downed (**657** auxiliary `leaning_utility_pole`) | **0** downed (**729** `Leaned_Pole`) | 703 (`Straight_Pole`, Indian smartphone) | Genuine Indian smartphone photos (APEPDCL), but covers tilted/leaning poles only, not downed poles across roads | Verified **CC BY 4.0** | **`NONE`** for downed poles (**`PARTIAL`** if broadened to leaning+fallen pole hazards) | **100** local phone photos of **fallen/severely collapsed utility poles** + **100** upright pole contrast negatives. *If too rare safely, keep manual or restrict AI assist with guide approval.* |
| **`other`** | N/A | N/A | N/A | N/A | Catch-all non-visual / miscellaneous category | N/A | **`NO AI`** | **0** (always routes directly to manual triage; `ai_supported = false`) |

\* *Unified interim total across classes in `audit_summary.json`: `pothole` = `5,726` images / `15,408` boxes; `damaged_road` = `2,445` images / `3,644` boxes; `waterlogging` = `2,238` images / `4,434` boxes; `leaning_utility_pole` = `657` images / `729` boxes (`0` for `broken_streetlight`, `damaged_traffic_signal`, `fallen_utility_pole`).*

---

## 3. Unified Interim Corpus Audit Summary (`ml/data/interim/`)

From [audit_summary.json](file:///e:/BE%20PROJECT/ml/reports/audit_summary.json):

- **Total converted images:** `18,672` (`1,959` unannotated `rdd2022_india` test images skipped)
- **Total bounding boxes:** `24,215` (`0` unmapped labels, `0` invalid/out-of-bounds/degenerate boxes)
- **Background negative images (empty `.txt`):** `8,358`
- **Corrupt / unreadable images:** `0`
- **Resolution distribution:** min `321x384`, median `640x640`, max `3120x4160` (`0` images below backend `320px` minimum!)

### Per-Source Audit Breakdown

| Source ID | Images | Boxes | Background Negatives | Corrupt | Invalid Boxes | Blurry (`Lap<100`) | Dark (`Mean<60`) | `<320px` | Class Box Counts |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `bharatpothole` | 7,074 | 12,221 | 2,878 | 0 | 0 | 175 | 100 | 0 | `pothole`: 12,221 |
| `rdd2022_india` | 7,706 | 6,831 | 4,483 | 0 | 0 | 327 | 9 | 0 | `pothole`: 3,187; `damaged_road`: 3,644 |
| `roboflow_waterlogging_cityops` | 344 | 813 | 0 | 0 | 0 | 0 | 0 | 0 | `waterlogging`: 813 |
| `roboflow_waterlogging_convergeone` | 502 | 1,157 | 0 | 0 | 0 | 2 | 4 | 0 | `waterlogging`: 1,157 |
| `roboflow_waterlogging_lw9t6` | 354 | 967 | 0 | 0 | 0 | 22 | 0 | 0 | `waterlogging`: 967 |
| `roboflow_waterlogging_xaltb` | 1,332 | 1,497 | 294 | 0 | 0 | 7 | 8 | 0 | `waterlogging`: 1,497 |
| `epdcl_pd_defect` | 1,360 | 729 | 703 | 0 | 0 | 55 | 5 | 0 | `leaning_utility_pole`: 729 |
| **Total** | **18,672** | **24,215** | **8,358** | **0** | **0** | **588** | **126** | **0** | — |

### Duplicate & Leakage Warnings (Action Required in A02)
- **Exact SHA-256 duplicates within source:** `86` extra copies (all in `bharatpothole` consecutive/duplicate frames); **exact cross-source:** `0`.
- **Near-duplicates (64-bit pHash Hamming `<= 6`):** `8,493` within-source pairs (primarily video-frame sequences in `bharatpothole` & `rdd2022_india`, plus Roboflow pre-baked augmentations in `convergeone`/`xaltb`) and **`47` cross-source pairs** (overlap between `roboflow_waterlogging_cityops` and `roboflow_waterlogging_convergeone`).
- **A02 Split Rule:** Never perform random image-level train/val/test splits! Group by pHash cluster & source video prefix so near-identical frames or Roboflow augmentations never leak into `val` or `test`.

### Visual Sample Overlay Inspection (`ml/reports/samples/`)
Rendered `20` annotated sample overlays per populated class (`pothole`, `damaged_road`, `waterlogging`, `leaning_utility_pole`) in `ml/reports/samples/` (git-ignored):
- Visual review caught and eliminated two invalid candidates before finalizing `ml/data/interim/`: `roboflow_filter_damaged_lamp` (car headlights/taillights & watermarked Dreamstime stock images) and `roboflow_hackhive_damaged_lights` (normal unlit daytime streetlights labeled `Not Working`).
- Visual review also confirmed `roboflow_waterlogging_convergeone` and `roboflow_waterlogging_xaltb` contain pre-rotated (`90°`/arbitrary angle) exports and `lw9t6` mixes some non-road muddy ground plots — reinforcing the **300-photo** local smartphone collection target for `waterlogging`.
- **Local Phone Collection Blocker for A02:** Currently **0** local citizen smartphone photos have been collected by the 4-member team. Public acquisition, licence auditing, and baseline conversion/audit are complete for A01, and [COLLECTION_PROTOCOL.md](file:///e:/BE%20PROJECT/docs/COLLECTION_PROTOCOL.md) defines the team's collection rules before A02 training/evaluation begins.
