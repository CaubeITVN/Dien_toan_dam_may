"""Web demo qua TestClient: văn bản tự tạo, không cần dữ liệu thật hay engine OCR.

Trợ lý dựng từ trang mẫu có dấu; PDF tự tạo chỉ để render ảnh trang (phông Helvetica không có chữ có dấu).
"""
import pymupdf
import pytest
from fastapi.testclient import TestClient

from src.archive_qa import get_session_manager
from src.chat_store import ChatSessionStore
from src.qa import Assistant
from tests.fixtures import pages_of, sample_pages
from web import app as web_app


def make_pdf(path, n_pages, filler="noi dung van ban mau "):
    doc = pymupdf.open()
    for i in range(n_pages):
        doc.new_page().insert_text((50, 60), f"Trang {i + 1}\n" + filler * 30, fontsize=9)
    doc.save(path)
    doc.close()


@pytest.fixture()
def client(tmp_path, monkeypatch):
    pdf = tmp_path / "qd_125.pdf"
    make_pdf(pdf, 2)
    monkeypatch.setattr(web_app, "UPLOAD_DIR", tmp_path / "uploads")
    monkeypatch.setattr(web_app, "OCR_DIR", tmp_path / "ocr")
    get_session_manager().sessions.clear()
    web_app.state.clear()
    web_app.state.update(
        assistant=Assistant([p for p in sample_pages() if p["doc_id"] == "qd_125"]),
        paths={"qd_125": pdf},
        meta={"qd_125": {"group": "test", "split": "dev"}},
        chat_store=ChatSessionStore(tmp_path / "chat_sessions.json"),
    )
    web_app.render_png.cache_clear()
    with TestClient(web_app.app) as c:
        yield c
    get_session_manager().sessions.clear()
    web_app.state.clear()


@pytest.fixture()
def admin_headers(monkeypatch):
    import secrets
    import time
    from src.auth import PRESET_USERS, UserSession, get_auth_manager

    tok = secrets.token_hex(16)
    mgr = get_auth_manager()
    sess = UserSession(token=tok, username="admin", created_at=time.time(), user_info=dict(PRESET_USERS["admin"]))
    monkeypatch.setitem(mgr.active_sessions, tok, sess)
    return {"Authorization": f"Bearer {tok}"}


def test_docs_and_card(client):
    docs = client.get("/api/docs").json()
    assert [d["doc_id"] for d in docs] == ["qd_125"]
    card = client.get("/api/docs/qd_125").json()
    assert {f["name"] for f in card["fields"]} >= {"doc_number", "issue_date", "signer"}
    assert client.get("/api/docs/khong_co").status_code == 404


def test_ask_returns_citations(client):
    a = client.get("/api/ask", params={"q": "Ai ký Quyết định 125/QĐ-SGDĐT?"}).json()
    assert a["status"] == "answered" and a["citations"][0]["doc_id"] == "qd_125"
    assert client.get("/api/ask", params={"q": "  "}).status_code == 400


def test_post_ask_with_selected_sources(client):
    r = client.post("/api/ask", json={"question": "Ai ký Quyết định 125/QĐ-SGDĐT?", "doc_ids": ["qd_125"]})
    a = r.json()
    assert r.status_code == 200 and a["status"] == "answered" and a["citations"][0]["label"]
    assert client.post("/api/ask", json={"question": "Ai ký?", "doc_ids": []}).json()["status"] == "refused"
    card = client.get("/api/docs/qd_125").json()
    assert card["suggestions"] and card["label"]


def test_summary_endpoint(client, tmp_path, monkeypatch):
    from src import summarize
    monkeypatch.setattr(summarize, "SUMMARY_DIR", tmp_path / "summaries")
    assert client.get("/api/docs/qd_125/summary", params={"cached_only": True}).json()["points"] == []
    s = client.get("/api/docs/qd_125/summary").json()
    assert s["kind"] == "extractive" and s["points"] and s["citations"][0]["label"]
    assert client.get("/api/docs/qd_125/summary", params={"cached_only": True}).json()["points"]
    assert client.get("/api/docs/khong_co/summary").status_code == 404


def test_page_png_with_highlight(client):
    r = client.get("/api/page/qd_125/1.png", params={"start": 0, "end": 40})
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content[:4] == b"\x89PNG"
    assert client.get("/api/page/qd_125/9.png").status_code == 404


