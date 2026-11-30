"""Kiểm thử Google Cloud Vision OCR (`DOCUMENT_TEXT_DETECTION`), dự phòng Tesseract, tô vàng PDF và API cài đặt."""
from __future__ import annotations

import numpy as np
import pymupdf
from fastapi.testclient import TestClient

from src import google_ocr, ocr, uploads
from src.ocr import OcrLine
from tests.fixtures import sample_pages
from web import app as web_app


def _make_word(text: str, x0: int, y0: int, x1: int, y1: int, break_type: str = "SPACE", conf: float = 0.98) -> dict:
    syms = [{"text": ch} for ch in text[:-1]] + [{
        "text": text[-1],
        "property": {"detectedBreak": {"type": break_type}} if break_type else {},
    }]
    return {
        "boundingBox": {"vertices": [{"x": x0, "y": y0}, {"x": x1, "y": y0}, {"x": x1, "y": y1}, {"x": x0, "y": y1}]},
        "symbols": syms,
        "confidence": conf,
    }


def _sample_vision_payload() -> dict:
    # Trang rộng 1000 px: cột trái ("SỞ GIÁO DỤC" / "Số: 21/BC-SGDĐT") và cột phải ("CỘNG HÒA..." / "ngày 07/01/2010")
    words = [
        _make_word("SỞ", 60, 80, 100, 105, "SPACE"),
        _make_word("GIÁO", 110, 80, 175, 105, "SPACE"),
        _make_word("DỤC", 185, 80, 240, 105, "SPACE"),
        _make_word("CỘNG", 560, 80, 635, 105, "SPACE"),
        _make_word("HÒA", 645, 80, 710, 105, "EOL_SURE_SPACE"),
        _make_word("Số:", 60, 125, 100, 150, "SPACE"),
        _make_word("21/BC-SGDĐT", 110, 125, 290, 150, "EOL_SURE_SPACE"),
        _make_word("BÁO", 420, 190, 490, 220, "SPACE"),
        _make_word("CÁO", 500, 190, 570, 220, "LINE_BREAK"),
    ]
    return {
        "responses": [{
            "fullTextAnnotation": {
                "pages": [{
                    "blocks": [{
                        "paragraphs": [{"words": words}],
                    }]
                }]
            }
        }]
    }


def test_parse_vision_response_splits_columns_and_preserves_bbox():
    lines = google_ocr.parse_vision_response(_sample_vision_payload(), page_width=1000)
    texts = [l.text for l in lines]
    assert "SỞ GIÁO DỤC" in texts
    assert "CỘNG HÒA" in texts
    assert "Số: 21/BC-SGDĐT" in texts
    assert "BÁO CÁO" in texts
    # Đảm bảo cột trái đọc xong trước cột phải trong dải đầu trang, rồi mới xuống dòng căn giữa "BÁO CÁO"
    assert texts.index("Số: 21/BC-SGDĐT") < texts.index("CỘNG HÒA") < texts.index("BÁO CÁO")
    num_line = next(l for l in lines if "21/BC-SGDĐT" in l.text)
    assert num_line.bbox == (60, 125, 290, 150)


def test_google_vision_engine_payload_and_fallback():
    captured = {}

    def fake_requester(payload: dict, key: str) -> dict:
        captured["payload"] = payload
        captured["key"] = key
        return _sample_vision_payload()

    img = np.full((300, 1000, 3), 255, dtype=np.uint8)
    eng = google_ocr.GoogleVisionEngine(api_key="AIzaDummyKey", requester=fake_requester)
    lines = eng(img)
    assert captured["key"] == "AIzaDummyKey"
    req0 = captured["payload"]["requests"][0]
    assert req0["features"] == [{"type": "DOCUMENT_TEXT_DETECTION"}]
    assert req0["imageContext"]["languageHints"] == ["vi", "en"]
    assert any("21/BC-SGDĐT" in l.text for l in lines)

    # Khi Google Vision gặp lỗi quota/mạng -> FallbackOcrEngine tự chuyển sang Tesseract dự phòng
    def failing_primary(_img):
        raise RuntimeError("HTTP 429 quota exceeded")

    fb_calls = {"n": 0}

    def fb_factory():
        def _fb(_img):
            fb_calls["n"] += 1
            return [OcrLine("Văn bản dự phòng", (10, 10, 200, 35), 0.9)]
        return _fb

    hybrid = google_ocr.FallbackOcrEngine(failing_primary, fb_factory)
    fb_lines = hybrid(img)
    assert fb_calls["n"] == 1
    assert fb_lines[0].text == "Văn bản dự phòng"


def test_google_vision_upload_cache_and_pdf_highlight(tmp_path, monkeypatch):
    pdf = pymupdf.open()
    page = pdf.new_page(width=595, height=842)
    page.draw_rect(pymupdf.Rect(50, 50, 300, 120), fill=(0, 0, 0))
    body = pdf.tobytes()
    pdf.close()

    eng = google_ocr.GoogleVisionEngine(
        api_key="AIzaDummy",
        requester=lambda payload, key: _sample_vision_payload(),
    )
    doc_id, pages, meta = uploads.save_upload(body, "quyet_dinh_scan.pdf", tmp_path / "uploads", tmp_path / "ocr", eng)
    assert meta["ocr_done"] is True
    assert pages[0]["source"] == "tesseract"
    assert "21/BC-SGDĐT" in pages[0]["text"]

    monkeypatch.setattr(web_app, "OCR_DIR", tmp_path / "ocr")
    with pymupdf.open(tmp_path / "uploads" / doc_id / "source.pdf") as doc:
        rects = web_app._highlight_rects(doc[0], doc_id, 1, "tesseract", "Số: 21/BC-SGDĐT")
    assert len(rects) == 1
    assert rects[0].width > 0 and rects[0].height > 0


