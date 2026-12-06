"""Shared utilities for A01 dataset fetching, conversion, and auditing."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

ML_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ML_ROOT.parent
CONFIGS_DIR = ML_ROOT / "configs"
DATA_DIR = ML_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"
INTERIM_DIR = DATA_DIR / "interim"
REPORTS_DIR = ML_ROOT / "reports"
MANIFEST_PATH = RAW_DIR / "download_manifest.json"


def load_yaml(path: Path) -> dict[str, Any]:
    """Load a YAML configuration file cleanly."""
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected mapping in YAML file: {path}")
    return data


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest of a file using streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def summarize_directory_checksum(root: Path) -> tuple[int, int, str]:
    """Compute file count, total bytes, and deterministic SHA-256 over relative paths & file hashes."""
    if not root.exists():
        return 0, 0, ""
    tree_hash = hashlib.sha256()
    file_count = 0
    total_bytes = 0
    for file_path in sorted(p for p in root.rglob("*") if p.is_file()):
        rel = file_path.relative_to(root).as_posix()
        f_size = file_path.stat().st_size
        f_sha = sha256_file(file_path)
        tree_hash.update(f"{rel}:{f_size}:{f_sha}\n".encode("utf-8"))
        file_count += 1
        total_bytes += f_size
    return file_count, total_bytes, tree_hash.hexdigest()


def update_download_manifest(source_id: str, record: dict[str, Any]) -> None:
    """Record or update download metadata (version, date, size, checksums) in download_manifest.json."""
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {}
    if MANIFEST_PATH.exists():
        manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest[source_id] = {
        **record,
        "recorded_at_utc": datetime.now(UTC).isoformat(),
    }
    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