def test_upload_pdf_and_reject_non_pdf(client, admin_headers, tmp_path):
    pdf = tmp_path / "moi.pdf"
    make_pdf(pdf, 1)
    assert client.post(
        "/api/upload",
        content=pdf.read_bytes(),
        headers={"Content-Type": "application/pdf", "X-Filename": "moi.pdf"},
    ).status_code == 401

    r = client.post(
        "/api/upload",
        content=pdf.read_bytes(),
        headers={**admin_headers, "Content-Type": "application/pdf", "X-Filename": "m%E1%BB%9Bi.pdf"},
    )
    assert r.status_code == 200
    body = r.json()
    assert body["doc_id"].startswith("up_") and body["doc_id"].endswith("_moi") and body["n_pages"] == 1
    assert len(client.get("/api/docs").json()) == 2
    assert body["upload"]["original_name"] == "mới.pdf"
    assert (tmp_path / "uploads" / body["doc_id"] / "source.pdf").exists()
    assert [u["doc_id"] for u in client.get("/api/uploads").json()] == [body["doc_id"]]
    assert client.post("/api/upload", content=b"hello", headers=admin_headers).status_code == 400
    assert client.delete(f"/api/uploads/{body['doc_id']}").status_code == 401

    assert client.delete(f"/api/uploads/{body['doc_id']}", headers=admin_headers).status_code == 200
    assert not (tmp_path / "uploads" / body["doc_id"]).exists()
    assert len(client.get("/api/docs").json()) == 1
    assert client.delete("/api/uploads/qd_125", headers=admin_headers).status_code == 404, "không xóa được văn bản kho chính"


def test_login_uses_env_password_and_no_default(monkeypatch):
    from src.auth import AuthManager
    msgs = []
    m = AuthManager(environ={"APP_ADMIN_PASSWORD": "mat-khau-thu-nghiem"}, announce=msgs.append)
    assert not m.password_generated and msgs == []
    assert m.authenticate("admin", "abc@123") is None, "không còn mật khẩu cố định"
    assert m.authenticate("admin", "") is None
    res = m.authenticate("admin", "mat-khau-thu-nghiem")
    assert res and "password_hash" not in res["user"] and m.verify_token(res["token"])["username"] == "admin"


def test_login_random_password_printed_once_when_env_missing():
    from src.auth import AuthManager
    msgs = []
    m = AuthManager(environ={}, announce=msgs.append)
    assert m.password_generated and len(msgs) == 1
    pw = msgs[0].rsplit(": ", 1)[1]
    assert len(pw) >= 12 and m.authenticate("admin", pw) is not None
    assert m.authenticate("admin", "abc@123") is None
    other = AuthManager(environ={}, announce=lambda s: None)
    assert other.password_generated and other.authenticate("admin", pw) is None, "mỗi lần khởi động một mật khẩu khác"


def test_login_endpoint_rejects_old_default_password(client):
    assert client.post("/api/auth/login", json={"username": "admin", "password": "abc@123"}).status_code == 401
    from src.auth import get_auth_manager
    assert "abc@123" not in repr(get_auth_manager()._password_hashes)


def test_no_hardcoded_password_in_sources():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for rel in ("src/auth.py", "web/app.py", "README.md", "HUONG_DAN_CHAY.txt"):
        assert "abc@123" not in (root / rel).read_text(encoding="utf-8"), rel


def test_conversational_chatbot_endpoints(client):
    r_hi = client.post("/api/ask", json={"question": "Xin chào!"})
    assert r_hi.status_code == 200
    d_hi = r_hi.json()
    assert d_hi["status"] == "answered"
    assert d_hi["kind"] == "conversation"
    assert d_hi["suggestions"]

    r_help = client.post("/api/ask", json={"question": "Bạn làm được gì?"})
    assert r_help.status_code == 200
    assert r_help.json()["status"] == "answered"
    assert r_help.json()["kind"] == "conversation"

    r_stats = client.post("/api/ask", json={"question": "Thống kê kho lưu trữ"})
    assert r_stats.status_code == 200
    d_stats = r_stats.json()
    assert d_stats["status"] == "answered"
    assert d_stats["kind"] == "archive_stats"
    assert "Phông" in d_stats["text"]


