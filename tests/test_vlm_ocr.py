"""Kiểm thử nâng cấp OCR lai (regex số ký hiệu, tiền xử lý deskew, Vision-OCR metadata và tiêu đề dự phòng)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pymupdf

from src import vlm_ocr
from src.extract_rules import extract_card, find_doc_number, number_is_certain
from src.preprocess import MIN_APPLY_SKEW_DEG, preprocess
from src.qa import Assistant


def _lines(text: str):
    out, pos = [], 0
    for line in text.split("\n"):
        out.append((line, pos))
        pos += len(line) + 1
    return out


def test_find_doc_number_normalizes_hyphen_and_rejects_truncated():
    lines = _lines("UBND TỈNH THÁI NGUYÊN\nSỞ GIÁO DỤC - ĐÀO TẠO\nSỐ: 4 /BC- SGD&ĐT\nBÁO CÁO")
    fv = find_doc_number(lines, 1)
    assert fv is not None
    assert fv.value == "4/BC-SGD&ĐT"
    assert number_is_certain("4/BC-") is False
    assert number_is_certain("21/BC-SGD&ĐT") is True
    assert number_is_certain("385/2026/NĐ-CP") is True


def test_fill_from_vlm_metadata_fixes_scan_number_and_preserves_text():
    raw_text = (
        "UBND TỈNH THÁI NGUYÊN\n"
        "SỞ GIÁO DỤC - ĐÀO TẠO\n"
        "SỐ: 4 /BC- SGD&ĐT\n"
        "Thái Nguyên, ngày “hàng 01 năm 2010\n"
        "BÁO CÁO\n"
        "Tình hình thực hiện mục tiêu phổ cập giáo dục năm 2009\n"
    )
    pages = [{
        "doc_id": "TTTN_demo",
        "page_no": 1,
        "source": "tesseract",
        "text": raw_text,
        "vlm_header_meta": {
            "doc_type": "Báo cáo",
            "doc_number": "21 /BC- SGD&ĐT",
            "issue_date": "07/01/2010",
            "issuer": "Sở Giáo dục và Đào tạo Tỉnh Thái Nguyên",
            "subject": "Tiêu đề giả nếu đã có trích yếu in rõ",
        },
        "vlm_sign_meta": None,
    }]
    card = extract_card("TTTN_demo", pages, vocab=None, registry=None)
    assert card.value("doc_number") == "21/BC-SGD&ĐT"
    assert card.value("issue_date") == "07/01/2010"
    # Giữ nguyên trích yếu sạch đã trích từ bản in, không bị VLM ghi đè
    assert "phổ cập giáo dục năm 2009" in (card.value("subject") or "")
    assert "doc_number_from_vlm" in card.flags
    assert "issue_date_from_vlm" in card.flags
    # Nội dung văn bản gốc trên trang tuyệt đối không bị thay đổi
    assert pages[0]["text"] == raw_text

    a = Assistant(pages)
    assert a.doc_label("TTTN_demo") == "Báo cáo 21/BC-SGD&ĐT"


def test_fill_from_vlm_metadata_rejects_invalid_date_and_bad_number():
    pages = [{
        "doc_id": "bad_vlm",
        "page_no": 1,
        "source": "tesseract",
        "text": "BÁO CÁO\nNội dung kiểm tra",
        "vlm_header_meta": {
            "doc_number": "4/BC-",
            "issue_date": "32/13/2099",
            "issuer": "X",
        },
        "vlm_sign_meta": {
            "signer": "Không đọc được 123",
            "signer_title": "KT. GIÁM ĐỐC",
        },
    }]
    card = extract_card("bad_vlm", pages, max_year=2026, vocab=None, registry=None)
    assert card.value("doc_number") is None
    assert card.value("issue_date") is None
    assert card.value("issuer") is None
    assert card.value("signer") is None


def test_fallback_document_title_for_academic_pdf():
    pages = [{
        "doc_id": "up_12345678_Bai_tap",
        "page_no": 1,
        "source": "digital",
        "text": "TRƯỜNG ĐẠI HỌC CÔNG NGHỆ THÔNG TIN\nBáo cáo Thực tập Chuyên đề Điện toán Đám mây\nSinh viên thực hiện: Nguyễn Văn A",
        "title_hint": "",
    }]
    card = extract_card("up_12345678_Bai_tap", pages, vocab=None, registry=None)
    assert card.value("doc_type") is None
    assert card.value("subject") is None
    assert card.value("title") == "Báo cáo Thực tập Chuyên đề Điện toán Đám mây"
    a = Assistant(pages)
    assert a.doc_label("up_12345678_Bai_tap") == "Báo cáo Thực tập Chuyên đề Điện toán Đám mây"


def test_vlm_ocr_header_caches_and_handles_failures(tmp_path, monkeypatch):
    pdf_path = tmp_path / "sample.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((50, 60), "Bao cao mau", fontsize=11)
    doc.save(pdf_path)
    doc.close()

    monkeypatch.setenv("VLM_OCR_ENABLED", "1")
    calls = {"n": 0}

    def fake_caller(jpeg_bytes: bytes, prompt: str):
        calls["n"] += 1
        assert len(jpeg_bytes) > 100
        return "mock/vl", {
            "doc_type": "Báo cáo",
            "doc_number": "21/BC-SGD&ĐT",
            "issue_date": "07/01/2010",
            "issuer": "Sở GD&ĐT",
            "subject": None,
        }

    res1 = vlm_ocr.vlm_ocr_header(pdf_path, "up_demo01", cache_dir=tmp_path / "ocr", caller=fake_caller)
    res2 = vlm_ocr.vlm_ocr_header(pdf_path, "up_demo01", cache_dir=tmp_path / "ocr", caller=fake_caller)
    assert calls["n"] == 1, "Lần 2 phải đọc từ cache p001_vlm_header.json"
    assert res1 == res2
    assert res1["doc_number"] == "21/BC-SGD&ĐT"

    # Thiếu API key hoặc tắt VLM -> trả None êm, không làm hỏng luồng OCR/upload
    monkeypatch.setenv("VLM_OCR_ENABLED", "0")
    assert vlm_ocr.vlm_ocr_header(pdf_path, "up_demo02", cache_dir=tmp_path / "ocr", caller=fake_caller) is None


def test_preprocess_deskew_threshold():
    # Ảnh trắng toàn bộ -> góc lệch 0 < MIN_APPLY_SKEW_DEG -> vẫn hoàn tất deskew không lỗi
    img = np.full((120, 120, 3), 255, dtype=np.uint8)
    res = preprocess(img, steps=("gray", "deskew", "binarize"))
    assert "deskew" in res.steps
    assert MIN_APPLY_SKEW_DEG == 0.5
    assert res.image.shape == (120, 120)
