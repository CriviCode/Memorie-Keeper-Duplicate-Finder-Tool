"""Core engine: discover images, hash them, and group duplicates."""
from __future__ import annotations

import hashlib
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Callable, Optional

import numpy as np
from PIL import Image, ImageFile

# Let Pillow decode slightly truncated files instead of failing outright.
ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = None  # large photos / scans are legitimate here

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".tif", ".webp", ".ico",
}

HASH_TYPES = ("phash", "dhash", "ahash")

ProgressCallback = Callable[[int, int, str], None]


# --------------------------------------------------------------------------- #
# Perceptual hashes (64-bit, implemented with numpy so no scipy is needed)
# --------------------------------------------------------------------------- #
def _dct_matrix(n: int = 32) -> np.ndarray:
    k = np.arange(n)[:, None]
    i = np.arange(n)[None, :]
    return np.cos(np.pi * (2 * i + 1) * k / (2 * n))


_DCT = _dct_matrix(32)


def _gray(im: Image.Image, size: tuple[int, int]) -> np.ndarray:
    return np.asarray(im.convert("L").resize(size, Image.Resampling.LANCZOS), dtype=np.float64)


def _bits_to_hex(bits: np.ndarray) -> str:
    value = int("".join("1" if b else "0" for b in bits.flatten()), 2)
    return f"{value:016x}"


def average_hash(im: Image.Image) -> str:
    a = _gray(im, (8, 8))
    return _bits_to_hex(a > a.mean())


def difference_hash(im: Image.Image) -> str:
    a = _gray(im, (9, 8))
    return _bits_to_hex(a[:, 1:] > a[:, :-1])


def perceptual_hash(im: Image.Image) -> str:
    a = _gray(im, (32, 32))
    low = (_DCT @ a @ _DCT.T)[:8, :8]
    return _bits_to_hex(low > np.median(low))


def human_size(num_bytes: float) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def is_image_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS


def discover_images(folder: str, recursive: bool = True) -> list[str]:
    """Return absolute paths of all supported images under *folder*."""
    found: list[str] = []
    if recursive:
        for root, _dirs, files in os.walk(folder):
            for name in files:
                if is_image_file(name):
                    found.append(os.path.join(root, name))
    else:
        with os.scandir(folder) as it:
            for entry in it:
                if entry.is_file() and is_image_file(entry.name):
                    found.append(entry.path)
    found.sort(key=lambda p: p.lower())
    return found


def to_rgb(im: Image.Image) -> Image.Image:
    """Convert to RGB, flattening any transparency onto white."""
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


def _md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def analyze_image(path: str) -> Optional[dict]:
    """Compute metadata and hashes for one image. Returns None if unreadable."""
    try:
        stat = os.stat(path)
        with Image.open(path) as im:
            width, height = im.size
            if im.format == "JPEG":
                # Fast path: let libjpeg decode at reduced size (still >= 512px).
                im.draft("RGB", (512, 512))
            im.load()
            rgb = to_rgb(im)
        return {
            "path": path,
            "filename": os.path.basename(path),
            "size": stat.st_size,
            "size_human": human_size(stat.st_size),
            "modified": datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            "modified_ts": stat.st_mtime,
            "width": width,
            "height": height,
            "phash": perceptual_hash(rgb),
            "dhash": difference_hash(rgb),
            "ahash": average_hash(rgb),
            "md5": _md5(path),
        }
    except Exception:
        # Corrupted, unreadable, locked, or not really an image: skip it.
        return None


def scan_folder(
    folder: str,
    recursive: bool = True,
    progress: Optional[ProgressCallback] = None,
    workers: int = 4,
) -> list[dict]:
    """Discover and analyze every image in *folder*."""
    paths = discover_images(folder, recursive)
    total = len(paths)
    if progress:
        progress(total, 0, "")

    results: list[dict] = []
    scanned = 0
    if total == 0:
        return results

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(analyze_image, p): p for p in paths}
        for future in as_completed(futures):
            scanned += 1
            info = future.result()
            if info is not None:
                results.append(info)
            if progress:
                progress(total, scanned, os.path.basename(futures[future]))
    return results


def _popcount(value: int) -> int:
    try:
        return value.bit_count()  # Python 3.10+
    except AttributeError:  # pragma: no cover
        return bin(value).count("1")


def find_duplicates(
    images: list[dict], threshold: int = 10, hash_type: str = "phash"
) -> list[list[dict]]:
    """Group images whose chosen hash is within *threshold* Hamming distance.

    threshold 0 = identical perceptual hash, up to 30 = loosely similar.
    Each group is sorted by file size (largest first); groups are sorted by
    member count (largest first).
    """
    if hash_type not in HASH_TYPES:
        raise ValueError(f"hash_type must be one of {HASH_TYPES}")
    threshold = max(0, min(int(threshold), 64))

    values = [int(img[hash_type], 16) for img in images]
    groups_idx: list[list[int]] = []

    if threshold == 0:
        buckets: dict[int, list[int]] = {}
        for i, v in enumerate(values):
            buckets.setdefault(v, []).append(i)
        groups_idx = [b for b in buckets.values() if len(b) > 1]
    else:
        used = [False] * len(images)
        for i in range(len(images)):
            if used[i]:
                continue
            members = [i]
            vi = values[i]
            for j in range(i + 1, len(images)):
                if not used[j] and _popcount(vi ^ values[j]) <= threshold:
                    members.append(j)
            if len(members) > 1:
                for m in members:
                    used[m] = True
                groups_idx.append(members)

    groups = [
        sorted((images[i] for i in idxs), key=lambda im: im["size"], reverse=True)
        for idxs in groups_idx
    ]
    groups.sort(key=len, reverse=True)
    return groups
