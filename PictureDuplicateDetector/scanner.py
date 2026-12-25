"""Core engine: discover images, fingerprint them, and group duplicates."""
from __future__ import annotations

import hashlib
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Callable, Iterable, Optional, Union

import numpy as np
from PIL import Image, ImageFile, ImageOps

try:  # iPhone HEIC/HEIF photos (optional add-on)
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIF_SUPPORTED = True
except Exception:  # noqa: BLE001
    HEIF_SUPPORTED = False

# Let Pillow decode slightly truncated files instead of failing outright.
ImageFile.LOAD_TRUNCATED_IMAGES = True
Image.MAX_IMAGE_PIXELS = None  # large photos / scans are legitimate here

IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".tif", ".webp", ".ico",
    ".heic", ".heif",
}
HASH_TYPES = ("phash", "dhash", "ahash")

ProgressCallback = Callable[[int, int, str], None]


class ScanCancelled(Exception):
    """Raised when the user cancels a running scan."""


# --------------------------------------------------------------------------- #
# Image helpers
# --------------------------------------------------------------------------- #
def human_size(num_bytes: float) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{int(size)} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


def is_image_file(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in IMAGE_EXTENSIONS


def to_rgb(im: Image.Image) -> Image.Image:
    """Apply the camera's rotation flag, then convert to RGB (transparency -> white)."""
    try:
        im = ImageOps.exif_transpose(im)
    except Exception:  # noqa: BLE001
        pass
    if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
        rgba = im.convert("RGBA")
        background = Image.new("RGB", rgba.size, (255, 255, 255))
        background.paste(rgba, mask=rgba.split()[-1])
        return background
    return im.convert("RGB")


def display_size(im: Image.Image) -> tuple[int, int]:
    """Width/height as the picture is actually shown (after the rotation flag)."""
    w, h = im.size
    try:
        orientation = im.getexif().get(0x0112, 1)
    except Exception:  # noqa: BLE001
        orientation = 1
    return (h, w) if orientation in (5, 6, 7, 8) else (w, h)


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


_HASH_FUNCS = {"phash": perceptual_hash, "dhash": difference_hash, "ahash": average_hash}

_T = Image.Transpose
# identity, 3 rotations, 2 mirrors, 2 diagonal flips = all 8 ways a picture can be turned
_ORIENTATIONS = [None, _T.ROTATE_90, _T.ROTATE_180, _T.ROTATE_270,
                 _T.FLIP_LEFT_RIGHT, _T.FLIP_TOP_BOTTOM, _T.TRANSPOSE, _T.TRANSVERSE]


def orientation_hashes(rgb: Image.Image, hash_type: str) -> list[str]:
    """Hash the picture in all 8 orientations (used for rotated/flipped matching)."""
    small = rgb.copy()
    small.thumbnail((96, 96), Image.Resampling.LANCZOS)
    fn = _HASH_FUNCS[hash_type]
    return [fn(small if o is None else small.transpose(o)) for o in _ORIENTATIONS]


# --------------------------------------------------------------------------- #
# Discovery and analysis
# --------------------------------------------------------------------------- #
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
    return found


def _md5(path: str) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def analyze_image(path: str, hash_type: str = "phash", rotations: bool = False) -> Optional[dict]:
    """Compute metadata and hashes for one image. Returns None if unreadable."""
    try:
        stat = os.stat(path)
        with Image.open(path) as im:
            width, height = display_size(im)
            if im.format == "JPEG":
                # Fast path: let libjpeg decode at reduced size (still >= 512px).
                im.draft("RGB", (512, 512))
            im.load()
            rgb = to_rgb(im)
        info = {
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
        if rotations:
            info["variants"] = orientation_hashes(rgb, hash_type)
        return info
    except Exception:  # noqa: BLE001
        # Corrupted, unreadable, locked, or not really an image: skip it.
        return None


def scan_folder(
    folders: Union[str, Iterable[str]],
    recursive: bool = True,
    progress: Optional[ProgressCallback] = None,
    workers: int = 4,
    hash_type: str = "phash",
    rotations: bool = False,
    cancel: Optional[threading.Event] = None,
) -> tuple[list[dict], list[str]]:
    """Discover and analyze every image in one or more folders.

    Returns (images, skipped_paths). Raises ScanCancelled if *cancel* is set.
    """
    if isinstance(folders, str):
        folders = [folders]
    seen: set[str] = set()
    paths: list[str] = []
    for folder in folders:
        for p in discover_images(folder, recursive):
            key = os.path.normcase(os.path.abspath(p))
            if key not in seen:  # same file reached through overlapping folders
                seen.add(key)
                paths.append(p)
    paths.sort(key=lambda p: p.lower())

    total = len(paths)
    if progress:
        progress(total, 0, "")
    results: list[dict] = []
    skipped: list[str] = []
    if total == 0:
        return results, skipped

    scanned = 0
    pool = ThreadPoolExecutor(max_workers=max(1, workers))
    try:
        futures = {pool.submit(analyze_image, p, hash_type, rotations): p for p in paths}
        for future in as_completed(futures):
            if cancel is not None and cancel.is_set():
                raise ScanCancelled()
            scanned += 1
            info = future.result()
            if info is not None:
                results.append(info)
            else:
                skipped.append(futures[future])
            if progress:
                progress(total, scanned, os.path.basename(futures[future]))
    except BaseException:
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown(wait=True)
    return results, skipped


# --------------------------------------------------------------------------- #
# Grouping
# --------------------------------------------------------------------------- #
if hasattr(np, "bitwise_count"):  # numpy >= 2.0

    def _popcount(a: np.ndarray) -> np.ndarray:
        return np.bitwise_count(a)

else:  # pragma: no cover
    _TABLE = np.array([bin(i).count("1") for i in range(256)], dtype=np.uint8)

    def _popcount(a: np.ndarray) -> np.ndarray:
        a = np.ascontiguousarray(a)
        return _TABLE[a.view(np.uint8).reshape(a.shape + (8,))].sum(axis=-1)


def quality_key(im: dict) -> tuple:
    """Best copy first: most pixels, then biggest file, then the oldest (likely the original)."""
    return (-(im["width"] * im["height"]), -im["size"], im["modified_ts"])


def find_duplicates(
    images: list[dict],
    threshold: int = 10,
    hash_type: str = "phash",
    rotations: bool = False,
    cancel: Optional[threading.Event] = None,
) -> list[list[dict]]:
    """Group images whose chosen hash is within *threshold* Hamming distance.

    threshold 0 = identical fingerprint, up to 30 = loosely similar.
    Byte-identical files (same MD5) are always grouped together.
    With rotations=True, turned/mirrored copies also match (needs "variants"
    hashes from scan_folder). Each group is sorted best copy first; groups are
    sorted by size, largest first.
    """
    if hash_type not in HASH_TYPES:
        raise ValueError(f"hash_type must be one of {HASH_TYPES}")
    threshold = max(0, min(int(threshold), 64))
    if not images:
        return []

    # Collapse byte-identical files so each distinct picture is compared once.
    by_md5: dict[str, list[dict]] = {}
    for im in images:
        by_md5.setdefault(im["md5"], []).append(im)
    file_sets = list(by_md5.values())
    reps = [files[0] for files in file_sets]
    n = len(reps)

    base = np.array([int(r[hash_type], 16) for r in reps], dtype=np.uint64)
    var = None
    if rotations:
        var = np.array([[int(h, 16) for h in r["variants"]] for r in reps], dtype=np.uint64)

    def distances(i: int, idx: np.ndarray) -> np.ndarray:
        if var is None:
            return _popcount(base[idx] ^ base[i])
        best = _popcount(base[idx] ^ var[i, 0])
        for k in range(1, 8):
            best = np.minimum(best, _popcount(base[idx] ^ var[i, k]))
        return best

    def check_cancel(i: int) -> None:
        if cancel is not None and i % 32 == 0 and cancel.is_set():
            raise ScanCancelled()

    group_of = np.full(n, -1, dtype=np.int64)
    groups: list[list[int]] = []

    # Pass 1: each ungrouped picture collects everything similar to it.
    for i in range(n):
        check_cancel(i)
        if group_of[i] >= 0:
            continue
        rest = np.arange(i + 1, n)
        rest = rest[group_of[rest] < 0]
        hits = rest[distances(i, rest) <= threshold] if rest.size else rest
        if hits.size or len(file_sets[i]) > 1:
            members = [i] + hits.tolist()
            group_of[members] = len(groups)
            groups.append(members)

    # Pass 2: loners that are close to ANY member of a group (not only its first picture).
    grouped = np.nonzero(group_of >= 0)[0]
    if grouped.size:
        for i in range(n):
            check_cancel(i)
            if group_of[i] >= 0:
                continue
            d = distances(i, grouped)
            j = int(np.argmin(d))
            if d[j] <= threshold:
                g = int(group_of[grouped[j]])
                group_of[i] = g
                groups[g].append(i)

    out: list[list[dict]] = []
    for members in groups:
        files: list[dict] = []
        for idx in members:
            files.extend(file_sets[idx])
        files.sort(key=quality_key)
        out.append(files)
    out.sort(key=len, reverse=True)
    return out
