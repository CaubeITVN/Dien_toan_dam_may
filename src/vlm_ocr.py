"""Vision-OCR đọc trực tiếp ảnh cắt vùng đầu trang 1 và khối chữ ký qua OpenRouter.

Chỉ bổ sung/chuẩn hóa siêu dữ liệu (số ký hiệu, ngày ban hành viết tay, người ký...) khi ảnh scan
làm Tesseract đọc thiếu hoặc sai dấu; tuyệt đối KHÔNG sửa lại toàn văn nội dung trang trong pages.jsonl.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pymupdf

from src.config import MANIFEST_PATH, OCR_DIR, RAW_DIR
from src.llm import _load_dotenv
from src.ocr import HEADER_FRACTION, cache_path
from src.text import normalize_text

DEFAULT_VISION_MODEL = "nvidia/nemotron-3.5-super-vl:free"
FALLBACK_VISION_MODELS = (
    "nvidia/nemotron-3.5-super-vl:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
)
VLM_CACHE_FORMAT = 1
VLM_DPI = 200

_HEADER_PROMPT = (
    "Đọc trực tiếp phần đầu văn bản hành chính Việt Nam trong ảnh này (kể cả số ký hiệu và ngày viết tay mực xanh).\n"
    "Trả về DUY NHẤT một JSON object hợp lệ (không thêm giải thích hay markdown) với đúng các khóa:\n"
    '{"doc_type": string|null, "doc_number": string|null, "issue_date": "dd/mm/yyyy"|null, '
    '"issuer": string|null, "subject": string|null}\n'
    "Quy tắc bắt buộc:\n"
    "- Chỉ chép đúng chữ và số nhìn thấy trong ảnh, tuyệt đối không tự bịa hoặc suy đoán.\n"
    "- Nếu số, ngày hoặc trích yếu bị mờ, gạch xóa hay không chắc chắn, trả null cho trường đó."
)

_SIGN_PROMPT = (
    "Đọc trực tiếp phần khối chữ ký trong ảnh văn bản hành chính Việt Nam này.\n"
    "Trả về DUY NHẤT một JSON object hợp lệ (không thêm giải thích hay markdown) với đúng các khóa:\n"
    '{"signer": string|null, "signer_title": string|null}\n'
    "Quy tắc bắt buộc:\n"
    "- `signer` là họ tên đầy đủ bằng chữ in của người ký bên dưới chữ ký (chỉ ghi nếu đọc rõ từng chữ và dấu).\n"
    "- `signer_title` là dòng chức vụ in hoa phía trên chữ ký (ví dụ: KT. GIÁM ĐỐC PHÓ GIÁM ĐỐC).\n"
    "- Nếu bị con dấu đỏ hoặc chữ ký tay che khuất/mờ không đọc chắc, trả null."
)


def is_vlm_ocr_enabled() -> bool:
    _load_dotenv()
    raw = os.environ.get("VLM_OCR_ENABLED", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _api_key() -> str:
    _load_dotenv()
    return os.environ.get("OPENROUTER_API_KEY", "").strip()


def _base_url() -> str:
    _load_dotenv()
    return os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1/chat/completions").strip()


def _model_candidates() -> list[str]:
    _load_dotenv()
    primary = os.environ.get("OPENROUTER_VISION_MODEL", DEFAULT_VISION_MODEL).strip() or DEFAULT_VISION_MODEL
    out = [primary]
    for m in FALLBACK_VISION_MODELS:
        if m not in out:
            out.append(m)
    return out


def vlm_cache_path(doc_id: str, page_no: int, cache_dir: Path = OCR_DIR, part: str = "vlm_header") -> Path:
    return cache_path(doc_id, page_no, cache_dir, part=part)


def load_vlm_cached(
    doc_id: str,
    page_no: int,
    cache_dir: Path = OCR_DIR,
    part: str = "vlm_header",
    key: str | None = None,
) -> dict[str, Any] | None:
    path = vlm_cache_path(doc_id, page_no, cache_dir, part=part)
    if not path.is_file():
        return None
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(rec, dict) or rec.get("format") != VLM_CACHE_FORMAT:
        return None
    if key is not None and rec.get("image_key") != key:
        return None
    fields = rec.get("fields")
    return fields if isinstance(fields, dict) else None


def _save_vlm_cache(
    doc_id: str,
    page_no: int,
    cache_dir: Path,
    part: str,
    image_key: str,
    model: str,
    fields: dict[str, Any],
) -> None:
    path = vlm_cache_path(doc_id, page_no, cache_dir, part=part)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "format": VLM_CACHE_FORMAT,
        "doc_id": doc_id,
        "page_no": page_no,
        "part": part,
        "image_key": image_key,
        "model": model,
        "fields": fields,
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _extract_json_object(raw_text: str) -> dict[str, Any] | None:
    txt = (raw_text or "").strip()
    if not txt:
        return None
    txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt, flags=re.IGNORECASE | re.DOTALL).strip()
    try:
        parsed = json.loads(txt)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        pass
    m = re.search(r"\{.*\}", txt, re.DOTALL)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def _clean_fields(raw: dict[str, Any], allowed_keys: tuple[str, ...]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for k in allowed_keys:
        val = raw.get(k)
        if isinstance(val, str):
            s = normalize_text(val).strip()
            out[k] = None if (not s or s.lower() in ("null", "none", "n/a", "khong ro", "không rõ")) else s
        else:
            out[k] = None
    return out


def _call_openrouter_vision(jpeg_bytes: bytes, prompt: str, timeout: float = 60.0) -> tuple[str, dict[str, Any]] | None:
    key = _api_key()
    if not key or not is_vlm_ocr_enabled():
        return None
    b64 = base64.b64encode(jpeg_bytes).decode("ascii")
    url = _base_url()
    for model in _model_candidates():
        payload = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 4096,
            "reasoning": {"effort": "low"},
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            }],
        }
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError):
            continue
        choices = data.get("choices") or []
        if not choices:
            continue
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        parsed = _extract_json_object(content)
        if parsed is not None:
            return str(data.get("model") or model), parsed
    return None


def _render_header_jpeg(pdf_path: Path, page_no: int = 1, fraction: float = HEADER_FRACTION, dpi: int = VLM_DPI) -> bytes:
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_no - 1]
        clip = pymupdf.Rect(0, 0, page.rect.width, page.rect.height * fraction)
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        return pix.tobytes("jpeg", jpg_quality=88)


def _render_box_jpeg(pdf_path: Path, page_no: int, box_px: tuple[int, int, int, int], shape_hw: tuple[int, int],
                     dpi: int = VLM_DPI) -> bytes:
    h_img, w_img = shape_hw
    x0, y0, x1, y1 = box_px
    with pymupdf.open(pdf_path) as doc:
        page = doc[page_no - 1]
        pw, ph = page.rect.width, page.rect.height
        clip = pymupdf.Rect(
            pw * (x0 / max(w_img, 1)),
            ph * (y0 / max(h_img, 1)),
            pw * (x1 / max(w_img, 1)),
            ph * (y1 / max(h_img, 1)),
        )
        pix = page.get_pixmap(dpi=dpi, clip=clip)
        return pix.tobytes("jpeg", jpg_quality=88)


def vlm_ocr_header(
    pdf_path: Path,
    doc_id: str,
    cache_dir: Path = OCR_DIR,
    caller=None,
) -> dict[str, str | None] | None:
    """Đọc siêu dữ liệu phần đầu trang 1 từ ảnh PDF gốc (ưu tiên cache)."""
    if not is_vlm_ocr_enabled():
        return None
    try:
        jpeg = _render_header_jpeg(pdf_path, page_no=1)
    except Exception:
        return None
    img_key = hashlib.sha1(jpeg).hexdigest()
    cached = load_vlm_cached(doc_id, 1, cache_dir, part="vlm_header", key=img_key)
    if cached is not None:
        return cached
    fn = caller if caller is not None else _call_openrouter_vision
    res = fn(jpeg, _HEADER_PROMPT)
    if not res:
        return None
    model_used, parsed = res
    cleaned = _clean_fields(parsed, ("doc_type", "doc_number", "issue_date", "issuer", "subject"))
    _save_vlm_cache(doc_id, 1, cache_dir, "vlm_header", img_key, model_used, cleaned)
    return cleaned


def vlm_ocr_signature(
    pdf_path: Path,
    doc_id: str,
    page_no: int,
    box_px: tuple[int, int, int, int],
    shape_hw: tuple[int, int],
    cache_dir: Path = OCR_DIR,
    caller=None,
) -> dict[str, str | None] | None:
    """Đọc họ tên & chức vụ người ký từ ảnh vùng chữ ký (ưu tiên cache)."""
    if not is_vlm_ocr_enabled():
        return None
    try:
        jpeg = _render_box_jpeg(pdf_path, page_no, box_px, shape_hw)
    except Exception:
        return None
    img_key = hashlib.sha1(jpeg).hexdigest()
    cached = load_vlm_cached(doc_id, page_no, cache_dir, part="vlm_sign", key=img_key)
    if cached is not None:
        return cached
    fn = caller if caller is not None else _call_openrouter_vision
    res = fn(jpeg, _SIGN_PROMPT)
    if not res:
        return None
    model_used, parsed = res
    cleaned = _clean_fields(parsed, ("signer", "signer_title"))
    _save_vlm_cache(doc_id, page_no, cache_dir, "vlm_sign", img_key, model_used, cleaned)
    return cleaned


def _apply_to_pages_jsonl(doc_ids: set[str], ocr_dir: Path) -> int:
    from src.ingest import PAGES_PATH, read_jsonl, write_jsonl

    if not PAGES_PATH.is_file():
        return 0
    rows = read_jsonl(PAGES_PATH)
    updated = 0
    for row in rows:
        did = row.get("doc_id")
        if did not in doc_ids:
            continue
        pno = int(row.get("page_no") or 0)
        if pno == 1:
            hdr = load_vlm_cached(did, 1, ocr_dir, part="vlm_header")
            if hdr is not None:
                row["vlm_header_meta"] = hdr
                updated += 1
        sig = load_vlm_cached(did, pno, ocr_dir, part="vlm_sign")
        if sig is not None:
            row["vlm_sign_meta"] = sig
            updated += 1
    if updated:
        write_jsonl(rows, PAGES_PATH)
    return updated


def main() -> None:
    import csv
    from src.ocr import load_cached, signature_box, signature_page

    ap = argparse.ArgumentParser(description="Chạy Vision-OCR đọc siêu dữ liệu phần đầu trang 1 và khối chữ ký")
    ap.add_argument("--docs", help="Danh sách doc_id cách nhau bởi dấu phẩy")
    ap.add_argument("--pdf-dir", default=str(RAW_DIR), help="Thư mục chứa tệp <doc_id>.pdf")
    ap.add_argument("--apply-pages", action="store_true", help="Gắn vlm_*_meta vào data/processed/pages.jsonl (không đổi text)")
    args = ap.parse_args()

    pdf_dir = Path(args.pdf_dir)
    if args.docs:
        doc_ids = [d.strip() for d in args.docs.split(",") if d.strip()]
    else:
        with open(MANIFEST_PATH, encoding="utf-8", newline="") as f:
            doc_ids = [r["doc_id"] for r in csv.DictReader(f)]

    done: set[str] = set()
    for did in doc_ids:
        pdf_path = pdf_dir / f"{did}.pdf"
        if not pdf_path.is_file():
            print(f"[SKIP] Không thấy {pdf_path}")
            continue
        hdr = vlm_ocr_header(pdf_path, did, OCR_DIR)
        print(f"[HDR] {did} -> {hdr}")
        sp = signature_page(did, OCR_DIR)
        if sp is not None:
            rec = load_cached(did, sp, OCR_DIR)
            if rec:
                box = signature_box(rec)
                if box:
                    sig = vlm_ocr_signature(pdf_path, did, sp, box, tuple(rec["image_shape"]), OCR_DIR)
                    print(f"[SIG] {did} tr.{sp} -> {sig}")
        done.add(did)

    if args.apply_pages and done:
        n = _apply_to_pages_jsonl(done, OCR_DIR)
        print(f"Đã cập nhật {n} mục metadata VLM trong pages.jsonl (giữ nguyên toàn văn text).")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
