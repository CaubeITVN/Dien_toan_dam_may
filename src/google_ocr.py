"""OCR bằng Google Cloud Vision API (`DOCUMENT_TEXT_DETECTION`) kèm dự phòng tự động sang Tesseract.

Ưu điểm:
  - Chạy qua HTTP REST thuần (không cài thêm thư viện nặng, an toàn cho Render 512 MB RAM).
  - Trả tọa độ pixel `bbox` từng từ/dòng giống `TesseractEngine`, giữ nguyên tính năng tô vàng trên PDF.
  - Đọc tốt cả ảnh scan màu có chữ viết tay mực xanh và chữ dưới con dấu đỏ.
"""
from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import cv2
import numpy as np

from src.llm import _clean_env_val, _load_dotenv, _mask_key, _persist_env
from src.ocr import GAP_FACTOR, OcrLine, _merge_words, find_tesseract_cmd, find_tessdata_dir, order_lines
from src.pdf_io import RENDER_DPI

GOOGLE_VISION_ENDPOINT = "https://vision.googleapis.com/v1/images:annotate"
GOOGLE_VISION_KEY_ENV = "GOOGLE_VISION_API_KEY"
OCR_ENGINE_ENV = "OCR_ENGINE"
SUPPORTED_OCR_ENGINES = ("auto", "google_vision", "tesseract")


def configured_ocr_engine() -> str:
    _load_dotenv()
    raw = (os.environ.get(OCR_ENGINE_ENV, "auto") or "auto").strip().lower()
    return raw if raw in SUPPORTED_OCR_ENGINES else "auto"


def google_vision_api_key() -> str:
    _load_dotenv()
    return (os.environ.get(GOOGLE_VISION_KEY_ENV, "") or "").strip()


def _vertices_to_box(vertices: list[dict[str, Any]]) -> tuple[int, int, int, int]:
    xs = [int(v.get("x", 0) or 0) for v in (vertices or [])]
    ys = [int(v.get("y", 0) or 0) for v in (vertices or [])]
    if not xs or not ys:
        return (0, 0, 0, 0)
    return (max(0, min(xs)), max(0, min(ys)), max(xs), max(ys))


def _break_type(word: dict[str, Any]) -> str:
    syms = word.get("symbols") or []
    if not syms:
        return ""
    last = syms[-1]
    br = (last.get("property") or {}).get("detectedBreak") or {}
    return str(br.get("type") or "")


def parse_vision_response(resp_json: dict[str, Any], page_width: int) -> list[OcrLine]:
    """Chuyển kết quả `fullTextAnnotation` từ Google Vision thành danh sách `OcrLine` chuẩn 2 cột."""
    responses = resp_json.get("responses") or []
    if not responses:
        return []
    first_resp = responses[0] or {}
    if isinstance(first_resp.get("error"), dict):
        msg = first_resp["error"].get("message") or "Google Vision API trả lỗi"
        raise RuntimeError(msg)

    full = first_resp.get("fullTextAnnotation") or {}
    pages = full.get("pages") or []
    raw_lines: list[OcrLine] = []

    def flush_row(row_words: list[tuple[int, int, int, int, str, float]]) -> None:
        if not row_words:
            return
        row_words.sort(key=lambda w: w[0])
        heights = [max(1, w[3] - w[1]) for w in row_words]
        med_h = float(np.median(heights)) if heights else 12.0
        seg = [row_words[0]]
        for prev, cur in zip(row_words, row_words[1:]):
            if cur[0] - prev[2] > GAP_FACTOR * med_h:
                raw_lines.append(_merge_words(seg))
                seg = []
            seg.append(cur)
        raw_lines.append(_merge_words(seg))

    for page in pages:
        for block in page.get("blocks") or []:
            for para in block.get("paragraphs") or []:
                cur_row: list[tuple[int, int, int, int, str, float]] = []
                prev_word: tuple[int, int, int, int] | None = None
                for word in para.get("words") or []:
                    chars = "".join(str(s.get("text") or "") for s in (word.get("symbols") or [])).strip()
                    if not chars:
                        continue
                    x0, y0, x1, y1 = _vertices_to_box((word.get("boundingBox") or {}).get("vertices") or [])
                    conf_raw = word.get("confidence")
                    conf_pct = (float(conf_raw) * 100.0) if conf_raw is not None else 95.0

                    # Nếu y lệch mạnh hoặc thụt hẳn sang dòng mới dù thiếu detectedBreak thì tách dòng
                    if prev_word is not None:
                        py0, py1 = prev_word[1], prev_word[3]
                        cy = (y0 + y1) / 2.0
                        pcy = (py0 + py1) / 2.0
                        mh = max(8.0, float(min(y1 - y0, py1 - py0)))
                        if abs(cy - pcy) > 0.75 * mh or x0 + 0.5 * mh < prev_word[0]:
                            flush_row(cur_row)
                            cur_row = []

                    cur_row.append((x0, y0, x1, y1, chars, conf_pct))
                    prev_word = (x0, y0, x1, y1)

                    if _break_type(word) in ("EOL_SURE_SPACE", "LINE_BREAK", "HYPHEN"):
                        flush_row(cur_row)
                        cur_row = []
                        prev_word = None

                flush_row(cur_row)

    return order_lines(raw_lines, page_width)