def test_chat_sessions_crud_persistence_and_archive_routes_removed(client, admin_headers):
    # Cổng lưu trữ cũ đã bị xóa
    assert client.get("/api/archive/tree").status_code == 404
    assert client.get("/api/archive/dossiers").status_code == 404
    assert client.post("/api/archive/search", json={"query": "chuyển đổi số"}).status_code == 404
    assert client.post("/api/llm/config", json={"provider": "openrouter"}).status_code == 401

    # Tạo phiên chat mới (tính theo tài khoản đã đăng nhập mới lưu bền vững)
    r_new = client.post("/api/sessions", headers=admin_headers, json={"selected_doc_ids": ["qd_125"]})
    assert r_new.status_code == 200
    sess = r_new.json()
    sid = sess["session_id"]
    assert sess["selected_doc_ids"] == ["qd_125"]
    assert sess["ephemeral"] is False
    assert any(s["session_id"] == sid for s in client.get("/api/sessions", headers=admin_headers).json()["sessions"])

    # Hỏi đáp trong phiên -> tự động đặt tiêu đề & lưu 2 tin nhắn (user + bot)
    q1 = "Quyết định 125/QĐ-SGDĐT quy định nội dung gì?"
    r_ask1 = client.post("/api/ask", headers=admin_headers, json={"question": q1, "session_id": sid, "doc_ids": ["qd_125"]})
    assert r_ask1.status_code == 200
    ans1 = r_ask1.json()
    assert ans1["status"] == "answered"
    assert ans1["session"]["session_id"] == sid
    assert ans1["session"]["message_count"] == 2
    assert "Quyết định 125" in ans1["session"]["title"]

    detail = client.get(f"/api/sessions/{sid}", headers=admin_headers).json()
    assert len(detail["messages"]) == 2
    assert detail["messages"][0]["role"] == "user"
    assert detail["messages"][1]["role"] == "bot"
    assert detail["messages"][1]["answer"]["citations"]

    # Đổi tên phiên chat
    r_upd = client.patch(
        f"/api/sessions/{sid}",
        headers=admin_headers,
        json={"title": "Tra cứu Quyết định 125", "selected_doc_ids": ["qd_125"]},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["title"] == "Tra cứu Quyết định 125"

    # Mô phỏng container mất bộ nhớ RAM của SessionManager -> hydrate từ chat_store khi hỏi nối tiếp
    get_session_manager().sessions.clear()
    r_ask2 = client.post("/api/ask", headers=admin_headers, json={"question": "Ai ký?", "session_id": sid})
    assert r_ask2.status_code == 200
    ans2 = r_ask2.json()
    assert ans2["status"] == "answered"
    assert ans2["citations"][0]["doc_id"] == "qd_125"
    assert ans2["session"]["message_count"] == 4
    assert ans2["session"]["title"] == "Tra cứu Quyết định 125"

    # Xóa phiên chat
    r_del = client.delete(f"/api/sessions/{sid}", headers=admin_headers)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] == sid
    assert client.get(f"/api/sessions/{sid}", headers=admin_headers).status_code == 404


def test_guest_chat_and_session_limits_vs_authenticated_unlimited(client, admin_headers):
    # Khách ban đầu: còn 5/5 lượt tạo phiên mới
    st0 = client.get("/api/sessions").json()["quota"]
    assert st0["unlimited"] is False
    assert st0["max_turns_per_session"] == 3
    assert st0["max_session_creates"] == 5
    assert st0["remaining_session_creates"] == 5

    # Tạo phiên 1 -> hỏi tối đa 3 câu, câu thứ 4 bị chặn 403
    s1 = client.post("/api/sessions", json={"selected_doc_ids": ["qd_125"]}).json()["session_id"]
    for i in range(3):
        r_ok = client.post("/api/ask", json={"question": f"Ai ký Quyết định 125/QĐ-SGDĐT? ({i + 1})", "session_id": s1})
        assert r_ok.status_code == 200
    r_4 = client.post("/api/ask", json={"question": "Câu thứ 4 vượt giới hạn?", "session_id": s1})
    assert r_4.status_code == 403

    # Tạo thêm 4 phiên (tổng 5 lượt), kể cả xóa bớt 1 phiên thì lượt tạo thứ 6 vẫn bị chặn 403
    for _ in range(4):
        assert client.post("/api/sessions", json={}).status_code == 200
    assert client.delete(f"/api/sessions/{s1}").status_code == 200
    assert client.post("/api/sessions", json={}).status_code == 403
    assert client.post("/api/ask", json={"question": "Hỏi tự tạo phiên mới"}).status_code == 403

    # Đã đăng nhập -> không giới hạn cả tạo phiên lẫn số câu hỏi mỗi phiên
    q_admin = client.get("/api/sessions", headers=admin_headers).json()["quota"]
    assert q_admin["unlimited"] is True
    s_admin = client.post("/api/sessions", headers=admin_headers, json={}).json()["session_id"]
    for i in range(4):
        r_a = client.post("/api/ask", headers=admin_headers, json={"question": f"Ai ký Quyết định 125/QĐ-SGDĐT? ({i + 1})", "session_id": s_admin})
        assert r_a.status_code == 200
        assert r_a.json()["quota"]["unlimited"] is True


def test_guest_session_detail_includes_quota(client):
    sess = client.post("/api/sessions", json={"selected_doc_ids": ["qd_125"]}).json()
    sid = sess["session_id"]
    client.post("/api/ask", json={"question": "Ai ký Quyết định 125/QĐ-SGDĐT?", "session_id": sid})
    detail = client.get(f"/api/sessions/{sid}").json()
    assert detail["quota"]["session_id"] == sid
    assert detail["quota"]["session_turns_used"] == 1
    assert detail["quota"]["remaining_turns_in_session"] == 2


