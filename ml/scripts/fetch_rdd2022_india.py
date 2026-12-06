"""Fetch official RDD2022 India subset via Figshare HTTP Range extraction (no 13 GB full download)."""

from __future__ import annotations

import argparse
import io
import shutil
import time
import zipfile
from pathlib import Path

import requests
from common import RAW_DIR, sha256_file, summarize_directory_checksum, update_download_manifest

FIGSHARE_RDD2022_URL = "https://ndownloader.figshare.com/files/38030910"
ZIP_MEMBER = "RDD2022/India.zip"


class HttpRangeFile(io.RawIOBase):
    """Read-only seekable file object backed by HTTP Byte-Range requests with presigned URL refresh."""

    def __init__(self, url: str) -> None:
        super().__init__()
        self.origin_url = url
        self.session = requests.Session()
        self.headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
        self.url = url
        self.url_fetched_at = 0.0
        self.size = self._refresh_presigned_url()
        self.pos = 0

    def _refresh_presigned_url(self) -> int:
        resp = self.session.get(
            self.origin_url,
            headers={**self.headers, "Range": "bytes=0-0"},
            stream=True,
            timeout=30,
        )
        resp.raise_for_status()
        self.url = resp.url
        self.url_fetched_at = time.monotonic()
        content_range = resp.headers.get("Content-Range", "")
        resp.close()
        if "/" not in content_range:
            raise RuntimeError(f"Expected Content-Range header, got {content_range!r}")
        return int(content_range.split("/")[1])

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        if whence == io.SEEK_SET:
            self.pos = offset
        elif whence == io.SEEK_CUR:
            self.pos += offset
        elif whence == io.SEEK_END:
            self.pos = self.size + offset
        else:
            raise ValueError(f"Unsupported whence: {whence}")
        self.pos = max(0, min(self.size, self.pos))
        return self.pos

    def tell(self) -> int:
        return self.pos

    def readinto(self, b: bytearray | memoryview) -> int:
        n = len(b)
        if self.pos >= self.size or n == 0:
            return 0
        end = min(self.size - 1, self.pos + n - 1)
        for attempt in range(4):
            try:
                if time.monotonic() - self.url_fetched_at > 6.0:
                    self._refresh_presigned_url()
                resp = self.session.get(
                    self.url,
                    headers={**self.headers, "Range": f"bytes={self.pos}-{end}"},
                    timeout=(30, 120),
                )
                if resp.status_code == 403:
                    self._refresh_presigned_url()
                    resp = self.session.get(
                        self.url,
                        headers={**self.headers, "Range": f"bytes={self.pos}-{end}"},
                        timeout=(30, 120),
                    )
                resp.raise_for_status()
                data = resp.content
                b[: len(data)] = data
                self.pos += len(data)
                return len(data)
            except requests.RequestException:
                if attempt == 3:
                    raise
                time.sleep(2.0 * (attempt + 1))
                self._refresh_presigned_url()
        return 0


