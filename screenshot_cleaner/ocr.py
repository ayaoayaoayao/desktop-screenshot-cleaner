"""Optional local macOS Apple Vision OCR pre-screening (v0.4.0).

Uses PyObjC's `Vision.VNRecognizeTextRequest` when installed (zero network,
runs locally on Apple Silicon Neural Engine). Gracefully degrades to a no-op
when PyObjC is not installed or outside macOS so Stage 1 scanning never blocks
or fails inside sandboxed environments.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

try:
    import Quartz  # type: ignore
    import Vision  # type: ignore
    from Foundation import NSURL  # type: ignore

    HAS_VISION = True
except ImportError:
    HAS_VISION = False

TRANSIENT_OCR_KEYWORDS = (
    "正在处理中",
    "正在等待输入",
    "加载中",
    "loading...",
    "please wait",
    "captcha",
    "verify you are human",
    "人机验证",
    "验证码错误",
    "payment failed",
    "支付失败",
)


def extract_ocr_text(path: Path, max_chars: int = 240) -> Optional[str]:
    """Extract compact OCR text via macOS Vision when PyObjC is available."""
    if not HAS_VISION or not path.exists():
        return None
    try:
        img_url = NSURL.fileURLWithPath_(str(path))
        img_source = Quartz.CGImageSourceCreateWithURL(img_url, None)
        if img_source is None:
            return None
        cg_image = Quartz.CGImageSourceCreateImageAtIndex(img_source, 0, None)
        if cg_image is None:
            return None

        request = Vision.VNRecognizeTextRequest.alloc().init()
        request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelFast)
        request.setUsesLanguageCorrection_(False)
        request.setRecognitionLanguages_(["zh-Hans", "en-US"])

        handler = Vision.VNImageRequestHandler.alloc().initWithCGImage_options_(cg_image, None)
        ok, _err = handler.performRequests_error_([request], None)
        if not ok:
            return None

        lines: List[str] = []
        for obs in request.results() or []:
            cands = obs.topCandidates_(1)
            if cands:
                text = str(cands[0].string()).strip()
                if text:
                    lines.append(text)
        joined = " | ".join(lines)
        return joined[:max_chars] if joined else ""
    except Exception:
        return None


def detect_ocr_hints(ocr_text: Optional[str]) -> Tuple[List[str], Optional[str]]:
    """Return heuristic flags and hint text if OCR detects transient UI keywords."""
    if not ocr_text:
        return [], None
    lowered = ocr_text.lower()
    matched = [kw for kw in TRANSIENT_OCR_KEYWORDS if kw.lower() in lowered]
    if not matched:
        return [], None
    return ["ocr_transient_hint"], f"Local OCR matched transient keywords: {', '.join(matched[:3])}"
