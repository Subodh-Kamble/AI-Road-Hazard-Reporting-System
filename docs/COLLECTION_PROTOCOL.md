# Local Hazard Photo Collection Protocol (4-Member Team)

**Scope:** Field collection of genuine smartphone road-hazard and contrast photographs for **A02** model fine-tuning and local evaluation (`phone_test`).
**Zero-fabrication rule:** Synthetic, AI-generated, Google Street View, stock, or news/social-media images must **never** be added or labeled as real data.

---

## 1. Team & Batch Ownership

All four project team members collect real smartphone photos across assigned municipal zones, road types, and weather conditions. Each outing produces one batch directory named by `session_id`:

`YYYYMMDD_<member_initials>_<area_slug>_s<NN>` (example: `20261210_sk_shivajinagar_s01`)

Each batch includes a `batch_notes.csv` / log recording:
- `session_id`, collector initials, date/time window (IST)
- General area / road class (urban arterial, residential lane, highway junction) — **do not publish raw private home coordinates**
- Weather & lighting (`dry_day`, `overcast`, `rain_wet`, `dusk`, `night_streetlit`)
- Target categories captured and count of contrast negatives

---

## 2. Field Safety Rules (Mandatory)

1. **Never stand on a live traffic lane** to frame a photo. Capture from the footpath, shoulder, pedestrian crossing refuge, or parked-safe curb.
2. **Electrical & Pole Hazards (`fallen_utility_pole`, `broken_streetlight`, `damaged_traffic_signal`):** Maintain at least **10 m clearance** from any leaning/downed pole, exposed cable, or sparking fixture. Never touch poles, junction boxes, or wet puddles near energized hardware.
3. **Rain & Low-Light Safety:** Wear light/reflective outer clothing at dusk/night or in rain; work in pairs when photographing busy junctions.
4. **Waterlogging Depth:** Do not step into deep standing water of unknown depth (hidden open manholes/excavations). Photograph from dry high ground.

---

## 3. Target Conditions & What Counts as Positive vs Contrast

### Visual Variation Matrix
Every category batch should span:
- **Lighting:** Bright sun (hard shadows), overcast, night under streetlamps, wet-surface specular glare / rain.
- **Angles & Distances:** Close-up (`1.5–3 m`, ~30–45° citizen standing angle), medium (`4–8 m` street view), straight-on and oblique (`<=45°`).
- **Surfaces:** Asphalt, concrete, paver blocks, unpaved/broken shoulders.

### Class Criteria & Hard Contrast Negatives
- **`pothole`** *(eval + phone adaptation)*: Phone-angle views alongside **contrast negatives** (manholes, drain grates, sewer covers, repaired asphalt patches, dark shadows).
- **`damaged_road`**: Focus specifically on **broken pavement edges, subsided road chunks, and missing surface layers** (missing from RDD2022 cracks).
- **`waterlogging`**: Roadway puddles/flooded lanes obstructing travel; include **contrast negatives** of damp/wet asphalt without pooling and normal rainwater drains.
- **`broken_streetlight`**: **Must show visible physical damage** (shattered luminaire head, hanging fixture, snapped/bent lamp arm, exposed wiring, tilted pole). **Never** label an unlit daytime upright pole as broken; capture **normal upright streetlights** as contrast negatives.
- **`damaged_traffic_signal`**: **Must show visible physical damage** (tilted/twisted head, broken visor/housing, cracked/missing lens, hanging signal). Capture **normal working/off traffic signals** as contrast negatives.
- **`fallen_utility_pole`**: **Must show visibly fallen, collapsed, severely tilted, or snapped utility poles** obstructing or leaning dangerously over roadways/footpaths. Capture **normal straight upright poles** as contrast negatives.

---

## 4. Camera Settings & File Naming

- **Camera:** Primary rear lens (`1x`, no digital zoom > `1.5x`, no beauty/AI scene filters).
- **Resolution:** Native photo (`>= 1080p` JPEG/HEIC exported to JPEG; backend minimum is `320x320` px).
- **Focus & Motion:** Pause 0.5 s after tapping focus; reject visibly motion-blurred shots on the spot (backend Laplacian blur threshold `< 100`).
- **Orientation:** Mix portrait (`~60%`, typical citizen phone hold) and landscape (`~40%`).
- **File naming before ingestion:** `<session_id>__<category_hint>__<seq:04d>.jpg` (e.g., `20261210_sk_shivajinagar_s01__waterlogging__0001.jpg`).

---

## 5. Privacy, EXIF Stripping & Copyright Compliance

1. **PII Redaction:** Before committing or sharing batches for annotation, inspect every photo and blur all recognizable human faces and vehicle registration plates (OpenCV/manual mask).
2. **Strip EXIF Metadata:** Strip all EXIF GPS coordinates, camera serial numbers, and device metadata from every collected image (matching the backend's EXIF transpose + metadata removal pipeline) before moving into shared team storage.
3. **Consent:** If a photo prominently captures private property interiors or identifiable bystanders, obtain written consent or discard and reshoot from a public angle without bystanders.
4. **Prohibited Sources:** Strictly **no** screenshots from news articles, social media posts, Google Street View, CCTV feeds without authorization, or stock photography websites.
