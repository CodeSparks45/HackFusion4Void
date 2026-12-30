"""Perceptual fingerprints used to spot reused, re-saved or cropped evidence photos.

Uses a 64-bit difference hash (dHash). Besides the whole image, hashes of 125 sub-windows are kept so a
cropped copy of an earlier photo can be matched without re-reading the earlier file. Results are
signals for a human reviewer, never proof.
"""

from __future__ import annotations

from dataclasses import dataclass
from io import BytesIO
import warnings

from PIL import Image, ImageOps, ImageStat

HASH_SIZE = 8
NEAR_DUPLICATE_DISTANCE = 5
CROP_MATCH_DISTANCE = 7
_WORKING_SIZE = 192
_WINDOW_FRACTIONS = (0.9, 0.8, 0.7, 0.6, 0.5)
_WINDOW_POSITIONS = (0.0, 0.25, 0.5, 0.75, 1.0)
_FLAT_STDDEV = 6.0


@dataclass(frozen=True)
class Fingerprint:
    dhash: int
    mirrored: int
    windows: tuple[int, ...]
    is_flat: bool


def _dhash(gray: Image.Image) -> int:
    small = gray.resize((HASH_SIZE + 1, HASH_SIZE), Image.Resampling.LANCZOS)
    pixels = list(small.tobytes())
    value = 0
    for row in range(HASH_SIZE):
        base = row * (HASH_SIZE + 1)
        for col in range(HASH_SIZE):
            value = (value << 1) | (1 if pixels[base + col] > pixels[base + col + 1] else 0)
    return value


def hamming(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def hex64(value: int) -> str:
    return f"{value:016x}"


def from_hex(value: str) -> int:
    return int(value, 16)


def fingerprint_image(data: bytes) -> Fingerprint:
    """Fingerprint raw image bytes. Raises ValueError when the bytes are not a decodable image."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with Image.open(BytesIO(data)) as img:
                img = ImageOps.exif_transpose(img)
                gray = img.convert("L")
                gray.thumbnail((_WORKING_SIZE, _WORKING_SIZE))
                gray.load()
    except Exception as exc:  # Pillow raises many types for bad input
        raise ValueError("Image could not be decoded for fingerprinting.") from exc

    stddev = ImageStat.Stat(gray).stddev[0]
    width, height = gray.size
    windows: list[int] = []
    for fraction in _WINDOW_FRACTIONS:
        win_w, win_h = max(8, int(width * fraction)), max(8, int(height * fraction))
        for fy in _WINDOW_POSITIONS:
            for fx in _WINDOW_POSITIONS:
                left = int((width - win_w) * fx)
                top = int((height - win_h) * fy)
                windows.append(_dhash(gray.crop((left, top, left + win_w, top + win_h))))
    return Fingerprint(
        dhash=_dhash(gray),
        mirrored=_dhash(ImageOps.mirror(gray)),
        windows=tuple(windows),
        is_flat=stddev < _FLAT_STDDEV,
    )


@dataclass(frozen=True)
class FingerprintMatch:
    kind: str  # "NEAR_DUPLICATE" | "CROP_OF_OTHER" | "OTHER_IS_CROP"
    distance: int


def compare_fingerprints(subject: Fingerprint, other: Fingerprint) -> FingerprintMatch | None:
    """Return how `subject` relates to `other`, or None when they look unrelated."""
    if subject.is_flat or other.is_flat:
        return None
    whole = min(hamming(subject.dhash, other.dhash), hamming(subject.mirrored, other.dhash))
    if whole <= NEAR_DUPLICATE_DISTANCE:
        return FingerprintMatch("NEAR_DUPLICATE", whole)
    best_crop = min((hamming(subject.dhash, w) for w in other.windows), default=64)
    if best_crop <= CROP_MATCH_DISTANCE:
        return FingerprintMatch("CROP_OF_OTHER", best_crop)
    best_reverse = min((hamming(other.dhash, w) for w in subject.windows), default=64)
    if best_reverse <= CROP_MATCH_DISTANCE:
        return FingerprintMatch("OTHER_IS_CROP", best_reverse)
    return None
