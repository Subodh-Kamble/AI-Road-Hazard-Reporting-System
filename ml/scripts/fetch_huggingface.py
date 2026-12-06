"""Fetch approved Hugging Face dataset subsets listed in ml/configs/sources.yaml."""

from __future__ import annotations

import argparse
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from common import (
    CONFIGS_DIR,
    RAW_DIR,
    load_yaml,
    summarize_directory_checksum,
    update_download_manifest,
)

ELIGIBLE_STATUSES = {"VERIFIED_ACCEPT", "VERIFIED_AUXILIARY"}


def _list_hf_files(repo: str, subdir: str) -> list[str]:
    files: list[str] = []
    queue = [subdir.strip("/")]
    headers = {"User-Agent": "BE-Project-A01/1.0"}
    while queue:
        current = queue.pop(0)
        url = f"https://huggingface.co/api/datasets/{repo}/tree/main/{current}"
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        for entry in resp.json():
            if entry.get("type") == "directory":
                queue.append(entry["path"])
            elif entry.get("type") == "file":
                files.append(entry["path"])
    return sorted(files)


def _download_hf_file(
    session: requests.Session,
    repo: str,
    subdir: str,
    rel_path: str,
    target_dir: Path,
) -> None:
    sub_rel = Path(rel_path).relative_to(subdir)
    out_path = target_dir / sub_rel
    if out_path.exists() and out_path.stat().st_size > 0:
        return
    out_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://huggingface.co/datasets/{repo}/resolve/main/{rel_path}"
    for attempt in range(4):
        try:
            resp = session.get(url, timeout=60)
            resp.raise_for_status()
            out_path.write_bytes(resp.content)
            return
        except requests.RequestException:
            if attempt == 3:
                raise
            time.sleep(1.5 * (attempt + 1))


def fetch_huggingface_sources(only_ids: set[str] | None = None, force: bool = False) -> None:
    """Download approved Hugging Face subdirectories into ml/data/raw/<source_id>/."""
    sources_cfg = load_yaml(CONFIGS_DIR / "sources.yaml")
    for src in sources_cfg.get("sources", []):
        if src.get("source_type") != "huggingface":
            continue
        source_id = src["id"]
        if only_ids and source_id not in only_ids:
            continue
        if src.get("status") not in ELIGIBLE_STATUSES:
            print(f"[{source_id}] Skipping (status={src.get('status')})")
            continue

        repo = src["hf_repo"]
        subdir = src["hf_subdir"]
        target_dir = RAW_DIR / source_id

        if target_dir.exists() and not force and (target_dir / "dataset.json").exists() and (target_dir / "data.yaml").exists():
            # Verify all files present via file count > 2000 or manifest check
            from common import MANIFEST_PATH
            if MANIFEST_PATH.exists() and source_id in MANIFEST_PATH.read_text(encoding="utf-8"):
                print(f"[{source_id}] Already exists at {target_dir}")
                continue

        if target_dir.exists() and force:
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        print(f"[{source_id}] Listing Hugging Face files under {repo}/{subdir}...", flush=True)
        files = _list_hf_files(repo, subdir)
        print(f"[{source_id}] Downloading {len(files):,} files (resuming any cached)...", flush=True)
        session = requests.Session()
        session.headers.update({"User-Agent": "BE-Project-A01/1.0"})
        adapter = requests.adapters.HTTPAdapter(pool_connections=24, pool_maxsize=24)
        session.mount("https://", adapter)
        with ThreadPoolExecutor(max_workers=16) as pool:
            futures = [
                pool.submit(_download_hf_file, session, repo, subdir, fpath, target_dir)
                for fpath in files
            ]
            for fut in futures:
                fut.result()

        file_count, total_bytes, tree_sha = summarize_directory_checksum(target_dir)
        update_download_manifest(
            source_id,
            {
                "source_url": src["url"],
                "hf_repo": repo,
                "hf_subdir": subdir,
                "licence": src.get("licence_seen"),
                "extracted_files": file_count,
                "extracted_bytes": total_bytes,
                "extracted_tree_sha256": tree_sha,
            },
        )
        print(f"[{source_id}] Done: {file_count:,} files ({total_bytes:,} bytes)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch verified Hugging Face subsets from sources.yaml.")
    parser.add_argument("--id", dest="ids", action="append", help="Specific source id(s) to fetch")
    parser.add_argument("--force", action="store_true", help="Re-download existing directories")
    args = parser.parse_args()
    fetch_huggingface_sources(only_ids=set(args.ids) if args.ids else None, force=args.force)


if __name__ == "__main__":
    main()