def _encode_color_jpeg(image: np.ndarray, quality: int = 90) -> bytes:
    arr = image
    if arr.ndim == 2:
        bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    else:
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("Không mã hóa được ảnh JPEG gửi Google Vision API")
    return buf.tobytes()


class GoogleVisionEngine:
    """Engine OCR dùng Google Cloud Vision `DOCUMENT_TEXT_DETECTION` qua REST."""

    name = "google_vision"
    version = "v1|DOCUMENT_TEXT_DETECTION|vie"

    def __init__(self, api_key: str | None = None, timeout: float = 30.0, requester=None):
        self._explicit_key = api_key
        self.timeout = float(timeout)
        self._requester = requester

    def _request(self, payload: dict[str, Any], key: str) -> dict[str, Any]:
        if self._requester is not None:
            return self._requester(payload, key)
        url = f"{GOOGLE_VISION_ENDPOINT}?key={urllib.parse.quote(key)}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def __call__(self, image: np.ndarray) -> list[OcrLine]:
        key = (self._explicit_key if self._explicit_key is not None else google_vision_api_key()).strip()
        if not key:
            raise RuntimeError("Chưa cấu hình GOOGLE_VISION_API_KEY.")
        jpeg_bytes = _encode_color_jpeg(image)
        payload = {
            "requests": [{
                "image": {"content": base64.b64encode(jpeg_bytes).decode("ascii")},
                "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
                "imageContext": {"languageHints": ["vi", "en"]},
            }]
        }
        try:
            resp_json = self._request(payload, key)
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8", errors="replace"))
                detail = str((body.get("error") or {}).get("message") or "")
            except Exception:
                pass
            raise RuntimeError(f"Google Vision API lỗi HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Không kết nối được Google Vision API: {exc}") from exc

        return parse_vision_response(resp_json, int(image.shape[1]))


class FallbackOcrEngine:
    """Chạy engine chính (Google Vision) và tự lùi về Tesseract nếu API lỗi hoặc hết hạn mức."""

    def __init__(self, primary: Any, fallback_factory: Callable[[], Any]):
        self.primary = primary
        self._fallback_factory = fallback_factory
        self._fallback: Any | None = None
        self.name = getattr(primary, "name", "google_vision")
        self.version = getattr(primary, "version", "v1")

    def _get_fallback(self):
        if self._fallback is None:
            self._fallback = self._fallback_factory()
        return self._fallback

    def __call__(self, image: np.ndarray) -> list[OcrLine]:
        try:
            return self.primary(image)
        except Exception as exc:
            print(f"[OCR] {self.name} lỗi ({exc}); tự động chuyển sang Tesseract dự phòng.")
            return self._get_fallback()(image)


def ocr_engine_status() -> dict[str, Any]:
    cfg = configured_ocr_engine()
    key = google_vision_api_key()
    has_key = bool(key)
    if cfg == "tesseract":
        active = "tesseract"
    elif cfg == "google_vision":
        active = "google_vision" if has_key else "google_vision (thiếu API key)"
    else:
        active = "google_vision" if has_key else "tesseract"

    tess_ok = bool(find_tesseract_cmd())
    return {
        "configured_engine": cfg,
        "active_engine": active,
        "google_vision_configured": has_key,
        "google_vision_key_masked": _mask_key(key) if has_key else "",
        "tesseract_available": tess_ok,
        "tessdata_best": find_tessdata_dir() is not None,
        "render_dpi": RENDER_DPI,
    }


def configure_ocr_engine(
    engine: str | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    _load_dotenv()
    updates: dict[str, str] = {}
    if engine is not None:
        eng = engine.strip().lower()
        if eng not in SUPPORTED_OCR_ENGINES:
            raise ValueError(f"Engine OCR không hợp lệ: {engine!r}. Hỗ trợ: {', '.join(SUPPORTED_OCR_ENGINES)}")
        os.environ[OCR_ENGINE_ENV] = eng
        updates[OCR_ENGINE_ENV] = eng

    if clear_api_key:
        os.environ[GOOGLE_VISION_KEY_ENV] = ""
        updates[GOOGLE_VISION_KEY_ENV] = ""
    elif api_key is not None:
        cleaned = _clean_env_val(api_key)
        os.environ[GOOGLE_VISION_KEY_ENV] = cleaned
        updates[GOOGLE_VISION_KEY_ENV] = cleaned

    if updates:
        _persist_env(updates)
    return ocr_engine_status()
