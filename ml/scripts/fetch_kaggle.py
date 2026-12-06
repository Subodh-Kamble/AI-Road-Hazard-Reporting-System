"""Fetch approved Kaggle datasets listed in ml/configs/sources.yaml."""

from __future__ import annotations

import argparse
import json
import shutil
import time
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


def fetch_kaggle_sources(only_ids: set[str] | None = None, force: bool = False) -> None:
    """Authenticate with ~/.kaggle/kaggle.json and download eligible Kaggle datasets."""
    from kaggle.api.kaggle_api_extended import KaggleApi

    api = KaggleApi()
    api.authenticate()

    sources_cfg = load_yaml(CONFIGS_DIR / "sources.yaml")
    archives_dir = RAW_DIR / "_archives"
    archives_dir.mkdir(parents=True, exist_ok=True)

    for src in sources_cfg.get("sources", []):
        if src.get("source_type") != "kaggle":
            continue
        source_id = src["id"]
        if only_ids and source_id not in only_ids:
            continue
        if src.get("status") not in ELIGIBLE_STATUSES:
            print(f"[{source_id}] Skipping (status={src.get('status')})", flush=True)
            continue

        slug = src["kaggle_slug"]
        dataset_name = slug.split("/")[-1]
        target_dir = RAW_DIR / source_id
        archive_path = archives_dir / f"{dataset_name}.zip"
        if target_dir.exists() and not force and any(target_dir.rglob("*")):
            print(f"[{source_id}] Already exists at {target_dir}", flush=True)
            continue

        if target_dir.exists() and force:
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        print(f"[{source_id}] Downloading Kaggle dataset {slug} to {archive_path}...", flush=True)
        part_path = archive_path.with_suffix(".zip.part")
        if force and part_path.exists():
            part_path.unlink()

        from pathlib import Path as _Path

        creds = json.loads((_Path.home() / ".kaggle" / "kaggle.json").read_text(encoding="utf-8"))
        dl_url = f"https://www.kaggle.com/api/v1/datasets/download/{slug}"
        session = requests.Session()
        session.auth = (creds["username"], creds["key"])

        for attempt in range(4):
            try:
                existing = part_path.stat().st_size if part_path.exists() else 0
                headers = {"User-Agent": "BE-Project-A01/1.0"}
                if existing > 0:
                    headers["Range"] = f"bytes={existing}-"
                with session.get(dl_url, headers=headers, stream=True, timeout=(30, 120)) as resp:
                    if resp.status_code == 416:
                        break
                    resp.raise_for_status()
                    is_resume = resp.status_code == 206 and existing > 0
                    mode = "ab" if is_resume else "wb"
                    total_bytes_hdr = resp.headers.get("Content-Length")
                    expected = (int(total_bytes_hdr) + existing) if (is_resume and total_bytes_hdr) else (int(total_bytes_hdr) if total_bytes_hdr else None)
                    written = existing if is_resume else 0
                    last_report = written
                    with part_path.open(mode) as fh:
                        for chunk in resp.iter_content(chunk_size=1024 * 1024):
                            if not chunk:
                                continue
                            fh.write(chunk)
                            written += len(chunk)
                            if written - last_report >= 25 * 1024 * 1024:
                                mb = written / (1024 * 1024)
                                tot_s = f" / {expected / (1024*1024):.1f} MiB" if expected else ""
                                print(f"[{source_id}] Downloaded {mb:.1f}{tot_s} MiB", flush=True)
                                last_report = written
                part_path.replace(archive_path)
                break
            except requests.RequestException as exc:
                print(f"[{source_id}] Transient download error (attempt {attempt + 1}/4): {type(exc).__name__}", flush=True)
                if attempt == 3:
                    raise
                time.sleep(3.0 * (attempt + 1))

        if not archive_path.exists() and part_path.exists():
            part_path.replace(archive_path)

        zip_size = archive_path.stat().st_size
        zip_sha = sha256_file(archive_path)
        print(f"[{source_id}] Archive size={zip_size:,} bytes sha256={zip_sha}", flush=True)

        with zipfile.ZipFile(archive_path, "r") as zf:
            zf.extractall(target_dir)
        api.dataset_metadata(slug, path=str(target_dir))

        meta_file = target_dir / "dataset-metadata.json"
        meta_licenses = []
        if meta_file.exists():
            parsed = json.loads(meta_file.read_text(encoding="utf-8"))
            if isinstance(parsed, str):
                parsed = json.loads(parsed)
            meta_licenses = parsed.get("licenses", [])

        file_count, total_bytes, tree_sha = summarize_directory_checksum(target_dir)
        update_download_manifest(
            source_id,
            {
                "source_url": src["url"],
                "kaggle_slug": slug,
                "licence": src.get("licence_seen"),
                "kaggle_licenses": meta_licenses,
                "archive_path": str(archive_path),
                "archive_size_bytes": zip_size,
                "archive_sha256": zip_sha,
                "extracted_files": file_count,
                "extracted_bytes": total_bytes,
                "extracted_tree_sha256": tree_sha,
            },
        )
        print(
            f"[{source_id}] Done: {file_count:,} files ({total_bytes:,} bytes), sha256={tree_sha[:16]}...",
            flush=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch verified Kaggle datasets from sources.yaml.")
    parser.add_argument("--id", dest="ids", action="append", help="Specific source id(s) to fetch")
    parser.add_argument("--force", action="store_true", help="Re-download existing directories")
    args = parser.parse_args()
    fetch_kaggle_sources(only_ids=set(args.ids) if args.ids else None, force=args.force)


if __name__ == "__main__":
    main()
