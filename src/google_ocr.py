"""OCR bằng Google API (Google AI Studio / Gemini Vision & Google Cloud Vision) kèm dự phòng Tesseract.

Ưu điểm:
  - Chạy qua HTTP REST thuần (không cài thêm thư viện nặng, an toàn cho Render 512 MB RAM).
  - Hỗ trợ cả khóa Google AI Studio / Gemini API miễn phí (`AQ...` / `AIza...`) lẫn Google Cloud Vision.
  - Trả tọa độ pixel `bbox` từng dòng để giữ nguyên tính năng tô vàng đoạn trích trên ảnh PDF gốc.
  - Đọc tốt cả ảnh scan màu có chữ viết tay mực xanh và chữ dưới con dấu đỏ.
"""
from __future__ import annotations

import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable

import cv2
import numpy as np

from src.llm import _clean_env_val, _load_dotenv, _mask_key, _persist_env
from src.ocr import GAP_FACTOR, OcrLine, _merge_words, find_tesseract_cmd, find_tessdata_dir, order_lines
from src.pdf_io import RENDER_DPI
from src.text import normalize_text

GOOGLE_VISION_ENDPOINT = "https://vision.googleapis.com/v1/images:annotate"
GOOGLE_GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_OCR_MODELS = (
    "gemini-3.1-flash-lite-preview",
    "gemini-3.1-flash-lite",
    "gemini-flash-lite-latest",
    "gemini-3-flash-preview",
)
GOOGLE_GEMINI_MODEL_ENV = "GOOGLE_GEMINI_OCR_MODEL"
GOOGLE_VISION_KEY_ENV = "GOOGLE_VISION_API_KEY"
OCR_ENGINE_ENV = "OCR_ENGINE"
SUPPORTED_OCR_ENGINES = ("auto", "google_vision", "tesseract")

_GEMINI_OCR_PROMPT = (
    "Đọc NGUYÊN VĂN toàn bộ chữ tiếng Việt và con số xuất hiện trong ảnh tài liệu hành chính này "
    "(bao gồm cả số ký hiệu và ngày viết tay mực xanh nếu nhìn thấy rõ).\n"
    "Trả về DUY NHẤT một mảng JSON các dòng theo đúng thứ tự đọc từ trên xuống dưới, mỗi phần tử có dạng:\n"
    '[{"text": "<nguyên văn dòng chữ>", "box_2d": [ymin, xmin, ymax, xmax]}]\n'
    "Quy tắc bắt buộc:\n"
    "- `box_2d` là tọa độ chuẩn hóa trong khoảng 0..1000 theo [ymin, xmin, ymax, xmax] của dòng đó trong ảnh.\n"
    "- Chỉ chép nguyên văn từng dòng nhìn thấy; tuyệt đối không tóm tắt, không sửa ngữ pháp, không tự bịa chữ."
)


def configured_ocr_engine() -> str:
    _load_dotenv()
    raw = (os.environ.get(OCR_ENGINE_ENV, "auto") or "auto").strip().lower()
    return raw if raw in SUPPORTED_OCR_ENGINES else "auto"


def google_vision_api_key() -> str:
    _load_dotenv()
    return (os.environ.get(GOOGLE_VISION_KEY_ENV, "") or "").strip()


def _gemini_model_candidates() -> list[str]:
    _load_dotenv()
    primary = (os.environ.get(GOOGLE_GEMINI_MODEL_ENV, "") or "").strip()
    out = [primary] if primary else []
    for m in GEMINI_OCR_MODELS:
        if m not in out:
            out.append(m)
    return out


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
    """Chuyển kết quả `fullTextAnnotation` từ Google Cloud Vision thành danh sách `OcrLine` chuẩn 2 cột."""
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


