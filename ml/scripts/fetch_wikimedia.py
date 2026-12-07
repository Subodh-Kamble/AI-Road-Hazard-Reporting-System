"""Fetch permissively licensed real-world hazard and contrast photos from Wikimedia Commons."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from common import DATA_DIR, REPORTS_DIR, update_download_manifest

MW_API_URL = "https://commons.wikimedia.org/w/api.php"
UNLABELLED_DIR = DATA_DIR / "unlabelled_candidates"
HEADERS = {
    "User-Agent": "BE-Project-RoadHazardAudit/1.0 (academic computer-vision dataset curation; python-requests)"
}

ALLOWED_MIMES = {"image/jpeg", "image/png", "image/webp"}
SKIP_TITLE_KEYWORDS = (
    "logo",
    "icon",
    "diagram",
    "schematic",
    "map ",
    ".svg",
    "patent",
    "stamp",
    "1913",
    "1917",
    "1920s",
    "1930s",
)
WATERMARK_KEYWORDS = (
    "alamy",
    "shutterstock",
    "gettyimages",
    "getty images",
    "istock",
    "123rf",
    "dreamstime",
    "depositphotos",
)
LOCATION_HTML_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class QuerySpec:
    """Wikimedia query or category specification mapped to a target candidate bucket."""

    bucket: str
    candidate_category: str
    is_contrast: bool
    categories: tuple[str, ...] = ()
    searches: tuple[str, ...] = ()


DEFAULT_QUERY_SPECS: tuple[QuerySpec, ...] = (
    QuerySpec(
        bucket="broken_streetlight",
        candidate_category="broken_streetlight",
        is_contrast=False,
        categories=("Category:Damaged_street_lights", "Category:Damaged_street_lights_in_Czechia"),
        searches=("broken streetlight", "damaged streetlight", "broken lamppost", "fallen street light"),
    ),
    QuerySpec(
        bucket="damaged_traffic_signal",
        candidate_category="damaged_traffic_signal",
        is_contrast=False,
        categories=(
            "Category:Damaged_traffic_signals",
            "Category:Damaged_traffic_signals_in_Hanoi",
            "Category:Damaged_traffic_signals_on_place_du_18-Novembre_(Colmar)",
        ),
        searches=("damaged traffic signal", "broken traffic light", "fallen traffic signal"),
    ),
    QuerySpec(
        bucket="fallen_utility_pole",
        candidate_category="fallen_utility_pole",
        is_contrast=False,
        categories=(
            "Category:Damaged_utility_poles",
            "Category:Damaged_telephone_poles",
            "Category:Hanging_utility_poles",
            "Category:Leaning_utility_poles",
        ),
        searches=("fallen utility pole", "broken utility pole", "leaning utility pole", "leaning electric pole"),
    ),
    QuerySpec(
        bucket="waterlogging",
        candidate_category="waterlogging",
        is_contrast=False,
        categories=("Category:Flooded_roads", "Category:Flooded_streets", "Category:Flooded_roads_in_Asia"),
        searches=("waterlogged road", "flooded street monsoon", "flooded road street"),
    ),
    QuerySpec(
        bucket="pothole",
        candidate_category="pothole",
        is_contrast=False,
        categories=("Category:Potholes", "Category:Water-filled_potholes"),
        searches=("road pothole", "asphalt pothole"),
    ),
    QuerySpec(
        bucket="damaged_road",
        candidate_category="damaged_road",
        is_contrast=False,
        categories=("Category:Damaged_roads", "Category:Cracks_(road)"),
        searches=("damaged asphalt road", "cracked road pavement"),
    ),
    QuerySpec(
        bucket="contrast_streetlight",
        candidate_category="normal_streetlight",
        is_contrast=True,
        categories=("Category:Street_lights",),
        searches=("street light pole road", "street lamp night road"),
    ),
    QuerySpec(
        bucket="contrast_traffic_signal",
        candidate_category="normal_traffic_signal",
        is_contrast=True,
        categories=("Category:Traffic_lights",),
        searches=("traffic signal intersection road",),
    ),
    QuerySpec(
        bucket="contrast_utility_pole",
        candidate_category="normal_utility_pole",
        is_contrast=True,
        categories=("Category:Utility_poles",),
        searches=("utility pole street",),
    ),
    QuerySpec(
        bucket="contrast_wet_road",
        candidate_category="normal_wet_road",
        is_contrast=True,
        categories=(),
        searches=("wet asphalt road", "wet street rain reflection"),
    ),
    QuerySpec(
        bucket="contrast_manhole_cover",
        candidate_category="normal_manhole_cover",
        is_contrast=True,
        categories=("Category:Manhole_covers",),
        searches=("manhole cover road",),
    ),
)


def strip_html(raw: str | None) -> str:
    """Remove HTML tags and collapse whitespace from Wikimedia extmetadata strings."""
    if not raw:
        return ""
    cleaned = LOCATION_HTML_RE.sub(" ", str(raw))
    return " ".join(cleaned.split()).strip()


def is_permitted_wikimedia_license(license_short: str, usage_terms: str = "") -> tuple[bool, str]:
    """Allow only CC0, CC BY, CC BY-SA, and Public Domain licences (reject NC/ND/proprietary)."""
    text = f"{license_short} {usage_terms}".strip()
    norm = re.sub(r"\s+", " ", text.lower())
    if not norm:
        return False, ""
    if any(bad in norm for bad in ("nc", "non-commercial", "noncommercial", "-nd", "no derivative", "fair use", "copyrighted", "all rights reserved")):
        return False, license_short.strip()

    short_clean = " ".join(license_short.split()).strip()
    short_l = short_clean.lower()
    if short_l.startswith("cc0") or "cc-zero" in short_l or "public domain" in short_l or short_l in {"pd", "pd-self", "pd-usgov"}:
        return True, short_clean or "Public domain"
    if re.match(r"^cc[- ]by(?:[- ]sa)?(?:[- ]\d+\.\d+)?(?:\s+[a-z]{2})?$", short_l) or "creative commons attribution" in norm:
        if "noncommercial" in norm or "nc" in norm or "noderivatives" in norm:
            return False, short_clean
        return True, short_clean or usage_terms.strip()
    return False, short_clean


def build_attribution(title: str, author: str, license_name: str, source_url: str) -> str:
    """Format standard Wikimedia attribution line."""
    author_part = author or "Wikimedia Commons contributor"
    lic_part = license_name or "Open Licence"
    return f"{title} by {author_part}, {lic_part}, via Wikimedia Commons ({source_url})"


def _mw_get(session: requests.Session, params: dict[str, Any], delay_s: float = 0.35) -> dict[str, Any]:
    for attempt in range(4):
        time.sleep(delay_s)
        resp = session.get(MW_API_URL, params={**params, "format": "json"}, headers=HEADERS, timeout=25)
        if resp.status_code in {429, 500, 502, 503, 504}:
            time.sleep(1.5 * (attempt + 1))
            continue
        resp.raise_for_status()
        if not resp.text.strip():
            time.sleep(1.5 * (attempt + 1))
            continue
        return resp.json()
    return {}


def discover_file_titles(
    session: requests.Session,
    spec: QuerySpec,
    max_per_query: int,
) -> list[tuple[str, str]]:
    """Collect unique File: titles and the query/category that matched them."""
    found: dict[str, str] = {}
    for cat in spec.categories:
        data = _mw_get(
            session,
            {
                "action": "query",
                "list": "categorymembers",
                "cmtitle": cat,
                "cmtype": "file",
                "cmlimit": min(100, max_per_query),
            },
        )
        for member in data.get("query", {}).get("categorymembers", []):
            title = member.get("title", "")
            if title.startswith("File:") and title not in found:
                found[title] = cat

    for query in spec.searches:
        data = _mw_get(
            session,
            {
                "action": "query",
                "list": "search",
                "srsearch": f"filetype:bitmap {query}",
                "srnamespace": 6,
                "srlimit": min(50, max_per_query),
            },
        )
        for hit in data.get("query", {}).get("search", []):
            title = hit.get("title", "")
            if title.startswith("File:") and title not in found:
                found[title] = f"search:{query}"

    return list(found.items())


def fetch_imageinfo_batch(session: requests.Session, titles: list[str]) -> list[dict[str, Any]]:
    """Fetch MediaWiki imageinfo + extmetadata in batches of 20 titles."""
    pages_out: list[dict[str, Any]] = []
    for i in range(0, len(titles), 20):
        chunk = titles[i : i + 20]
        data = _mw_get(
            session,
            {
                "action": "query",
                "titles": "|".join(chunk),
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": 1280,
            },
        )
        for page in data.get("query", {}).get("pages", {}).values():
            if page.get("imageinfo"):
                pages_out.append(page)
    return pages_out


def extract_candidate_metadata(page: dict[str, Any], spec: QuerySpec, matched_query: str) -> dict[str, Any] | None:
    """Validate mime, dimensions, non-stock cues, and open licence; return provenance record."""
    title = page.get("title", "")
    title_l = title.lower()
    if any(kw in title_l for kw in SKIP_TITLE_KEYWORDS):
        return None

    ii = page["imageinfo"][0]
    mime = (ii.get("mime") or "").lower()
    width = int(ii.get("width") or 0)
    height = int(ii.get("height") or 0)
    if mime not in ALLOWED_MIMES or width < 320 or height < 240:
        return None

    ext = ii.get("extmetadata") or {}
    lic_short = strip_html((ext.get("LicenseShortName") or {}).get("value"))
    usage_terms = strip_html((ext.get("UsageTerms") or {}).get("value"))
    permitted, normalized_lic = is_permitted_wikimedia_license(lic_short, usage_terms)
    if not permitted:
        return None

    author = strip_html((ext.get("Artist") or {}).get("value"))
    desc = strip_html((ext.get("ImageDescription") or {}).get("value"))
    combined_l = f"{title_l} {author.lower()} {desc.lower()}"
    if any(wm in combined_l for wm in WATERMARK_KEYWORDS):
        return None

    source_url = ii.get("descriptionurl") or f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}"
    download_url = ii.get("thumburl") or ii.get("url")
    original_url = ii.get("url") or download_url
    if not download_url:
        return None

    lat = strip_html((ext.get("GPSLatitude") or {}).get("value"))
    lon = strip_html((ext.get("GPSLongitude") or {}).get("value"))
    cats = strip_html((ext.get("Categories") or {}).get("value"))
    date_orig = strip_html((ext.get("DateTimeOriginal") or {}).get("value"))
    credit = strip_html((ext.get("Credit") or {}).get("value"))

    return {
        "title": title,
        "matched_query": matched_query,
        "source_url": source_url,
        "original_file_url": original_url,
        "download_url": download_url,
        "author": author,
        "credit": credit,
        "license": normalized_lic,
        "attribution": build_attribution(title, author, normalized_lic, source_url),
        "width": width,
        "height": height,
        "mime": mime,
        "event_metadata": {
            "date_time_original": date_orig,
            "categories": cats[:400],
            "description": desc[:400],
        },
        "location_metadata": {
            "gps_latitude": lat or None,
            "gps_longitude": lon or None,
        },
        "candidate_category": spec.candidate_category,
        "bucket": spec.bucket,
        "is_contrast": spec.is_contrast,
        "annotation_status": "contrast_candidate" if spec.is_contrast else "unlabelled_candidate",
        "confirmed_negative": False,
    }


def safe_filename(title: str, sha256_hex: str, ext: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "_", title.removeprefix("File:")).strip("_")
    clean = Path(clean).stem[:64] or "wikimedia"
    return f"{clean}__{sha256_hex[:10]}{ext}"


def fetch_wikimedia_candidates(
    specs: tuple[QuerySpec, ...] = DEFAULT_QUERY_SPECS,
    output_dir: Path = UNLABELLED_DIR,
    max_per_query: int = 40,
    max_per_bucket: int = 80,
) -> dict[str, Any]:
    """Search, licence-verify, and download Wikimedia photos into ml/data/unlabelled_candidates/."""
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = output_dir / "manifest.jsonl"

    existing_records: dict[str, dict[str, Any]] = {}
    seen_shas: set[str] = set()
    if manifest_path.exists():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rec = json.loads(line)
                existing_records[rec["source_url"]] = rec
                seen_shas.add(rec["sha256"])

    session = requests.Session()
    bucket_counts: dict[str, int] = {}
    for rec in existing_records.values():
        b = rec["bucket"]
        bucket_counts[b] = bucket_counts.get(b, 0) + 1

    downloaded_now = 0
    skipped_licence = 0
    skipped_dup = 0

    for spec in specs:
        current_count = bucket_counts.get(spec.bucket, 0)
        if current_count >= max_per_bucket:
            print(f"[{spec.bucket}] Already has {current_count} candidates, skipping.", flush=True)
            continue

        title_pairs = discover_file_titles(session, spec, max_per_query=max_per_query)
        matched_map = dict(title_pairs)
        pages = fetch_imageinfo_batch(session, [t for t, _ in title_pairs])
        bucket_dir = output_dir / spec.bucket
        bucket_dir.mkdir(parents=True, exist_ok=True)

        for page in pages:
            if bucket_counts.get(spec.bucket, 0) >= max_per_bucket:
                break
            title = page.get("title", "")
            meta = extract_candidate_metadata(page, spec, matched_map.get(title, ""))
            if meta is None:
                skipped_licence += 1
                continue
            if meta["source_url"] in existing_records:
                skipped_dup += 1
                continue

            dl_url = meta["download_url"]
            ext = Path(meta["original_file_url"]).suffix.lower()
            if ext not in {".jpg", ".jpeg", ".png", ".webp"}:
                ext = ".jpg"

            time.sleep(0.25)
            try:
                img_resp = session.get(dl_url, headers=HEADERS, timeout=30)
                if not img_resp.ok:
                    continue
                raw_bytes = img_resp.content
                sha = hashlib.sha256(raw_bytes).hexdigest()
                if sha in seen_shas:
                    skipped_dup += 1
                    continue

                fname = safe_filename(title, sha, ext)
                local_path = bucket_dir / fname
                local_path.write_bytes(raw_bytes)

                # Verify decodable raster image
                with Image.open(local_path) as im:
                    im.verify()

                rec = {
                    **meta,
                    "sha256": sha,
                    "local_path": str(local_path.relative_to(DATA_DIR.parent)).replace("\\", "/"),
                }
                existing_records[rec["source_url"]] = rec
                seen_shas.add(sha)
                bucket_counts[spec.bucket] = bucket_counts.get(spec.bucket, 0) + 1
                downloaded_now += 1
            except Exception:
                if "local_path" in locals() and local_path.exists():
                    local_path.unlink(missing_ok=True)
                continue

        print(f"[{spec.bucket}] Total in bucket: {bucket_counts.get(spec.bucket, 0)}", flush=True)

    rows = list(existing_records.values())
    manifest_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + ("\n" if rows else ""),
        encoding="utf-8",
    )

    summary = {
        "total_candidates": len(rows),
        "downloaded_now": downloaded_now,
        "skipped_licence_or_quality": skipped_licence,
        "skipped_duplicates": skipped_dup,
        "bucket_counts": bucket_counts,
        "contrast_count": sum(1 for r in rows if r.get("is_contrast")),
        "hazard_candidate_count": sum(1 for r in rows if not r.get("is_contrast")),
    }
    (REPORTS_DIR / "wikimedia_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    update_download_manifest(
        "wikimedia_commons_candidates",
        {
            "source_url": "https://commons.wikimedia.org/wiki/Main_Page",
            "api_endpoint": MW_API_URL,
            "licence": "Mixed open only (CC0 / CC BY / CC BY-SA / Public domain; NC/ND excluded)",
            "total_candidates": len(rows),
            "bucket_counts": bucket_counts,
        },
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch open-licensed Wikimedia Commons road hazard and contrast photos.")
    parser.add_argument("--max-per-query", type=int, default=40)
    parser.add_argument("--max-per-bucket", type=int, default=80)
    args = parser.parse_args()
    summary = fetch_wikimedia_candidates(
        max_per_query=args.max_per_query,
        max_per_bucket=args.max_per_bucket,
    )
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