def fetch_rdd2022_india(local_zip: Path | None = None, force: bool = False) -> Path:
    """Download and extract RDD2022 India subset into ml/data/raw/rdd2022_india."""
    target_dir = RAW_DIR / "rdd2022_india"
    archive_path = RAW_DIR / "_archives" / "RDD2022_India.zip"
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    if target_dir.exists() and not force and (target_dir / "India").exists():
        print(f"[rdd2022_india] Already extracted at {target_dir}")
        return target_dir

    if archive_path.exists() and not zipfile.is_zipfile(archive_path):
        archive_path.unlink()

    if local_zip is not None:
        if not local_zip.exists():
            raise FileNotFoundError(f"Local zip not found: {local_zip}")
        shutil.copy2(local_zip, archive_path)
    elif not archive_path.exists() or force:
        part_path = archive_path.with_suffix(".zip.part")
        print(
            f"[rdd2022_india] Locating {ZIP_MEMBER} inside Figshare archive "
            f"(DOI 10.6084/m9.figshare.21431547)...",
            flush=True,
        )
        range_stream = HttpRangeFile(FIGSHARE_RDD2022_URL)
        buffered = io.BufferedReader(range_stream, buffer_size=512 * 1024)
        with zipfile.ZipFile(buffered) as outer_zf:
            info = outer_zf.getinfo(ZIP_MEMBER)
            if info.compress_type == zipfile.ZIP_STORED:
                # Parse 30-byte local file header to compute exact stored byte offset
                buffered.seek(info.header_offset)
                lhdr = buffered.read(30)
                if len(lhdr) < 30 or lhdr[:4] != b"PK\x03\x04":
                    raise RuntimeError("Invalid local ZIP header for India.zip")
                fn_len = int.from_bytes(lhdr[26:28], "little")
                ex_len = int.from_bytes(lhdr[28:30], "little")
                data_start = info.header_offset + 30 + fn_len + ex_len
                total_len = info.file_size
                downloaded = part_path.stat().st_size if (part_path.exists() and not force) else 0
                if downloaded > total_len:
                    downloaded = 0
                mode = "ab" if downloaded > 0 else "wb"
                print(
                    f"[rdd2022_india] Streaming stored member ({total_len:,} bytes) "
                    f"from offset {downloaded:,}...",
                    flush=True,
                )
                chunk_size = 4 * 1024 * 1024
                with part_path.open(mode) as dst:
                    while downloaded < total_len:
                        take = min(chunk_size, total_len - downloaded)
                        start_byte = data_start + downloaded
                        end_byte = start_byte + take - 1
                        for attempt in range(5):
                            try:
                                range_stream._refresh_presigned_url()
                                resp = range_stream.session.get(
                                    range_stream.url,
                                    headers={
                                        **range_stream.headers,
                                        "Range": f"bytes={start_byte}-{end_byte}",
                                    },
                                    timeout=(30, 120),
                                )
                                resp.raise_for_status()
                                payload = resp.content
                                if len(payload) != take:
                                    raise RuntimeError(
                                        f"Short range read: expected {take}, got {len(payload)}"
                                    )
                                dst.write(payload)
                                dst.flush()
                                downloaded += len(payload)
                                pct = (downloaded / total_len) * 100.0
                                print(
                                    f"[rdd2022_india] {downloaded / (1024*1024):.1f} / "
                                    f"{total_len / (1024*1024):.1f} MiB ({pct:.1f}%)",
                                    flush=True,
                                )
                                break
                            except (requests.RequestException, RuntimeError):
                                if attempt == 4:
                                    raise
                                time.sleep(2.0 * (attempt + 1))
            else:
                with outer_zf.open(ZIP_MEMBER) as src, part_path.open("wb") as dst:
                    shutil.copyfileobj(src, dst, length=2 * 1024 * 1024)
        part_path.replace(archive_path)

    zip_size = archive_path.stat().st_size
    zip_sha = sha256_file(archive_path)
    print(f"[rdd2022_india] Archive size={zip_size:,} bytes sha256={zip_sha}")

    if target_dir.exists() and force:
        shutil.rmtree(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive_path, "r") as inner_zf:
        inner_zf.extractall(target_dir)

    file_count, total_bytes, tree_sha = summarize_directory_checksum(target_dir)
    update_download_manifest(
        "rdd2022_india",
        {
            "source_url": "https://doi.org/10.6084/m9.figshare.21431547",
            "download_url": FIGSHARE_RDD2022_URL,
            "zip_member": ZIP_MEMBER,
            "version": "CRDDC2022",
            "licence": "CC BY-SA 4.0",
            "archive_path": str(archive_path),
            "archive_size_bytes": zip_size,
            "archive_sha256": zip_sha,
            "extracted_files": file_count,
            "extracted_bytes": total_bytes,
            "extracted_tree_sha256": tree_sha,
        },
    )
    print(f"[rdd2022_india] Extracted {file_count:,} files ({total_bytes:,} bytes)")
    return target_dir


def main() -> None:
    parser = argparse.ArgumentParser(description="Fetch RDD2022 India subset via Figshare Range API.")
    parser.add_argument("--local-zip", type=Path, default=None, help="Optional manually placed RDD2022_India.zip")
    parser.add_argument("--force", action="store_true", help="Re-download and overwrite existing files")
    args = parser.parse_args()
    fetch_rdd2022_india(local_zip=args.local_zip, force=args.force)


if __name__ == "__main__":
    main()
