"""Kiểm thử nâng cấp tìm kiếm từ câu hỏi mơ hồ, thu hẹp/sửa manh mối, cổng từ chối có hướng dẫn và bộ nhớ phiên."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from src.archive import ArchiveManager
from src.archive_qa import ChatSession, get_session_manager, handle_archive_query
from src.chat_store import ChatSessionStore
from src.ingest import PAGES_PATH, read_jsonl
from src.qa import Assistant
from web import app as web_app

RESTRICTED_SGD_DOCS = {
    "Cong_van_06",
    "Cong_van_07",
    "tn_295981",
    "tn_296173",
    "tn_297096",
    "tn_298937",
    "TTTN_02",
    "TTTN_03",
}


@pytest.fixture(scope="module")
def real_env():
    pages = read_jsonl(PAGES_PATH)
    assistant = Assistant(pages)
    archive_mgr = ArchiveManager(auto_save=False)
    return assistant, archive_mgr


@pytest.fixture()
def real_web_client(tmp_path, real_env, monkeypatch):
    assistant, archive_mgr = real_env
    monkeypatch.setattr(web_app, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(web_app, "OCR_DIR", tmp_path / "ocr")
    get_session_manager().sessions.clear()
    web_app.state.clear()
    web_app.state.update(
        assistant=assistant,
        paths={},
        meta={},
        archive_mgr=archive_mgr,
        chat_store=ChatSessionStore(tmp_path / "chat_sessions.json"),
    )
    web_app.render_png.cache_clear()
    with TestClient(web_app.app) as c:
        yield c
    get_session_manager().sessions.clear()
    web_app.state.clear()


class _FakeRefusingLLM:
    model_id = "fake/refuser"

    def __call__(self, messages, max_new_tokens=None):
        if "NGUỒN:" not in messages[-1]["content"]:
            return {"text": "", "seconds": 0.0, "new_tokens": 0}
        return {"text": "KHÔNG ĐỦ CĂN CỨ.", "seconds": 0.1, "new_tokens": 5}


def test_broad_query_narrowing_finds_doc_outside_initial_top5(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-narrow-1")

    r1 = handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="public")
    assert r1["status"] == "answered"
    assert r1["kind"] == "discovery"
    assert len(sess.discovery_state["candidate_doc_ids"]) > 5
    first_five = list(sess.discovery_state["displayed_doc_ids"])
    assert len(first_five) == 5
    assert "Quyet_dinh_03" not in first_five, "Quyet_dinh_03 nằm ngoài nhóm 5 mục đầu"
    for c in r1["citations"]:
        assert c["doc_id"] not in RESTRICTED_SGD_DOCS

    # Bổ sung chi tiết thu hẹp sang văn bản tập huấn kỹ năng nằm ngoài top 5 ban đầu
    r2 = handle_archive_query("về tập huấn kĩ năng", sess, assistant, archive_mgr, user_role="public")
    assert r2["status"] == "answered"
    assert r2["kind"] == "discovery"
    assert "Quyet_dinh_03" in sess.discovery_state["displayed_doc_ids"]

    # Chọn mục chứa Quyet_dinh_03 theo đúng số thứ tự vừa hiển thị và hỏi ai ký
    ord_pos = sess.discovery_state["displayed_doc_ids"].index("Quyet_dinh_03") + 1
    r3 = handle_archive_query(f"cái thứ {ord_pos} ai ký?", sess, assistant, archive_mgr, user_role="public")
    assert r3["status"] == "answered"
    assert "Nguyễn Mạnh Sơn" in r3["text"]
    assert r3["citations"][0]["doc_id"] == "Quyet_dinh_03"


def test_pagination_then_second_item_points_to_new_slice(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-page-1")

    handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="public")
    slice1 = list(sess.discovery_state["displayed_doc_ids"])

    r2 = handle_archive_query("xem thêm", sess, assistant, archive_mgr, user_role="public")
    assert r2["kind"] == "discovery"
    slice2 = list(sess.discovery_state["displayed_doc_ids"])
    assert slice2 != slice1 and len(slice2) >= 2

    second_doc = slice2[1]
    r3 = handle_archive_query("cái thứ hai ai ký?", sess, assistant, archive_mgr, user_role="public")
    assert sess.discovery_state["selected_doc_id"] == second_doc
    if r3["status"] == "answered":
        assert r3["citations"][0]["doc_id"] == second_doc
    else:
        # Nếu văn bản số 2 không trích được người ký, phải giải thích rõ và đề xuất mở PDF đúng tài liệu đó
        assert r3["kind"] == "guided_refusal"
        assert r3["citations"] == []
        assert sess.discovery_state["pending_action"]["doc_id"] == second_doc


def test_empty_filter_proposes_relaxation_and_yes_runs_immediately(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-empty-relax")

    r1 = handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="public")
    total_before = len(sess.discovery_state["candidate_doc_ids"])
    assert total_before >= 15

    # Năm 2024 không có văn bản Sở Giáo dục trong tập công khai
    r2 = handle_archive_query("năm 2024", sess, assistant, archive_mgr, user_role="public")
    assert r2["status"] == "refused"
    assert r2["kind"] == "guided_refusal"
    assert "2024" in r2["text"]
    assert r2["citations"] == []
    assert sess.discovery_state["pending_action"]["type"] == "relax_clue"
    assert sess.discovery_state["pending_action"]["clue_key"] == "year"

    # Người dùng đáp "có" -> bỏ điều kiện năm, giữ chủ đề và trả kết quả ngay trong lượt đó
    r3 = handle_archive_query("có", sess, assistant, archive_mgr, user_role="public")
    assert r3["status"] == "answered"
    assert r3["kind"] == "discovery"
    assert len(sess.discovery_state["candidate_doc_ids"]) == total_before
    assert sess.discovery_state["pending_action"].get("type") != "relax_clue"


def test_soft_clue_correction_dont_remember_and_topic_switch(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-clues")

    handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="public")

    # Manh mối chưa chắc chắn ("hình như năm 2024") -> giữ các ứng viên ở năm khác
    r_soft = handle_archive_query("hình như năm 2024", sess, assistant, archive_mgr, user_role="public")
    assert r_soft["status"] == "answered"
    assert r_soft["kind"] == "discovery"
    assert sess.discovery_state["clues"]["year"]["certainty"] == "soft"
    assert len(sess.discovery_state["displayed_doc_ids"]) > 0

    # Nhớ nhầm -> thay thế bằng năm 2015 -> các văn bản năm 2015 xuất hiện
    r_fix = handle_archive_query("Tôi nhớ nhầm, là năm 2015", sess, assistant, archive_mgr, user_role="public")
    assert r_fix["status"] == "answered"
    assert sess.discovery_state["clues"]["year"] == {"value": "2015", "certainty": "hard"}
    assert "Quyet_dinh_03" in sess.discovery_state["candidate_doc_ids"]

    # Người dùng bảo "Tôi không nhớ" -> bỏ qua câu hỏi vừa hỏi, không lặp lại câu hỏi năm
    sess.discovery_state["last_question_dim"] = "year"
    r_dk = handle_archive_query("Tôi không nhớ", sess, assistant, archive_mgr, user_role="public")
    assert r_dk["status"] == "answered"
    assert "year" in sess.discovery_state["dismissed_clues"]
    assert sess.discovery_state["last_question_dim"] != "year"

    # Đổi sang chủ đề mới
    r_new = handle_archive_query("tìm tài liệu về chuyển đổi số", sess, assistant, archive_mgr, user_role="public")
    assert r_new["status"] == "answered"
    assert r_new["kind"] == "discovery"
    assert "chuyển đổi số" in (sess.discovery_state["topic_query"] or "").lower()
    assert "year" not in sess.discovery_state["clues"]


def test_identified_doc_missing_evidence_both_gates_propose_pdf_without_fake_citation(real_env):
    assistant, archive_mgr = real_env
    # 1. Cổng từ chối tầng truy hồi trên văn bản nêu đích danh trên toàn kho công khai
    sess_full = ChatSession("disc-5c-full")
    r0 = handle_archive_query(
        "Ai ký Quyết định 1127/QĐ-SGDĐT?",
        sess_full,
        assistant,
        archive_mgr,
        user_role="public",
    )
    assert r0["status"] == "refused" and r0["kind"] == "guided_refusal"
    assert r0["citations"] == []
    assert sess_full.discovery_state["pending_action"]["type"] == "open_pdf"
    assert sess_full.discovery_state["pending_action"]["doc_id"] == "Cong_van_09"

    # 1b. Cổng từ chối tầng truy hồi khi truyền doc_ids cụ thể
    sess = ChatSession("disc-5c-ret")
    r1 = handle_archive_query(
        "Ai ký văn bản này?",
        sess,
        assistant,
        archive_mgr,
        doc_ids=["Cong_van_09"],
        user_role="public",
    )
    assert r1["status"] == "refused"
    assert r1["kind"] == "guided_refusal"
    assert r1["citations"] == []
    assert "PDF" in r1["text"]
    assert sess.discovery_state["pending_action"]["type"] == "open_pdf"
    assert sess.discovery_state["pending_action"]["doc_id"] == "Cong_van_09"

    # Người dùng đồng ý mở giúp -> trả về lệnh mở PDF đúng trang
    r2 = handle_archive_query("mở giúp tôi", sess, assistant, archive_mgr, user_role="public")
    assert r2["status"] == "answered"
    assert r2["kind"] == "discovery_action"
    assert r2["open_viewer"]["doc_id"] == "Cong_van_09"

    # 2. Cổng từ chối tầng LLM ("KHÔNG ĐỦ CĂN CỨ") cũng đi qua bước hướng dẫn, không rơi về trích câu lạc đề
    sess_llm = ChatSession("disc-5c-llm")
    r_llm = handle_archive_query(
        "Thủ đô của nước Pháp là gì?",
        sess_llm,
        assistant,
        archive_mgr,
        generator=_FakeRefusingLLM(),
        user_role="public",
    )
    assert r_llm["status"] == "refused"
    assert r_llm["kind"] == "guided_refusal"
    assert r_llm["citations"] == []
    assert r_llm["meta"]["llm_refused"] is True
    assert r_llm["meta"]["fallback_extractive"] is False


def test_guest_rbac_three_turn_journey_and_session_reopen(real_web_client):
    c = real_web_client
    s_id = c.post("/api/sessions", json={}).json()["session_id"]

    # Lượt 1: Nêu chủ đề mơ hồ (khách) -> không lộ bất kỳ tài liệu hạn chế nào & không lưu danh sách phiên
    r1 = c.post("/api/ask", json={"question": "sở giáo dục", "session_id": s_id}).json()
    assert r1["status"] == "answered" and r1["kind"] == "discovery"
    assert r1["quota"]["session_turns_used"] == 1
    assert all(cite["doc_id"] not in RESTRICTED_SGD_DOCS for cite in r1["citations"])
    assert c.get("/api/sessions").json()["sessions"] == []

    # Mô phỏng mất bộ nhớ RAM của SessionManager -> nạp lại từ chat_sessions.json khi mở lại phiên
    get_session_manager().sessions.clear()

    # Lượt 2: Bổ sung chi tiết thu hẹp vào văn bản ngoài top 5
    r2 = c.post("/api/ask", json={"question": "về tập huấn kĩ năng", "session_id": s_id}).json()
    assert r2["status"] == "answered" and r2["kind"] == "discovery"
    assert r2["quota"]["session_turns_used"] == 2
    assert any(cite["doc_id"] == "Quyet_dinh_03" for cite in r2["citations"])

    # Lượt 3: Hỏi người ký bằng số thứ tự (đặt đúng vào Quyet_dinh_03 ở vị trí hiển thị)
    pos = next(i for i, cite in enumerate(r2["citations"], start=1) if cite["doc_id"] == "Quyet_dinh_03")
    r3 = c.post("/api/ask", json={"question": f"cái thứ {pos} ai ký?", "session_id": s_id}).json()
    assert r3["status"] == "answered"
    assert "Nguyễn Mạnh Sơn" in r3["text"]
    assert r3["quota"]["session_turns_used"] == 3

    # Lượt 4: Khách vẫn bị giới hạn tối đa 3 câu/phiên
    r4 = c.post("/api/ask", json={"question": "Tóm tắt văn bản này", "session_id": s_id})
    assert r4.status_code == 403


def test_dont_remember_recovers_from_empty_hard_year_filter(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-dont-rem-2024")
    r1 = handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="public")
    assert r1["status"] == "answered" and r1["kind"] == "discovery"

    r2 = handle_archive_query("năm 2024", sess, assistant, archive_mgr, user_role="public")
    assert r2["status"] == "refused" and r2["kind"] == "guided_refusal"
    assert sess.discovery_state["pending_action"]["type"] == "relax_clue"

    r3 = handle_archive_query("Tôi không nhớ", sess, assistant, archive_mgr, user_role="public")
    assert r3["status"] == "answered" and r3["kind"] == "discovery"
    assert len(r3["citations"]) >= 1
    assert "year" not in sess.discovery_state["clues"]


def test_guided_refusal_5a_does_not_hijack_new_broad_topic(real_env):
    assistant, archive_mgr = real_env
    sess = ChatSession("disc-5a-reset")
    # Câu hỏi ngoài phạm vi kích hoạt Tình huống 5a (guided_refusal có danh sách gợi ý liên quan)
    r0 = handle_archive_query(
        "Mức phạt vi phạm giao thông vượt đèn đỏ năm 2025 theo tài liệu trong kho là bao nhiêu?",
        sess,
        assistant,
        archive_mgr,
        generator=_FakeRefusingLLM(),
        user_role="admin",
    )
    assert r0["status"] == "refused" and r0["kind"] == "guided_refusal"
    assert sess.discovery_state["origin"] == "guided_refusal"

    # Chuyển sang chủ đề mới "sở giáo dục" -> không bị kẹt thành điều kiện lọc phụ lên danh sách 5a cũ
    r1 = handle_archive_query("sở giáo dục", sess, assistant, archive_mgr, user_role="admin")
    assert r1["status"] == "answered" and r1["kind"] == "discovery"
    assert sess.discovery_state["origin"] == "discovery"
    assert len(sess.discovery_state["candidate_doc_ids"]) > 20

    r2 = handle_archive_query("về tập huấn kĩ năng", sess, assistant, archive_mgr, user_role="admin")
    assert r2["status"] == "answered" and r2["kind"] == "discovery"
    assert any(c["doc_id"] == "Quyet_dinh_03" for c in r2["citations"])

    pos = next(i for i, c in enumerate(r2["citations"], start=1) if c["doc_id"] == "Quyet_dinh_03")
    r3 = handle_archive_query(f"cái thứ {pos} ban hành ngày nào?", sess, assistant, archive_mgr, user_role="admin")
    assert r3["status"] == "answered"
    assert "02/07/2015" in r3["text"]

