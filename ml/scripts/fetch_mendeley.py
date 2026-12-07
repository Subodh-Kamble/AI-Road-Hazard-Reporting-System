"""Fetch approved Mendeley Data datasets listed in ml/configs/sources.yaml."""

from __future__ import annotations

import argparse
import shutil
import zipfile

import requests

from common import (
    CONFIGS_DIR,
    RAW_DIR,
    load_yaml,
    sha256_file,
    summarize_directory_checksum,
    update_download_manifest,
)

ELIGIBLE_STATUSES = {"VERIFIED_ACCEPT", "VERIFIED_AUXILIARY"}
HEADERS = {
    "User-Agent": "BE-Project-A01-1-Audit/1.0 (https://github.com/local/road-hazard-audit; academic)"
}


def fetch_mendeley_sources(only_ids: set[str] | None = None, force: bool = False) -> None:
    """Download and extract eligible Mendeley Data archives from sources.yaml."""
    sources_cfg = load_yaml(CONFIGS_DIR / "sources.yaml")
    archives_dir = RAW_DIR / "_archives"
    archives_dir.mkdir(parents=True, exist_ok=True)

    for src in sources_cfg.get("sources", []):
        if src.get("source_type") != "mendeley":
            continue
        source_id = src["id"]
        if only_ids and source_id not in only_ids:
            continue
        if src.get("status") not in ELIGIBLE_STATUSES:
            print(f"[{source_id}] Skipping (status={src.get('status')})", flush=True)
            continue

        dataset_id = src["mendeley_id"]
        version = str(src.get("mendeley_version", "1"))
        target_files = set(src.get("mendeley_files", []))
        target_dir = RAW_DIR / source_id

        if target_dir.exists() and not force and any(target_dir.rglob("*")):
            print(f"[{source_id}] Already exists at {target_dir}", flush=True)
            continue

        if target_dir.exists() and force:
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        import time

        api_url = f"https://data.mendeley.com/public-api/datasets/{dataset_id}/files?folder_id=root&version={version}"
        file_entries = None
        for attempt in range(5):
            try:
                resp = requests.get(api_url, headers=HEADERS, timeout=30)
                if resp.status_code in {429, 500, 502, 503, 504}:
                    raise requests.HTTPError(f"HTTP {resp.status_code}", response=resp)
                resp.raise_for_status()
                file_entries = resp.json()
                break
            except requests.RequestException as exc:
                if attempt == 4:
                    raise
                print(f"[{source_id}] API retry ({attempt + 1}/5): {exc}", flush=True)
                time.sleep(3 * (attempt + 1))
        assert file_entries is not None

        downloaded_records: list[dict[str, object]] = []
        for entry in file_entries:
            fname = entry["filename"]
            if target_files and fname not in target_files:
                continue
            dl_url = entry["content_details"]["download_url"]
            expected_sha = entry["content_details"].get("sha256_hash")
            dest = archives_dir / f"{source_id}__{fname}"

            if not (dest.exists() and expected_sha and sha256_file(dest) == expected_sha):
                print(f"[{source_id}] Downloading {fname} ({entry.get('size', 0):,} bytes)...", flush=True)
                part = dest.with_suffix(dest.suffix + ".part")
                for attempt in range(5):
                    try:
                        with requests.get(dl_url, headers=HEADERS, stream=True, timeout=(30, 120)) as r:
                            if r.status_code in {429, 500, 502, 503, 504}:
                                raise requests.HTTPError(f"HTTP {r.status_code}", response=r)
                            r.raise_for_status()
                            with part.open("wb") as fh:
                                for chunk in r.iter_content(chunk_size=1024 * 1024):
                                    if chunk:
                                        fh.write(chunk)
                        part.replace(dest)
                        break
                    except requests.RequestException as exc:
                        if attempt == 4:
                            raise
                        print(f"[{source_id}] Transient error ({attempt + 1}/5): {exc}", flush=True)
                        import time
                        time.sleep(3 * (attempt + 1))

            actual_sha = sha256_file(dest)
            if expected_sha and actual_sha != expected_sha:
                raise RuntimeError(f"[{source_id}] SHA-256 mismatch on {fname}: {actual_sha} != {expected_sha}")

            downloaded_records.append({"filename": fname, "sha256": actual_sha, "bytes": dest.stat().st_size})
            if fname.lower().endswith(".zip"):
                print(f"[{source_id}] Extracting {fname}...", flush=True)
                with zipfile.ZipFile(dest, "r") as zf:
                    zf.extractall(target_dir)
            else:
                shutil.copy2(dest, target_dir / fname)

        file_count, total_bytes, tree_sha = summarize_directory_checksum(target_dir)
        update_download_manifest(
            source_id,
            {
                "source_url": src["url"],
                "mendeley_id": f"{dataset_id}/v{version}",
                "licence": src.get("licence_seen"),
                "downloaded_files": downloaded_records,
                "extracted_files": file_count,
                "extracted_bytes": total_bytes,
                "extracted_tree_sha256": tree_sha,
            },
        )
        print(f"[{source_id}] Done: {file_count:,} files ({total_bytes:,} bytes)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch approved Mendeley Data datasets.")
    parser.add_argument("--id", dest="ids", action="append", help="Specific source id(s) to fetch")
    parser.add_argument("--force", action="store_true", help="Re-download existing directories")
    args = parser.parse_args()
    fetch_mendeley_sources(only_ids=set(args.ids) if args.ids else None, force=args.force)


if __name__ == "__main__":
    main()
