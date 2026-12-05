"""Perceptual image hashing (64-bit pHash) and visual similarity helpers."""

from io import BytesIO

import imagehash
from PIL import Image, ImageOps


def compute_phash(image_or_bytes: Image.Image | bytes) -> str:
    """Compute a 64-bit perceptual hash hex string (16 lowercase hex chars)."""
    if isinstance(image_or_bytes, (bytes, bytearray)):
        with Image.open(BytesIO(image_or_bytes)) as img:
            transposed = ImageOps.exif_transpose(img)
            return str(imagehash.phash(transposed, hash_size=8))
    return str(imagehash.phash(image_or_bytes, hash_size=8))


def phash_hamming_distance(hash_a: str, hash_b: str) -> int:
    """Return bit-level Hamming distance (0..64) between two 64-bit pHash hex strings."""
    parsed_a = imagehash.hex_to_hash(hash_a.strip())
    parsed_b = imagehash.hex_to_hash(hash_b.strip())
    return int(parsed_a - parsed_b)


def image_similarity_score(hash_a: str, hash_b: str) -> tuple[float, int]:
    """Return `(normalized_similarity_0_to_1, hamming_distance)` from two 64-bit hashes."""
    dist = phash_hamming_distance(hash_a, hash_b)
    score = max(0.0, min(1.0, 1.0 - (dist / 64.0)))
    return score, dist
