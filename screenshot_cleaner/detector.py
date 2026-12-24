"""Screenshot discovery and local heuristic pre-screening.

Designed as Stage 1 of a two-stage (local rules + AI visual review) pipeline:
- Strictly matches top-level default macOS screenshot filenames (Chinese & English).
- Never touches subdirectories, non-screenshot files, or user-renamed images.
- Detects micro/blank accidental captures, exact duplicates, burst captures,
  and split-screen sidebar differences so AI sidebars with distinct notes are
  never falsely flagged as duplicates.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    from PIL import Image, ImageStat

    HAS_PIL = True
except ImportError:
    HAS_PIL = False

# Default macOS screenshot filename patterns (zh-Hans, zh-Hant, en-US, etc.)
SCREENSHOT_PATTERNS = [
    re.compile(r"^截屏\d{4}-\d{2}-\d{2}\s+\d{2}\.\d{2}\.\d{2}(?:\s*\(\d+\))?\.(png|jpg|jpeg|heic)$", re.IGNORECASE),
    re.compile(r"^螢幕截圖\s*\d{4}-\d{2}-\d{2}\s+.*\.(png|jpg|jpeg|heic)$", re.IGNORECASE),
    re.compile(r"^Screenshot\s+\d{4}-\d{2}-\d{2}\s+at\s+.*\.(png|jpg|jpeg|heic)$", re.IGNORECASE),
    re.compile(r"^Screen\s+Shot\s+\d{4}-\d{2}-\d{2}\s+at\s+.*\.(png|jpg|jpeg|heic)$", re.IGNORECASE),
]

TIMESTAMP_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[^\d]+(\d{2})[\.:](\d{2})[\.:](\d{2})")


@dataclass
class ScreenshotRecord:
    filename: str
    path: str
    size_bytes: int
    mtime_iso: str
    captured_at: Optional[str] = None
    sha256: str = ""
    width: Optional[int] = None
    height: Optional[int] = None
    stddev_luma: Optional[float] = None
    full_dhash: Optional[str] = None
    main_dhash: Optional[str] = None
    sidebar_dhash: Optional[str] = None
    flags: List[str] = field(default_factory=list)
    recommendation: str = "ai_review"  # auto_trash_candidate | protect_sidebar_diff | ai_review
    reason: str = ""
    related_to: Optional[str] = None

    def to_dict(self) -> Dict:
        return asdict(self)


def is_default_screenshot(filename: str) -> bool:
    """Return True only for default macOS screenshot filenames."""
    return any(pat.match(filename) for pat in SCREENSHOT_PATTERNS)


def parse_capture_time(filename: str, fallback_mtime: float) -> datetime:
    """Extract capture timestamp from filename, falling back to file mtime."""
    match = TIMESTAMP_RE.search(filename)
    if match:
        y, mo, d, h, mi, s = (int(x) for x in match.groups())
        try:
            return datetime(y, mo, d, h, mi, s)
        except ValueError:
            pass
    return datetime.fromtimestamp(fallback_mtime)


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _dhash(img: "Image.Image", hash_size: int = 8) -> str:
    """Compute horizontal difference hash (64-bit hex string by default)."""
    resized = img.convert("L").resize((hash_size + 1, hash_size), Image.Resampling.LANCZOS)
    pixels = list(
        resized.get_flattened_data() if hasattr(resized, "get_flattened_data") else resized.getdata()
    )
    bits = 0
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return f"{bits:0{hash_size * hash_size // 4}x}"


def hamming_distance(hex_a: Optional[str], hex_b: Optional[str]) -> Optional[int]:
    if not hex_a or not hex_b or len(hex_a) != len(hex_b):
        return None
    return (int(hex_a, 16) ^ int(hex_b, 16)).bit_count()


def inspect_image(path: Path) -> Tuple[Optional[int], Optional[int], Optional[float], Optional[str], Optional[str], Optional[str]]:
    """Inspect image dimensions, luminance stddev, and split-region dHashes.

    Splits the frame into main content (left 70%) and sidebar (right 30%) to
    avoid false-positive deduplication when an AI/notes sidebar changes while
    the main video/slide stays identical.
    """
    if not HAS_PIL:
        return None, None, None, None, None, None

    with Image.open(path) as img:
        w, h = img.size
        gray = img.convert("L")
        stat = ImageStat.Stat(gray)
        stddev = round(float(stat.stddev[0]), 2)

        full_h = _dhash(gray)
        split_x = max(1, int(w * 0.70))
        main_crop = gray.crop((0, 0, split_x, h))
        sidebar_crop = gray.crop((split_x, 0, w, h))
        main_h = _dhash(main_crop)
        sidebar_h = _dhash(sidebar_crop) if (w - split_x) >= 16 else full_h
        return w, h, stddev, full_h, main_h, sidebar_h


def scan_desktop(
    desktop_dir: Path,
    micro_bytes_threshold: int = 25_000,
    blank_stddev_threshold: float = 12.0,
    burst_window_seconds: int = 10,
    near_dup_hamming: int = 6,
    sidebar_diff_hamming: int = 10,
) -> List[ScreenshotRecord]:
    """Scan top-level desktop screenshots and annotate heuristic signals."""
    if not desktop_dir.is_dir():
        raise FileNotFoundError(f"Desktop directory not found: {desktop_dir}")

    candidates: List[Tuple[datetime, Path]] = []
    for entry in desktop_dir.iterdir():
        if entry.is_file() and is_default_screenshot(entry.name):
            st = entry.stat()
            candidates.append((parse_capture_time(entry.name, st.st_mtime), entry))

    candidates.sort(key=lambda item: (item[0], item[1].name))

    records: List[ScreenshotRecord] = []
    seen_sha: Dict[str, str] = {}

    for cap_dt, path in candidates:
        st = path.stat()
        sha = compute_sha256(path)
        w, h, stddev, full_h, main_h, side_h = inspect_image(path)

        rec = ScreenshotRecord(
            filename=path.name,
            path=str(path),
            size_bytes=st.st_size,
            mtime_iso=datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            captured_at=cap_dt.isoformat(timespec="seconds"),
            sha256=sha,
            width=w,
            height=h,
            stddev_luma=stddev,
            full_dhash=full_h,
            main_dhash=main_h,
            sidebar_dhash=side_h,
        )

        # 1. Exact duplicate check
        if sha in seen_sha:
            rec.flags.append("exact_duplicate")
            rec.recommendation = "auto_trash_candidate"
            rec.related_to = seen_sha[sha]
            rec.reason = f"Exact byte-for-byte duplicate of {seen_sha[sha]}"
        else:
            seen_sha[sha] = path.name

        # 2. Micro / blank accidental screenshot check
        is_tiny_area = (w is not None and h is not None and (w * h) < 120_000)
        is_micro_file = st.st_size < micro_bytes_threshold
        is_low_info = (stddev is not None and stddev < blank_stddev_threshold)

        if is_micro_file and (is_low_info or is_tiny_area):
            rec.flags.append("micro_blank_accidental")
            rec.recommendation = "auto_trash_candidate"
            rec.reason = f"Tiny low-information capture ({st.st_size} B, stddev={stddev})"
        elif is_low_info:
            rec.flags.append("low_variance_blank")
            if rec.recommendation == "ai_review":
                rec.reason = f"Very low visual variance (stddev={stddev}); likely blank/empty screen"

        records.append(rec)

    # 3. Pairwise burst & split-region similarity analysis
    for idx, curr in enumerate(records):
        if "exact_duplicate" in curr.flags:
            continue
        curr_dt = datetime.fromisoformat(curr.captured_at) if curr.captured_at else None

        for prev in records[:idx]:
            # Burst capture detection (e.g., <= 10s apart; often captures macOS floating thumbnail)
            if curr_dt and prev.captured_at:
                prev_dt = datetime.fromisoformat(prev.captured_at)
                delta_sec = abs((curr_dt - prev_dt).total_seconds())
                if 0 < delta_sec <= burst_window_seconds and "burst_capture" not in curr.flags:
                    curr.flags.append("burst_capture")
                    if not curr.related_to:
                        curr.related_to = prev.filename

            # Split-region dHash comparison
            full_dist = hamming_distance(curr.full_dhash, prev.full_dhash)
            main_dist = hamming_distance(curr.main_dhash, prev.main_dhash)
            side_dist = hamming_distance(curr.sidebar_dhash, prev.sidebar_dhash)

            # Calibrated similarity check:
            # - full_d <= 10 catches real Retina near-duplicates (e.g., full_d=7..9)
            # - Never auto-trash on perceptual hash alone because text-heavy sidebars
            #   can differ completely while keeping full_d <= 10; route to Stage 2 review.
            if full_dist is not None and full_dist <= max(near_dup_hamming, 10):
                if "similar_pair_review" not in curr.flags:
                    curr.flags.append("similar_pair_review")
                    curr.related_to = prev.filename
                if side_dist is not None and side_dist >= sidebar_diff_hamming:
                    if "sidebar_diff_protected" not in curr.flags:
                        curr.flags.append("sidebar_diff_protected")
                    if curr.recommendation == "ai_review":
                        curr.recommendation = "protect_sidebar_diff"
                        curr.reason = (
                            f"Similar to {prev.filename} (full_d={full_dist}, sidebar_d={side_dist}) — "
                            f"sidebar differs significantly; inspect text before trashing"
                        )
                elif curr.recommendation == "ai_review":
                    curr.recommendation = "similar_pair_review"
                    curr.reason = (
                        f"Visually similar to {prev.filename} (full_d={full_dist}, sidebar_d={side_dist}) — "
                        f"compare text/sidebar content and check for burst thumbnail artifacts in Stage 2"
                    )
            elif main_dist is not None and side_dist is not None and main_dist <= near_dup_hamming and side_dist >= sidebar_diff_hamming:
                if "sidebar_diff_protected" not in curr.flags:
                    curr.flags.append("sidebar_diff_protected")
                    curr.related_to = prev.filename
                if curr.recommendation == "ai_review":
                    curr.recommendation = "protect_sidebar_diff"
                    curr.reason = (
                        f"Main region matches {prev.filename} (main_d={main_dist}), "
                        f"but right sidebar differs (sidebar_d={side_dist}) — inspect sidebar notes before trashing"
                    )

    return records
