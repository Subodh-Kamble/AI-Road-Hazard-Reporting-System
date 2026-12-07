# Road Hazard Annotation Guide (Task A02)

This guide defines consistent bounding-box annotation rules for labelled training sets and human review of AI-generated Grounding DINO pre-labels (`ml/scripts/review_annotations.py`).

---

## 1. General Bounding-Box Rules

1. **Tight Bounding Boxes**: Enclose the full visible hazard extent with minimal extra road/sky padding (`<= 5–10 px` margin).
2. **One Box per Distinct Instance**: Draw separate boxes for clearly separated potholes, fallen poles, or damaged fixtures. Only merge intersecting cracks when they form one continuous alligator-crack network.
3. **Partially Visible / Occluded Objects**:
   - Label partial objects at image edges or behind passing vehicles/water if `>= 40%` of the hazard is visible and unmistakably identifiable.
   - If truncated to an ambiguous fragment (`< 40%` visible), skip rather than guessing.
4. **Minimum Box Size**:
   - Minimum acceptable size is **`>= 8 x 8 px`** at model resolution (`>= 1.25%` of a `640 px` frame edge). Micro-specks below `8 px` or distant horizon blobs are ignored/dropped.
5. **Privacy & EXIF**:
   - All public photographs are EXIF/GPS-stripped and pass face/licence-plate blurring in `ml/scripts/ingest_public_photos.py` before review.

---

## 2. Hazard Classes (`ml/configs/classes.yaml`)

### `pothole` *(backend code: `pothole`)*
- **Definition**: Bowl-shaped cavity, depression, or broken-out void in asphalt/concrete road surface (dry or water-filled).
- **Do NOT label as `pothole`**: Closed manhole covers (`manhole` / `contrast_manhole_cover`), storm drains/sewer grates (`Drain Hole`, `Sewer Cover`), tar-sealed repair patches, speed bumps, or dark tree/vehicle shadows.
- **Ambiguous cases**: If water fills the cavity *with* a clear broken pavement rim (`mendeley_tp95cdvgm8_potholes` style), label `pothole`. If a wide flooded carriageway submerges multiple meters without visible cavity edges, label `waterlogging`.
- **Example overlays**: See audited boxes under `ml/reports/samples/pothole/`.

### `damaged_road` *(backend code: `damaged_road`)*
- **Definition**: Longitudinal, transverse, or alligator cracking (`RDD2022 D00/D10/D20`, `lorenzoarcioni crack`), crumbling/broken road shoulder edges, or broken-up pavement slabs (`Crack-damage-hole`).
- **Do NOT label as `damaged_road`**: Intact concrete expansion joints, painted lane lines, manhole rims, or isolated dirt/gravel patches outside the carriageway.
- **Example overlays**: See audited boxes under `ml/reports/samples/damaged_road/`.

### `waterlogging` *(backend code: `waterlogging`)*
- **Definition**: Standing or flowing accumulation of rainwater covering part of a drivable road or street carriageway. Draw a tight box around the continuous flooded waterlogged carriageway region.
- **Do NOT label as `waterlogging`**: Normal damp/wet reflective asphalt after light rain without standing depth (`contrast_wet_road`), isolated small puddles inside single potholes, rivers/lakes/canals off-road, or indoor pipe leaks.
- **Example overlays**: See audited boxes under `ml/reports/samples/waterlogging/`.

### `broken_streetlight` *(alias `streetlight_damaged`; backend code: `broken_streetlight`)*
- **Definition**: Visibly broken, shattered, dangling, missing luminaire head, knocked-down, or collision-bent streetlamp pole or arm.
- **Do NOT label as `broken_streetlight`**: Intact unlit daytime/dusk streetlights (`streetlight_ok`), car headlights/taillights, indoor lamps, or intact ornamental lanterns.
- **Ambiguous cases**: Night shots showing an entire unlit street corridor with intact hardware do **not** establish physical luminaire damage unless structural breakage or dangling cables are visible; mark `rejected` / exclude rather than guessing.
- **Example overlays**: See `ml/reports/samples/broken_streetlight/` and `ml/reports/wikimedia_samples/broken_streetlight.jpg`.

### `damaged_traffic_signal` *(alias `signal_damaged`; backend code: `damaged_traffic_signal`)*
- **Definition**: Physically damaged housing, shattered/missing lens, detached/hanging signal head, collapsed cross-arm, or collision-tilted traffic signal pole.
- **Do NOT label as `damaged_traffic_signal`**: Undamaged red/amber/green working intersection signals (`signal_ok`), intact turn arrows, or plain metal street-name signs.
- **Example overlays**: See `ml/reports/samples/damaged_traffic_signal/` and `ml/reports/wikimedia_samples/damaged_traffic_signal.jpg`.

### `fallen_utility_pole` *(alias `pole_fallen`; backend code: `fallen_utility_pole`)*
- **Definition**: Snapped, downed, collapsed, or dangerously sagging utility/electric/telephone pole intruding over or beside a roadway.
- **Do NOT label as `fallen_utility_pole`**: Intact upright poles (`pole_upright`) or mildly slanted roadside poles unless severe structural failure/collapse across right-of-way is evident. Notice the auxiliary `leaning_utility_pole` class (`epdcl_pd_defect`) must **never** be automatically merged as `fallen_utility_pole`.
- **Example candidates**: See `ml/reports/wikimedia_samples/fallen_utility_pole.jpg`.

---

## 3. Contrast, Background, and Manual-Only Categories

- **Contrast Classes (`streetlight_ok`, `signal_ok`, `pole_upright`)**: Verified normal non-damaged fixtures (`is_contrast: true`). Contrast classes are **never displayed as hazards**, never generate a hazard verdict, and serve solely as negative contrast against false positives.
- **Background (`is_background_negative: true`)**: Verified scenes containing **zero** target hazards — including clean asphalt roads (`RDD2022`), closed manholes (`kaggle_lorenzoarcioni` manhole-only frames, `contrast_manhole_cover`), dry upright poles (`epdcl Straight_Pole`), damp wet asphalt (`contrast_wet_road`), and confirmed non-hazard street frames.
- **`other`**: Excluded permanently from YOLO training classes; handled manually through citizen/admin/community workflows.