def _scale_box_2d(box_2d: Any, page_width: int, page_height: int) -> tuple[int, int, int, int]:
    if not isinstance(box_2d, (list, tuple)) or len(box_2d) != 4:
        return (0, 0, max(1, page_width), max(1, page_height))
    try:
        ymin, xmin, ymax, xmax = (float(v) for v in box_2d)
    except (TypeError, ValueError):
        return (0, 0, max(1, page_width), max(1, page_height))
    y0 = max(0, min(page_height, int(round(ymin * page_height / 1000.0))))
    x0 = max(0, min(page_width, int(round(xmin * page_width / 1000.0))))
    y1 = max(y0 + 1, min(page_height, int(round(ymax * page_height / 1000.0))))
    x1 = max(x0 + 1, min(page_width, int(round(xmax * page_width / 1000.0))))
    return (x0, y0, x1, y1)


def parse_gemini_ocr_response(resp_json: dict[str, Any], page_width: int, page_height: int) -> list[OcrLine]:
    """Chuyển phản hồi `generateContent` của Google Gemini Vision thành `OcrLine` kèm tọa độ pixel."""
    if isinstance(resp_json.get("error"), dict):
        raise RuntimeError(str(resp_json["error"].get("message") or "Google Gemini API trả lỗi"))
    candidates = resp_json.get("candidates") or []
    if not candidates:
        return []
    parts = ((candidates[0] or {}).get("content") or {}).get("parts") or []
    raw_text = "\n".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("text")).strip()
    if not raw_text:
        return []

    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.IGNORECASE | re.DOTALL).strip()
    parsed: Any = None
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        m = re.search(r"\[.*\]", cleaned, re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
            except json.JSONDecodeError:
                parsed = None

    if isinstance(parsed, dict) and isinstance(parsed.get("lines"), list):
        parsed = parsed["lines"]

    items: list[dict[str, Any]] = []
    if isinstance(parsed, list):
        items = [it for it in parsed if isinstance(it, dict)]
    else:
        # Khôi phục các phần tử JSON hoàn chỉnh nếu chuỗi trả về bị cắt ở cuối
        for m in re.finditer(r"\{[^{}]*\"text\"\s*:\s*\"(?:\\.|[^\"\\])*\"[^{}]*\}", cleaned):
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    items.append(obj)
            except json.JSONDecodeError:
                pass

    out: list[OcrLine] = []
    if items:
        for it in items:
            txt = normalize_text(str(it.get("text") or "")).strip()
            if not txt:
                continue
            bbox = _scale_box_2d(it.get("box_2d"), page_width, page_height)
            out.append(OcrLine(txt, bbox, 0.96))
        return order_lines(out, page_width)

    # Dự phòng cuối nếu mô hình trả về văn bản thuần từng dòng
    plain_lines = [normalize_text(l).strip() for l in cleaned.splitlines() if normalize_text(l).strip()]
    n = max(1, len(plain_lines))
    step = max(1, page_height // n)
    for i, txt in enumerate(plain_lines):
        y0 = i * step
        y1 = min(page_height, (i + 1) * step)
        out.append(OcrLine(txt, (0, y0, page_width, max(y0 + 1, y1)), 0.9))
    return out


def _encode_color_jpeg(image: np.ndarray, quality: int = 90) -> bytes:
    arr = image
    if arr.ndim == 2:
        bgr = cv2.cvtColor(arr, cv2.COLOR_GRAY2BGR)
    else:
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("Không mã hóa được ảnh JPEG gửi Google OCR API")
    return buf.tobytes()


class GoogleVisionEngine:
    """Engine OCR dùng Google API (Gemini Vision `generateContent` hoặc Cloud Vision `DOCUMENT_TEXT_DETECTION`)."""

    name = "google_vision"
    version = "v2|GOOGLE_OCR|vie"

    def __init__(self, api_key: str | None = None, timeout: float = 45.0, requester=None, gemini_requester=None):
        self._explicit_key = api_key
        self.timeout = float(timeout)
        self._requester = requester
        self._gemini_requester = gemini_requester

    def _post_json(self, url: str, payload: dict[str, Any], key: str, *, is_gemini: bool = False) -> dict[str, Any]:
        if is_gemini and self._gemini_requester is not None:
            return self._gemini_requester(url, payload, key)
        if not is_gemini and self._requester is not None:
            return self._requester(payload, key)
        if is_gemini and self._requester is not None:
            return self._requester(payload, key)
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                body = json.loads(exc.read().decode("utf-8", errors="replace"))
                detail = str((body.get("error") or {}).get("message") or "")
            except Exception:
                pass
            raise RuntimeError(f"Google API lỗi HTTP {exc.code}: {detail or exc.reason}") from exc
        except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Không kết nối được Google API: {exc}") from exc

    def _call_cloud_vision(self, jpeg_bytes: bytes, key: str, width: int) -> list[OcrLine]:
        url = f"{GOOGLE_VISION_ENDPOINT}?key={urllib.parse.quote(key)}"
        payload = {
            "requests": [{
                "image": {"content": base64.b64encode(jpeg_bytes).decode("ascii")},
                "features": [{"type": "DOCUMENT_TEXT_DETECTION"}],
                "imageContext": {"languageHints": ["vi", "en"]},
            }]
        }
        resp_json = self._post_json(url, payload, key, is_gemini=False)
        return parse_vision_response(resp_json, width)

    def _call_gemini_ocr(self, jpeg_bytes: bytes, key: str, width: int, height: int) -> list[OcrLine]:
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")
        last_err: Exception | None = None
        for model in _gemini_model_candidates():
            url = GOOGLE_GEMINI_ENDPOINT.format(model=urllib.parse.quote(model)) + f"?key={urllib.parse.quote(key)}"
            payload = {
                "contents": [{
                    "parts": [
                        {"text": _GEMINI_OCR_PROMPT},
                        {"inlineData": {"mimeType": "image/jpeg", "data": b64}},
                    ]
                }],
                "generationConfig": {
                    "temperature": 0.0,
                    "maxOutputTokens": 8192,
                    "responseMimeType": "application/json",
                },
            }
            try:
                resp_json = self._post_json(url, payload, key, is_gemini=True)
                lines = parse_gemini_ocr_response(resp_json, width, height)
                if lines:
                    return lines
            except Exception as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return []

    def __call__(self, image: np.ndarray) -> list[OcrLine]:
        key = (self._explicit_key if self._explicit_key is not None else google_vision_api_key()).strip()
        if not key:
            raise RuntimeError("Chưa cấu hình GOOGLE_VISION_API_KEY.")
        jpeg_bytes = _encode_color_jpeg(image)
        height, width = int(image.shape[0]), int(image.shape[1])

        # Khóa Google AI Studio dạng `AQ...` gọi thẳng Gemini Vision API (miễn phí, không cần OAuth Cloud Vision)
        if key.startswith("AQ."):
            return self._call_gemini_ocr(jpeg_bytes, key, width, height)

        try:
            return self._call_cloud_vision(jpeg_bytes, key, width)
        except RuntimeError as exc:
            msg = str(exc)
            if "HTTP 401" in msg or "HTTP 403" in msg:
                return self._call_gemini_ocr(jpeg_bytes, key, width, height)
            raise


class FallbackOcrEngine:
    """Chạy engine chính (Google Vision/Gemini) và tự lùi về Tesseract nếu API lỗi hoặc hết hạn mức."""

    def __init__(self, primary: Any, fallback_factory: Callable[[], Any]):
        self.primary = primary
        self._fallback_factory = fallback_factory
        self._fallback: Any | None = None
        self.name = getattr(primary, "name", "google_vision")
        self.version = getattr(primary, "version", "v2")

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
    api_mode = "gemini_api" if key.startswith("AQ.") else ("google_vision_or_gemini" if has_key else "")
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
        "google_api_mode": api_mode,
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
