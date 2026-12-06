"""Fetch approved Roboflow Universe datasets in YOLOv8 format using ROBOFLOW_API_KEY."""

from __future__ import annotations

import argparse
import os
import shutil

from common import (
    CONFIGS_DIR,
    RAW_DIR,
    load_yaml,
    summarize_directory_checksum,
    update_download_manifest,
)

ELIGIBLE_STATUSES = {"VERIFIED_ACCEPT", "VERIFIED_AUXILIARY"}


def fetch_roboflow_sources(only_ids: set[str] | None = None, force: bool = False) -> None:
    """Export eligible Roboflow projects from sources.yaml in yolov8 format."""
    api_key = os.environ.get("ROBOFLOW_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("ROBOFLOW_API_KEY environment variable is not set.")

    from roboflow import Roboflow

    rf = Roboflow(api_key=api_key)
    sources_cfg = load_yaml(CONFIGS_DIR / "sources.yaml")

    for src in sources_cfg.get("sources", []):
        if src.get("source_type") != "roboflow":
            continue
        source_id = src["id"]
        if only_ids and source_id not in only_ids:
            continue
        if src.get("status") not in ELIGIBLE_STATUSES:
            print(f"[{source_id}] Skipping (status={src.get('status')})")
            continue

        ws = src["roboflow_workspace"]
        proj_slug = src["roboflow_project"]
        ver_num = int(src["roboflow_version"])
        target_dir = RAW_DIR / source_id

        if target_dir.exists() and not force and (target_dir / "data.yaml").exists():
            print(f"[{source_id}] Already exists at {target_dir}")
            continue

        if target_dir.exists() and force:
            shutil.rmtree(target_dir)
        target_dir.mkdir(parents=True, exist_ok=True)

        print(f"[{source_id}] Exporting Roboflow {ws}/{proj_slug} v{ver_num} (yolov8)...")
        project = rf.workspace(ws).project(proj_slug)
        version = project.version(ver_num)
        dataset = version.download("yolov8", location=str(target_dir), overwrite=True)

        file_count, total_bytes, tree_sha = summarize_directory_checksum(target_dir)
        update_download_manifest(
            source_id,
            {
                "source_url": src["url"],
                "roboflow_id": f"{ws}/{proj_slug}/v{ver_num}",
                "version": str(ver_num),
                "export_format": "yolov8",
                "licence": src.get("licence_seen"),
                "classes": project.classes,
                "location": str(getattr(dataset, "location", target_dir)),
                "extracted_files": file_count,
                "extracted_bytes": total_bytes,
                "extracted_tree_sha256": tree_sha,
            },
        )
        print(f"[{source_id}] Done: {file_count:,} files ({total_bytes:,} bytes), sha256={tree_sha[:16]}...")


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch verified Roboflow datasets from sources.yaml.")
    parser.add_argument("--id", dest="ids", action="append", help="Specific source id(s) to fetch")
    parser.add_argument("--force", action="store_true", help="Re-download existing directories")
    args = parser.parse_args()
    fetch_roboflow_sources(only_ids=set(args.ids) if args.ids else None, force=args.force)


if __name__ == "__main__":
    main()