def test_ocr_settings_endpoints_and_default_engine(tmp_path, monkeypatch):
    persisted = {}
    monkeypatch.setattr(google_ocr, "_persist_env", lambda updates: persisted.update(updates))
    monkeypatch.setenv("OCR_ENGINE", "auto")
    monkeypatch.setenv("GOOGLE_VISION_API_KEY", "")

    web_app.state.clear()
    web_app.state.update(
        assistant=web_app.Assistant([p for p in sample_pages() if p["doc_id"] == "qd_125"]),
        paths={},
        meta={"qd_125": {"group": "test", "split": "dev"}},
    )
    from src.auth import PRESET_USERS, UserSession, get_auth_manager
    import secrets
    import time

    tok = secrets.token_hex(16)
    mgr = get_auth_manager()
    monkeypatch.setitem(mgr.active_sessions, tok, UserSession(tok, "admin", time.time(), dict(PRESET_USERS["admin"])))
    admin_headers = {"Authorization": f"Bearer {tok}"}

    with TestClient(web_app.app) as c:
        st0 = c.get("/api/ocr/status").json()
        assert st0["active_engine"] == "tesseract"
        assert st0["google_vision_configured"] is False

        assert c.post("/api/ocr/config", json={"engine": "google_vision"}).status_code == 401

        r_save = c.post(
            "/api/ocr/config",
            headers=admin_headers,
            json={"engine": "auto", "google_vision_api_key": "AIzaSyTestKey123456"},
        )
        assert r_save.status_code == 200
        d_save = r_save.json()
        assert d_save["google_vision_configured"] is True
        assert d_save["active_engine"] == "google_vision"
        assert "AIzaSyTestKey123456" not in str(d_save)
        assert persisted["GOOGLE_VISION_API_KEY"] == "AIzaSyTestKey123456"

        eng = ocr.default_ocr_engine()
        assert isinstance(eng, google_ocr.FallbackOcrEngine)
        assert eng.name == "google_vision"

        cloud = c.get("/api/cloud/status").json()
        assert cloud["ocr"]["active_engine"] == "google_vision"

        r_clr = c.post("/api/ocr/config", headers=admin_headers, json={"clear_api_key": True})
        assert r_clr.status_code == 200
        assert r_clr.json()["google_vision_configured"] is False
        assert r_clr.json()["active_engine"] == "tesseract"

    web_app.state.clear()


def test_gemini_vision_ocr_parsing_routing_and_401_fallback():
    gemini_resp = {
        "candidates": [{
            "content": {
                "parts": [{
                    "text": (
                        '[{"text": "SỞ GIÁO DỤC - ĐÀO TẠO", "box_2d": [100, 60, 130, 340]}, '
                        '{"text": "CỘNG HOÀ XÃ HỘI CHỦ NGHĨA VIỆT NAM", "box_2d": [100, 540, 130, 920]}, '
                        '{"text": "Số: 21/BC-SGD&ĐT", "box_2d": [140, 60, 170, 320]}, '
                        '{"text": "BÁO CÁO", "box_2d": [210, 420, 240, 580]}]'
                    )
                }]
            }
        }]
    }
    lines = google_ocr.parse_gemini_ocr_response(gemini_resp, page_width=1000, page_height=2000)
    assert len(lines) == 4
    num_line = next(l for l in lines if "21/BC-SGD&ĐT" in l.text)
    assert num_line.bbox == (60, 280, 320, 340)
    texts = [l.text for l in lines]
    assert texts.index("Số: 21/BC-SGD&ĐT") < texts.index("CỘNG HOÀ XÃ HỘI CHỦ NGHĨA VIỆT NAM") < texts.index("BÁO CÁO")

    # 1. Khóa dạng AQ. -> gọi thẳng Gemini endpoint
    calls = []
    img = np.full((300, 500, 3), 255, dtype=np.uint8)
    eng_aq = google_ocr.GoogleVisionEngine(
        api_key="AQ.Ab8RNTestKey",
        requester=lambda payload, k: (_ for _ in ()).throw(AssertionError("Không được gọi Cloud Vision cho khóa AQ.")),
        gemini_requester=lambda url, payload, k: (calls.append(url), gemini_resp)[1],
    )
    res_aq = eng_aq(img)
    assert len(calls) == 1 and "generativelanguage.googleapis.com" in calls[0]
    assert any("21/BC-SGD&ĐT" in l.text for l in res_aq)

    # 2. Khóa AIza bị Cloud Vision từ chối 401 -> tự động chuyển sang Gemini endpoint
    gem_calls = []
    eng_fb = google_ocr.GoogleVisionEngine(
        api_key="AIzaFallbackKey",
        requester=lambda payload, k: (_ for _ in ()).throw(RuntimeError("Google API lỗi HTTP 401: API keys are not supported")),
        gemini_requester=lambda url, payload, k: (gem_calls.append(url), gemini_resp)[1],
    )
    res_fb = eng_fb(img)
    assert len(gem_calls) == 1
    assert any("21/BC-SGD&ĐT" in l.text for l in res_fb)