def test_guest_quota_concurrent_race_condition(client, monkeypatch):
    import concurrent.futures
    import time

    orig_handle = web_app.handle_archive_query

    def slow_handle(*args, **kwargs):
        time.sleep(0.05)
        return orig_handle(*args, **kwargs)

    monkeypatch.setattr(web_app, "handle_archive_query", slow_handle)

    client.get("/api/sessions")
    sid = client.post("/api/sessions", json={"selected_doc_ids": ["qd_125"]}).json()["session_id"]

    # 6 request song song vào cùng 1 phiên -> chỉ tối đa 3 lượt được phép thành công
    def ask_one(idx: int):
        return client.post(
            "/api/ask",
            json={"question": f"Ai ký Quyết định 125/QĐ-SGDĐT? ({idx})", "session_id": sid},
        ).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(ask_one, range(6)))

    assert statuses.count(200) == 3
    assert statuses.count(403) == 3
    assert web_app._chat_store().count_user_turns(sid) == 3

    # 8 request tạo phiên song song -> tổng lượt tạo của khách (đã dùng 1 ở trên) không vượt quá 5
    def create_one(_idx: int):
        return client.post("/api/sessions", json={}).status_code

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        create_statuses = list(pool.map(create_one, range(8)))

    assert create_statuses.count(200) == 4
    assert create_statuses.count(403) == 4


def test_per_account_session_isolation_and_ephemeral_guest(client, admin_headers):
    store = web_app._chat_store()

    # 1. Khách chưa đăng nhập chat trên cùng máy/IP -> không liệt kê và không lưu xuống tệp đĩa
    g_new = client.post("/api/sessions", json={"selected_doc_ids": ["qd_125"]})
    assert g_new.status_code == 200
    g_sid = g_new.json()["session_id"]
    assert g_new.json()["ephemeral"] is True
    g_ask = client.post("/api/ask", json={"question": "Ai ký Quyết định 125/QĐ-SGDĐT?", "session_id": g_sid})
    assert g_ask.status_code == 200
    assert g_ask.json()["session"]["ephemeral"] is True

    # GET /api/sessions của khách luôn rỗng kể cả trên cùng trình duyệt/IP
    assert client.get("/api/sessions").json()["sessions"] == []

    # Tải lại store từ đĩa -> phiên khách hoàn toàn không được lưu
    store.reload()
    assert store.count_persisted_sessions() == 0
    assert store.get_session(g_sid, owner="admin") is None

    # 2. Tài khoản admin tạo phiên -> lưu theo tài khoản admin; khách không thể xem/sửa/xóa/ghi đè
    a_new = client.post("/api/sessions", headers=admin_headers, json={"title": "Phiên mật admin"})
    assert a_new.status_code == 200
    a_sid = a_new.json()["session_id"]
    a_ask = client.post("/api/ask", headers=admin_headers, json={"question": "Ai ký Quyết định 125/QĐ-SGDĐT?", "session_id": a_sid})
    assert a_ask.status_code == 200

    admin_list = client.get("/api/sessions", headers=admin_headers).json()["sessions"]
    assert [s["session_id"] for s in admin_list] == [a_sid]
    assert client.get("/api/sessions").json()["sessions"] == []

    # Khách thử truy cập / sửa / xóa hoặc gửi session_id của admin vào /api/ask
    assert client.get(f"/api/sessions/{a_sid}").status_code == 404
    assert client.patch(f"/api/sessions/{a_sid}", json={"title": "Chiếm quyền"}).status_code == 404
    assert client.delete(f"/api/sessions/{a_sid}").status_code == 404
    g_probe = client.post("/api/ask", json={"question": "Ai ký Quyết định 125/QĐ-SGDĐT?", "session_id": a_sid})
    assert g_probe.status_code == 200
    assert g_probe.json()["session_id"] != a_sid
    assert client.get(f"/api/sessions/{a_sid}", headers=admin_headers).json()["messages"][0]["text"] != "Chiếm quyền"

    # 3. Cô lập giữa hai tài khoản khác nhau (admin không thấy phiên của other_user)
    other = store.create_session(title="Phiên tài khoản khác", owner="other_user")
    other_sid = other["session_id"]
    assert all(s["session_id"] != other_sid for s in client.get("/api/sessions", headers=admin_headers).json()["sessions"])
    assert client.get(f"/api/sessions/{other_sid}", headers=admin_headers).status_code == 404
    assert client.patch(f"/api/sessions/{other_sid}", headers=admin_headers, json={"title": "Sửa trộm"}).status_code == 404
    assert client.delete(f"/api/sessions/{other_sid}", headers=admin_headers).status_code == 404

