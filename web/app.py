"""Web Cổng Quản lý và Khai thác Tài liệu Lưu trữ Số hóa tỉnh Thái Nguyên.

Tích hợp:
1. Mô hình Phông - Hồ sơ - Văn bản số hóa theo Thông tư 02/2019/TT-BNV và Luật Lưu trữ.
2. Tra cứu đa tiêu chí (Faceted Search) kết hợp toàn văn BM25 và ngữ nghĩa vector e5.
3. Trợ lý ảo AI Hỏi - Đáp nghiệp vụ lưu trữ đa vòng (Multi-turn RAG có dẫn nguồn kép).
4. Xem ảnh trang PDF độ phân giải cao có tô sáng dòng trích dẫn căn cứ.

Chạy từ gốc Du_an/:  python -m src.cli serve   (hoặc uvicorn web.app:app)
"""
from __future__ import annotations

import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from urllib.parse import unquote

import pymupdf
from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from src import uploads
from src.archive import ArchiveManager, get_archive_manager
from src.archive_qa import get_session_manager, handle_archive_query
from src.chat_store import (
    GUEST_MAX_SESSION_CREATES,
    GUEST_MAX_TURNS_PER_SESSION,
    ChatSessionStore,
    get_chat_store,
)
from src.cloud_store import get_cloud_store
from src.config import DATA_DIR, MODELS_DIR, OCR_DIR, RAW_DIR
from src.google_ocr import configure_ocr_engine, ocr_engine_status
from src.ingest import PAGES_PATH, read_jsonl, read_manifest
from src.llm import LocalLLM
from src.metrics import normalize_for_eval
from src.ocr import load_cached
from src.qa import FIELD_LABELS, Assistant
from src.telemetry import get_telemetry
from src.text import remove_diacritics

STATIC_DIR = Path(__file__).parent / "static"
UPLOAD_DIR = uploads.UPLOAD_DIR
VIEW_DPI = 110
OCR_DPI = 300            # bbox trong cache OCR tính trên ảnh render 300 DPI
MAX_UPLOAD_BYTES = 30 * 1024 * 1024
_SAFE_DOC_ID = re.compile(r"^[A-Za-z0-9_.\-]{1,120}$")

state: dict = {}
_state_lock = threading.RLock()
_startup_ready = threading.Event()
_startup_ready.set()


def _release_memory() -> None:
    """Thu hồi bộ nhớ Python, bộ đệm C của MuPDF và heap glibc trên Linux."""
    import gc

    gc.collect()
    try:
        pymupdf.TOOLS.store_shrink(100)
    except Exception:
        pass
    if os.name != "nt":
        try:
            import ctypes

            ctypes.CDLL("libc.so.6").malloc_trim(0)
        except Exception:
            pass


def _archive_mgr() -> ArchiveManager:
    with _state_lock:
        if "archive_mgr" not in state:
            state["archive_mgr"] = get_archive_manager()
        return state["archive_mgr"]


def _chat_store() -> ChatSessionStore:
    with _state_lock:
        cs = state.get("chat_store")
    return cs if cs is not None else get_chat_store()


def load_state(pages_path: Path = PAGES_PATH) -> None:
    """Nạp kho chính (data/processed), kho lưu trữ số hóa và các tệp tải lên."""
    pages = read_jsonl(pages_path) if pages_path.exists() else []
    meta = {r["doc_id"]: r for r in read_manifest()} if pages else {}
    paths = {d: RAW_DIR / f"{d}.pdf" for d in {p["doc_id"] for p in pages}}
    archive_mgr = ArchiveManager(auto_save=True)
    _chat_store().reload()

    for doc_id, pdf, up_pages, up_meta in uploads.list_uploads(UPLOAD_DIR, OCR_DIR):
        pages.extend(up_pages)
        paths[doc_id] = pdf
        meta[doc_id] = up_meta | {"group": "upload", "split": "upload"}
        archive_mgr.ensure_upload_doc(doc_id, up_meta.get("original_name", ""))

    from src.dense import default_encoder

    assistant = Assistant(pages, encoder=default_encoder())
    with _state_lock:
        state.update(
            assistant=assistant,
            paths=paths,
            meta=meta,
            archive_mgr=archive_mgr,
        )
    _release_memory()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    async_boot = os.environ.get("ASYNC_STARTUP", "").strip().lower() in ("1", "true", "yes")
    if async_boot and "assistant" not in state:
        _startup_ready.clear()

        def _bg_init() -> None:
            try:
                get_cloud_store().bootstrap_on_startup(DATA_DIR, MODELS_DIR)
                if "assistant" not in state:
                    load_state()
            finally:
                _startup_ready.set()

        threading.Thread(target=_bg_init, daemon=True, name="cloud-bootstrap").start()
        yield
        return

    get_cloud_store().bootstrap_on_startup(DATA_DIR, MODELS_DIR)
    if "assistant" not in state:
        load_state()
    _startup_ready.set()
    yield


app = FastAPI(
    title="Trợ lý Hỏi đáp Tài liệu — NotebookLM Cloud RAG",
    description="Không gian chat hỏi đáp tài liệu số hóa có lưu phiên (LLM + RAG)",
    lifespan=lifespan,
)


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    status_code = 500
    try:
        resp = await call_next(request)
        status_code = resp.status_code
    finally:
        dur_ms = (time.perf_counter() - t0) * 1000.0
        get_telemetry().record_request(request.url.path, status_code, dur_ms)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.url.path.startswith("/static/") and request.url.path.endswith((".js", ".css", ".html")):
        resp.headers["Cache-Control"] = "no-cache, must-revalidate"
    return resp


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _assistant() -> Assistant:
    if "assistant" not in state and not _startup_ready.is_set():
        _startup_ready.wait(timeout=45)
    if "assistant" not in state:
        raise HTTPException(503, "Hệ thống đang khởi tạo dữ liệu, vui lòng thử lại sau vài giây.")
    return state["assistant"]


def doc_summary(doc_id: str) -> dict:
    a = _assistant()
    try:
        card = a.cards[doc_id]
        pages = a.doc_pages[doc_id]
    except KeyError as exc:
        raise HTTPException(404, "Không có văn bản này") from exc
    meta = state.get("meta", {}).get(doc_id, {})
    upload = {k: meta[k] for k in ("original_name", "uploaded_at", "size_bytes") if k in meta}
    arch_info = _archive_mgr().get_doc_archive_info(doc_id)

    return {
        "doc_id": doc_id,
        "label": a.doc_label(doc_id),
        "upload": upload or None,
        "group": meta.get("group", ""),
        "split": meta.get("split", ""),
        "n_pages": len(pages),
        "n_missing": sum(p["source"] == "missing" for p in pages),
        "doc_type": card.value("doc_type"),
        "doc_number": card.value("doc_number"),
        "issue_date": card.value("issue_date"),
        "issuer": card.value("issuer"),
        "signer": card.value("signer"),
        "subject": card.value("subject") or card.value("title"),
        "flags": card.flags,
        "fond_id": arch_info.get("fond_id"),
        "fond_name": arch_info.get("fond_name"),
        "file_code": arch_info.get("file_code"),
        "ho_so_id": arch_info.get("ho_so_id"),
        "dossier_title": arch_info.get("dossier_title"),
        "retention_period": arch_info.get("retention_period"),
        "usage_mode": arch_info.get("usage_mode"),
        "simulated": arch_info.get("simulated", True),
        "simulated_fields": arch_info.get("simulated_fields", []),
    }


@app.get("/")
@app.get("/notebooklm")
@app.get("/notebook")
def index():
    return FileResponse(STATIC_DIR / "notebooklm.html", headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/cloud")
def cloud_dashboard_view():
    return FileResponse(STATIC_DIR / "cloud.html", headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/healthz")
def healthz():
    return {"status": "ok", "uptime_seconds": get_telemetry().uptime_seconds()}


@app.get("/readyz")
def readyz():
    if "assistant" not in state:
        return Response(
            content='{"ready":false,"reason":"initializing"}',
            status_code=503,
            media_type="application/json",
        )
    a = _assistant()
    st = get_cloud_store().status()
    return {
        "ready": True,
        "n_docs": len(a.doc_pages),
        "n_chunks": len(a.chunks),
        "storage_backend": st["backend"],
        "storage_durable": st["durable"],
    }


@app.get("/api/cloud/status")
def cloud_status():
    """Tổng hợp trạng thái vận hành đám mây, tài nguyên Container, lưu trữ bền vững và LLM."""
    n_sessions = _chat_store().count_persisted_sessions()
    corpus = {"n_docs": 0, "n_pages": 0, "n_chunks": 0, "n_fonds": 0, "n_dossiers": 0, "n_sessions": n_sessions}
    if "assistant" in state:
        a = _assistant()
        mgr = _archive_mgr()
        corpus = {
            "n_docs": len(a.doc_pages),
            "n_pages": sum(len(ps) for ps in a.doc_pages.values()),
            "n_chunks": len(a.chunks),
            "n_fonds": len(mgr.fonds),
            "n_dossiers": len(mgr.dossiers),
            "n_sessions": n_sessions,
        }
    return {
        "service": {
            "name": "NotebookLM Digital Archive Cloud RAG",
            "version": "2.0.0-cloud",
            "stateless_env": os.environ.get("CLOUD_STATELESS_ENV", "").strip() in ("1", "true", "yes"),
        },
        "telemetry": get_telemetry().snapshot(),
        "storage": get_cloud_store().status(),
        "auth": get_auth_manager().status(),
        "llm": _llm().status(),
        "ocr": ocr_engine_status(),
        "corpus": corpus,
    }


class CloudSyncRequest(BaseModel):
    action: str = "push"


@app.post("/api/cloud/sync")
def cloud_sync_api(req: CloudSyncRequest, request: Request):
    """Đồng bộ thủ công dữ liệu trạng thái giữa Container và Cloud Storage (chỉ quản trị viên)."""
    _require_auth(request, ("admin",))
    act = (req.action or "push").strip().lower()
    try:
        res = get_cloud_store().sync_now(DATA_DIR, action=act, models_dir=MODELS_DIR)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if act == "pull":
        load_state()
        _chat_store().reload()
        render_png.cache_clear()
    return {"result": res, "storage": get_cloud_store().status()}


# --- XÁC THỰC NGƯỜI DÙNG & PHÂN QUYỀN (AUTH & RBAC) ---
from src.auth import get_auth_manager


class LoginRequest(BaseModel):
    username: str
    password: str


def _extract_header_token(request: Request) -> str:
    if not isinstance(request, Request):
        return ""
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header:
        scheme, sep, tok = auth_header.partition(" ")
        if sep and scheme.lower() == "bearer":
            return tok.strip()
    return request.headers.get("x-token", "").strip()


def _extract_token(request: Request) -> str:
    hdr = _extract_header_token(request)
    if hdr:
        return hdr
    if isinstance(request, Request) and request.method in ("GET", "HEAD"):
        return request.cookies.get("archive_token", "").strip()
    return ""


def _resolve_request_identity(request: Request | None, claimed_role: str | None = None) -> tuple[str, str | None]:
    """Xác định (role, username) từ token đã xác thực ở Backend; HTTP chưa đăng nhập luôn ép về ('public', None)."""
    if not isinstance(request, Request):
        role = (claimed_role or "public").strip().lower()
        return role, (None if role == "public" else role)
    hdr_token = _extract_header_token(request)
    if hdr_token:
        user = get_auth_manager().verify_token(hdr_token)
        if not user:
            raise HTTPException(401, "Phiên đăng nhập không hợp lệ hoặc đã hết hạn")
        role = str(user.get("role") or "public")
        uname = str(user.get("username") or "").strip() or None
        return role, (uname if role != "public" else None)
    if request.method in ("GET", "HEAD"):
        cookie_token = request.cookies.get("archive_token", "").strip()
        if cookie_token:
            user = get_auth_manager().verify_token(cookie_token)
            if user:
                role = str(user.get("role") or "public")
                uname = str(user.get("username") or "").strip() or None
                return role, (uname if role != "public" else None)
    return "public", None


def _resolve_request_role(request: Request | None, claimed_role: str | None) -> str:
    """Ưu tiên vai trò từ token đã xác thực ở Backend; HTTP chưa đăng nhập luôn ép về 'public'."""
    return _resolve_request_identity(request, claimed_role)[0]


def _require_auth(request: Request, allowed_roles: tuple[str, ...] = ("admin", "internal")) -> dict:
    """Yêu cầu xác thực bằng header Bearer/X-Token cho mọi thao tác ghi/cấu hình."""
    token = _extract_header_token(request)
    if not token:
        raise HTTPException(401, "Yêu cầu đăng nhập để thực hiện thao tác này.")
    user = get_auth_manager().verify_token(token)
    if not user:
        raise HTTPException(401, "Phiên đăng nhập không hợp lệ hoặc đã hết hạn.")
    role = str(user.get("role") or "public").strip().lower()
    if role not in allowed_roles:
        raise HTTPException(403, "Tài khoản không có quyền thực hiện thao tác này.")
    return user


@app.post("/api/auth/login")
def login(req: LoginRequest, response: Response):
    auth_mgr = get_auth_manager()
    wait_sec = auth_mgr.is_locked(req.username)
    if wait_sec > 0:
        raise HTTPException(429, f"Tài khoản đang tạm khóa do nhập sai nhiều lần. Vui lòng thử lại sau {wait_sec} giây.")
    res = auth_mgr.authenticate(req.username, req.password)
    if not res:
        wait_after = auth_mgr.is_locked(req.username)
        if wait_after > 0:
            raise HTTPException(429, f"Nhập sai quá số lần cho phép. Tài khoản bị tạm khóa {wait_after} giây.")
        raise HTTPException(401, "Tên đăng nhập hoặc mật khẩu không chính xác")
    response.set_cookie("archive_token", res["token"], httponly=True, samesite="lax", path="/")
    return res


@app.get("/api/auth/me")
def get_current_user(request: Request):
    token = _extract_token(request)
    if not token:
        return {"authenticated": False, "user": None}
    user = get_auth_manager().verify_token(token)
    if not user:
        return {"authenticated": False, "user": None}
    return {"authenticated": True, "user": user}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response):
    mgr = get_auth_manager()
    for tok in (_extract_header_token(request), request.cookies.get("archive_token", "").strip()):
        if tok:
            mgr.logout(tok)
    response.delete_cookie("archive_token", path="/")
    return {"status": "logged_out"}


@app.get("/api/auth/accounts")
def list_accounts():
    """Danh sách các tài khoản kiểm thử mẫu."""
    return get_auth_manager().list_preset_accounts()


@app.get("/api/status")
def status():
    a = _assistant()
    mgr = _archive_mgr()
    pages = [p for ps in a.doc_pages.values() for p in ps]
    by_source = {}
    for p in pages:
        by_source[p["source"]] = by_source.get(p["source"], 0) + 1
    return {
        "n_docs": len(a.doc_pages),
        "n_pages": len(pages),
        "n_chunks": len(a.chunks),
        "n_fonds": len(mgr.fonds),
        "n_dossiers": len(mgr.dossiers),
        "by_source": by_source,
        "portal_meta": mgr.portal_meta,
    }


@app.get("/api/docs")
def list_docs(request: Request = None):
    """Danh sách văn bản trong kho có thông tin Phông và Hồ sơ (lọc theo quyền tiếp cận)."""
    role = _resolve_request_role(request, None)
    mgr = _archive_mgr()
    docs = [
        doc_summary(d)
        for d in _assistant().doc_pages
        if mgr.can_access_doc(d, user_role=role)
    ]
    return sorted(docs, key=lambda d: (d["group"] != "upload", d["n_missing"] == d["n_pages"], d["doc_id"]))


@app.get("/api/docs/{doc_id}")
def get_doc(doc_id: str, request: Request = None):
    a = _assistant()
    if doc_id not in a.cards:
        raise HTTPException(404, "Không có văn bản này")
    role = _resolve_request_role(request, None)
    if not _archive_mgr().can_access_doc(doc_id, user_role=role):
        raise HTTPException(403, "Bạn không có quyền truy cập văn bản thuộc chế độ hạn chế/nội bộ.")
    card = a.cards[doc_id]
    fields = [
        {"name": k, "label": FIELD_LABELS.get(k, "Chức vụ người ký"), **asdict(v)}
        for k, v in card.fields.items()
    ]
    pages = [
        {"page_no": p["page_no"], "source": p["source"], "n_chars": len(p["text"])}
        for p in a.doc_pages[doc_id]
    ]
    return doc_summary(doc_id) | {"fields": fields, "pages": pages, "suggestions": suggestions(doc_id)}


# --- QUẢN LÝ PHIÊN TRÒ CHUYỆN (CHAT SESSIONS) ---

class SessionCreateRequest(BaseModel):
    title: str | None = None
    selected_doc_ids: list[str] | None = None


class SessionUpdateRequest(BaseModel):
    title: str | None = None
    selected_doc_ids: list[str] | None = None


_SAFE_GUEST_COOKIE = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")


def _guest_key(request: Request | None, response: Response | None = None, *, issue_cookie: bool = False) -> str:
    if not isinstance(request, Request):
        return "ip:local"
    ck = request.cookies.get("nb_guest_id", "").strip()
    if ck and _SAFE_GUEST_COOKIE.match(ck):
        return f"ck:{ck}"
    cf_ip = (request.headers.get("cf-connecting-ip") or "").strip()
    xff = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    host = cf_ip or xff or (request.client.host if request.client else "local")
    ip_key = f"ip:{host}"
    if issue_cookie and response is not None and _chat_store().get_guest_created_count(ip_key) == 0:
        gid = secrets.token_hex(12)
        response.set_cookie("nb_guest_id", gid, httponly=True, samesite="lax", path="/", max_age=30 * 86400)
        return f"ck:{gid}"
    return ip_key


def _quota_payload(
    request: Request | None,
    response: Response | None = None,
    *,
    role: str | None = None,
    issue_cookie: bool = False,
    session_id: str | None = None,
    guest_key: str | None = None,
) -> dict:
    eff_role = role if role is not None else _resolve_request_role(request, None)
    if eff_role != "public":
        return {
            "authenticated": True,
            "unlimited": True,
            "max_turns_per_session": None,
            "max_session_creates": None,
            "guest_sessions_created": 0,
            "remaining_session_creates": None,
            "session_id": session_id,
            "session_turns_used": None,
            "remaining_turns_in_session": None,
        }
    gkey = guest_key or _guest_key(request, response, issue_cookie=issue_cookie)
    store = _chat_store()
    created = store.get_guest_created_count(gkey)
    turns_used = store.count_user_turns(session_id) if session_id else 0
    return {
        "authenticated": False,
        "unlimited": False,
        "max_turns_per_session": GUEST_MAX_TURNS_PER_SESSION,
        "max_session_creates": GUEST_MAX_SESSION_CREATES,
        "guest_sessions_created": created,
        "remaining_session_creates": max(0, GUEST_MAX_SESSION_CREATES - created),
        "session_id": session_id,
        "session_turns_used": turns_used,
        "remaining_turns_in_session": max(0, GUEST_MAX_TURNS_PER_SESSION - turns_used),
    }


@app.get("/api/sessions")
def list_chat_sessions_api(request: Request, response: Response):
    role, owner = _resolve_request_identity(request, None)
    gkey = _guest_key(request, response, issue_cookie=True) if role == "public" else None
    return {
        "sessions": _chat_store().list_sessions(owner=owner),
        "quota": _quota_payload(request, role=role, guest_key=gkey),
    }


@app.post("/api/sessions")
def create_chat_session_api(request: Request, response: Response, req: SessionCreateRequest | None = None):
    store = _chat_store()
    role, owner = _resolve_request_identity(request, None)
    gkey = _guest_key(request, response, issue_cookie=True) if role == "public" else ""
    reserved_create = False
    if role == "public":
        if not store.reserve_guest_session_create(gkey, GUEST_MAX_SESSION_CREATES):
            raise HTTPException(
                403,
                f"Khách chưa đăng nhập chỉ được tạo tối đa {GUEST_MAX_SESSION_CREATES} phiên mới. "
                "Vui lòng bấm 'Đăng nhập' để sử dụng không giới hạn.",
            )
        reserved_create = True
    try:
        sess = store.create_session(
            title=req.title if req else None,
            selected_doc_ids=req.selected_doc_ids if req else None,
            owner=owner,
            guest_key=(gkey if owner is None else None),
        )
        if reserved_create:
            store.commit_guest_session_create(gkey)
            reserved_create = False
    except BaseException:
        if reserved_create:
            store.release_guest_session_create(gkey)
        raise
    if owner:
        get_cloud_store().sync_chat_sessions(store.path)
    return sess | {"quota": _quota_payload(request, role=role, session_id=sess["session_id"], guest_key=(gkey or None))}


@app.get("/api/sessions/{session_id}")
def get_chat_session_api(session_id: str, request: Request, response: Response):
    role, owner = _resolve_request_identity(request, None)
    gkey = _guest_key(request, response, issue_cookie=True) if role == "public" else None
    sess = _chat_store().get_session(session_id, owner=owner, guest_key=gkey)
    if sess is None:
        raise HTTPException(404, "Không tìm thấy phiên trò chuyện")
    return sess | {"quota": _quota_payload(request, role=role, session_id=session_id, guest_key=gkey)}


@app.patch("/api/sessions/{session_id}")
def update_chat_session_api(session_id: str, req: SessionUpdateRequest, request: Request):
    store = _chat_store()
    role, owner = _resolve_request_identity(request, None)
    gkey = _guest_key(request, None, issue_cookie=False) if role == "public" else None
    fields = getattr(req, "model_fields_set", set())
    kwargs: dict = {}
    if "title" in fields:
        kwargs["title"] = req.title
    if "selected_doc_ids" in fields:
        kwargs["selected_doc_ids"] = req.selected_doc_ids
    try:
        sess = store.update_session(session_id, owner=owner, guest_key=gkey, **kwargs)
    except KeyError as exc:
        raise HTTPException(404, "Không tìm thấy phiên trò chuyện") from exc
    if owner:
        get_cloud_store().sync_chat_sessions(store.path)
    return sess


@app.delete("/api/sessions/{session_id}")
def delete_chat_session_api(session_id: str, request: Request):
    store = _chat_store()
    role, owner = _resolve_request_identity(request, None)
    gkey = _guest_key(request, None, issue_cookie=False) if role == "public" else None
    if not store.delete_session(session_id, owner=owner, guest_key=gkey):
        raise HTTPException(404, "Không tìm thấy phiên trò chuyện")
    get_session_manager().remove(session_id)
    if owner:
        get_cloud_store().sync_chat_sessions(store.path)
    return {"deleted": session_id}


# --- HỎI ĐÁP VÀ TRỢ LÝ ẢO (CHATBOT & RAG) ---

class AskRequest(BaseModel):
    question: str
    doc_ids: list[str] | None = None     # nguồn đang chọn; None = cả kho
    use_llm: bool = False
    session_id: str | None = None
    user_role: str = "public"
    file_code: str | None = None
    year: str | None = None
    usage_mode: str | None = None


def _llm() -> LocalLLM:
    with _state_lock:
        if "llm" not in state:
            state["llm"] = LocalLLM()
        return state["llm"]


@app.get("/api/ask")
def ask(q: str, request: Request = None):
    if not q.strip():
        raise HTTPException(400, "Câu hỏi rỗng")
    req = AskRequest(question=q)
    return ask_post(req, request=request)


@app.post("/api/ask")
def ask_post(req: AskRequest, request: Request = None, response: Response = None):
    """Hỏi đáp đa vòng có nhớ ngữ cảnh phiên và lưu lịch sử phiên chat bền vững."""
    q = req.question.strip()[:500]
    if not q:
        raise HTTPException(400, "Câu hỏi rỗng")
    effective_role, owner = _resolve_request_identity(request, req.user_role)
    generator = None
    if req.use_llm:
        llm = _llm()
        if llm.provider == "openrouter":
            if not llm.has_api_key:
                raise HTTPException(503, "Chưa cấu hình OPENROUTER_API_KEY. Hãy bấm «Cấu hình API» để nhập khóa OpenRouter.")
        elif not llm.is_downloaded():
            raise HTTPException(503, f"Chưa tải mô hình {llm.model_id}")
        generator = llm

    chat_store = _chat_store()
    gkey = _guest_key(request, response, issue_cookie=True) if effective_role == "public" else ""
    persisted = (
        chat_store.get_session(req.session_id, owner=owner, guest_key=(gkey if owner is None else None))
        if req.session_id
        else None
    )
    reserved_turn_sid: str | None = None
    reserved_create_key: str | None = None
    if effective_role == "public":
        if persisted is not None:
            if not chat_store.reserve_guest_turn(persisted["session_id"], GUEST_MAX_TURNS_PER_SESSION):
                raise HTTPException(
                    403,
                    f"Khách chưa đăng nhập chỉ được hỏi tối đa {GUEST_MAX_TURNS_PER_SESSION} câu trong mỗi phiên. "
                    "Vui lòng bấm 'Đăng nhập' để chat không giới hạn.",
                )
            reserved_turn_sid = persisted["session_id"]
        else:
            if not chat_store.reserve_guest_session_create(gkey, GUEST_MAX_SESSION_CREATES):
                raise HTTPException(
                    403,
                    f"Khách chưa đăng nhập chỉ được tạo tối đa {GUEST_MAX_SESSION_CREATES} phiên mới. "
                    "Vui lòng bấm 'Đăng nhập' để sử dụng không giới hạn.",
                )
            reserved_create_key = gkey

    try:
        if persisted is not None:
            session = get_session_manager().hydrate(
                persisted["session_id"],
                active_doc_id=persisted.get("active_doc_id"),
                active_file_code=persisted.get("active_file_code"),
                messages=persisted.get("messages"),
                discovery_state=persisted.get("discovery_state"),
            )
        else:
            # Không tái sử dụng session_id cũ hoặc của tài khoản khác; cấp mã phiên cô lập mới
            session = get_session_manager().get_or_create(None)

        out = handle_archive_query(
            q,
            session=session,
            assistant=_assistant(),
            archive_mgr=_archive_mgr(),
            generator=generator,
            doc_ids=req.doc_ids,
            user_role=effective_role,
            file_code=req.file_code,
            year=req.year,
            usage_mode=req.usage_mode,
        )
        for c in out.get("citations", []):
            if not c.get("label"):
                c["label"] = _assistant().doc_label(c.get("doc_id", ""))

        append_kwargs: dict = {
            "active_doc_id": session.active_doc_id,
            "active_file_code": session.active_file_code,
            "discovery_state": getattr(session, "discovery_state", None),
            "release_guest_turn_sid": reserved_turn_sid,
            "commit_guest_create_key": reserved_create_key,
            "owner": owner,
            "guest_key": (gkey if owner is None else None),
        }
        if "doc_ids" in getattr(req, "model_fields_set", set()):
            append_kwargs["selected_doc_ids"] = req.doc_ids
        sess_summary = chat_store.append_turn(session.session_id, q, out, **append_kwargs)
        reserved_turn_sid = None
        reserved_create_key = None
    except BaseException:
        if reserved_turn_sid:
            chat_store.release_guest_turn(reserved_turn_sid)
        if reserved_create_key:
            chat_store.release_guest_session_create(reserved_create_key)
        raise

    if owner:
        get_cloud_store().sync_chat_sessions(chat_store.path)
    out["session_id"] = sess_summary["session_id"]
    out["session"] = sess_summary
    out["quota"] = _quota_payload(
        request,
        role=effective_role,
        session_id=sess_summary["session_id"],
        guest_key=(gkey or None),
    )
    return out


@app.get("/api/docs/{doc_id}/summary")
def doc_summary_api(
    doc_id: str,
    use_llm: bool = False,
    cached_only: bool = False,
    refresh: bool = False,
    request: Request = None,
):
    """Tóm tắt có trích dẫn của một văn bản (src.summarize); lưu cache tách theo chế độ LLM/extractive."""
    from src.summarize import SUMMARY_DIR, cache_path, summarize_doc

    a = _assistant()
    if doc_id not in a.cards:
        raise HTTPException(404, "Không có văn bản này")
    role = _resolve_request_role(request, None)
    if not _archive_mgr().can_access_doc(doc_id, user_role=role):
        raise HTTPException(403, "Bạn không có quyền truy cập văn bản thuộc chế độ hạn chế/nội bộ.")
    if cached_only:
        import json

        expected_kind = "llm" if use_llm else "extractive"
        expected_model = _llm().model_id if use_llm else None
        safe_id = re.sub(r"[^A-Za-z0-9_.\-]+", "_", doc_id).strip("._") or "doc"
        s = None
        for candidate, check_kind in (
            (cache_path(doc_id, use_llm=use_llm), False),
            (SUMMARY_DIR / f"{safe_id}.json", True),
        ):
            if candidate.exists():
                try:
                    with open(candidate, encoding="utf-8") as f:
                        loaded = json.load(f)
                    if not isinstance(loaded, dict):
                        continue
                    if check_kind and loaded.get("kind") != expected_kind:
                        continue
                    if use_llm and (
                        loaded.get("kind") != "llm"
                        or (loaded.get("meta") or {}).get("model") != expected_model
                    ):
                        continue
                    s = loaded
                    break
                except (OSError, json.JSONDecodeError):
                    pass
        if s is None:
            return {"doc_id": doc_id, "kind": "none", "points": [], "citations": [], "meta": {}}
    else:
        generator = None
        if use_llm:
            llm = _llm()
            if llm.provider == "openrouter":
                if not llm.has_api_key:
                    raise HTTPException(503, "Chưa cấu hình OPENROUTER_API_KEY. Hãy bấm «Cấu hình API» để nhập khóa OpenRouter.")
            elif not llm.is_downloaded():
                raise HTTPException(503, f"Chưa tải mô hình {llm.model_id}")
            generator = llm
        s = summarize_doc(a, doc_id, generator, use_cache=not refresh)
    for c in s.get("citations", []):
        c["label"] = a.doc_label(c["doc_id"])
    return s


class LLMConfigRequest(BaseModel):
    api_key: str | None = None
    model: str | None = None
    provider: str | None = None


@app.get("/api/llm/status")
def llm_status():
    return _llm().status()


@app.get("/api/llm/config")
def llm_config_get():
    return _llm().status()


@app.post("/api/llm/config")
def llm_config_post(req: LLMConfigRequest, request: Request):
    _require_auth(request, ("admin",))
    llm = _llm()
    try:
        return llm.configure(api_key=req.api_key, model=req.model, provider=req.provider, persist=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/llm/load")
def llm_load(request: Request):
    """Nạp mô hình cục bộ trước hoặc kiểm tra trạng thái OpenRouter API."""
    _require_auth(request, ("admin",))
    llm = _llm()
    if llm.provider == "openrouter":
        if not llm.has_api_key:
            raise HTTPException(503, "Chưa cấu hình OPENROUTER_API_KEY.")
        return llm.status()
    if not llm.is_downloaded():
        raise HTTPException(503, f"Chưa tải mô hình {llm.model_id}")
    with llm._lock:
        if llm.model is None:
            llm.load()
    return llm.status()


class OCRConfigRequest(BaseModel):
    engine: str | None = None
    google_vision_api_key: str | None = None
    clear_api_key: bool = False


@app.get("/api/ocr/status")
def ocr_status():
    return ocr_engine_status()


@app.post("/api/ocr/config")
def ocr_config_post(req: OCRConfigRequest, request: Request):
    _require_auth(request, ("admin",))
    try:
        return configure_ocr_engine(
            engine=req.engine,
            api_key=req.google_vision_api_key,
            clear_api_key=req.clear_api_key,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


def suggestions(doc_id: str) -> list[str]:
    """Câu hỏi gợi ý dựng từ thẻ thông tin và hồ sơ."""
    a = _assistant()
    card = a.cards[doc_id]
    label = a.doc_label(doc_id)
    out = [f"Tóm tắt {label}"]
    if card.value("signer"):
        out.append(f"Ai ký {label}?")
    if card.value("recipients"):
        out.append(f"{label} gửi tới những nơi nào?")
    out.append("Văn bản này thuộc hồ sơ lưu trữ nào?")
    return out


def _highlight_rects(page: pymupdf.Page, doc_id: str, page_no: int, source: str, cited: str) -> list:
    """Vùng cần tô sáng cho đoạn trích: tìm từng cụm 5 âm tiết trên lớp chữ, hoặc dùng bbox dòng OCR."""
    if source == "tesseract":
        rec = load_cached(doc_id, page_no, OCR_DIR)
        if rec is None:
            return []
        key = lambda s: re.sub(r"\W+", "", remove_diacritics(normalize_for_eval(s)).lower())
        target = key(cited)
        img_shape = rec.get("image_shape")
        scale = (
            (page.rect.width / img_shape[1])
            if (isinstance(img_shape, list) and len(img_shape) >= 2 and img_shape[1])
            else (72 / OCR_DPI)
        )
        return [
            pymupdf.Rect(*(v * scale for v in line["bbox"]))
            for line in rec["lines"]
            if len(key(line["text"])) >= 6 and key(line["text"]) in target
        ]
    words = cited.split()
    frags = [" ".join(words[i:i + 5]) for i in range(0, len(words), 5)]
    hits = [page.search_for(f) for f in frags if len(f) >= 6]
    return _contiguous_chain([h for h in hits if h])


def _contiguous_chain(hits: list[list]) -> list:
    if not hits:
        return []

    def with_wrap(r, cands):
        return [r] + [o for o in cands if o is not r and 0 < o.y0 - r.y0 <= 1.6 * max(r.height, 8)]

    best, best_cost = [], float("inf")
    for start in hits[0]:
        chain, cost, prev = with_wrap(start, hits[0]), 0.0, start
        for cands in hits[1:]:
            nxt = min(cands, key=lambda r: abs(r.y0 - prev.y0) * 4 + abs(r.x0 - prev.x1) * 0.2)
            d = abs(nxt.y0 - prev.y0)
            if d > 3 * max(prev.height, 8):
                cost += 50
                continue
            part = with_wrap(nxt, cands)
            chain.extend(part)
            cost += d
            prev = part[-1]
        if cost < best_cost:
            best, best_cost = chain, cost
    return best


def _local_fallback_pdf(doc_id: str) -> Path | None:
    if not _SAFE_DOC_ID.match(doc_id) or ".." in doc_id:
        return None
    raw_dir = os.environ.get("LOCAL_RAW_FALLBACK_DIR", "").strip()
    if not raw_dir:
        return None
    try:
        root = Path(raw_dir).resolve()
        candidate = (root / f"{doc_id}.pdf").resolve()
    except OSError:
        return None
    if candidate.is_relative_to(root) and candidate.is_file():
        return candidate
    return None


@lru_cache(maxsize=6)
def render_png(doc_id: str, page_no: int, start: int, end: int) -> bytes:
    a = _assistant()
    page_rec = a.pages.get((doc_id, page_no))
    if page_rec is None:
        raise HTTPException(404, "Không có trang này")
    path = state.get("paths", {}).get(doc_id)
    if path is None or not path.exists():
        fetched = get_cloud_store().ensure_raw_pdf(doc_id, RAW_DIR) or _local_fallback_pdf(doc_id)
        if fetched is not None:
            with _state_lock:
                state.setdefault("paths", {})[doc_id] = fetched
            path = fetched
    if path is None or not path.exists():
        raise HTTPException(404, "Không có trang này")
    with pymupdf.open(path) as doc:
        page = doc[page_no - 1]
        if end > start:
            for r in _highlight_rects(page, doc_id, page_no, page_rec["source"], page_rec["text"][start:end]):
                page.add_highlight_annot(r)
        png_bytes = page.get_pixmap(dpi=VIEW_DPI, alpha=False).tobytes("png")
    _release_memory()
    return png_bytes


@app.get("/api/page/{doc_id}/{page_no}.png")
def page_image(doc_id: str, page_no: int, start: int = 0, end: int = 0, request: Request = None):
    a = _assistant()
    if (doc_id, page_no) not in a.pages:
        raise HTTPException(404, "Không có trang này")
    role = _resolve_request_role(request, None)
    if not _archive_mgr().can_access_doc(doc_id, user_role=role):
        raise HTTPException(403, "Bạn không có quyền xem trang của văn bản thuộc chế độ hạn chế/nội bộ.")
    s = max(0, int(start))
    e = max(0, int(end))
    if e <= s:
        s, e = 0, 0
    return Response(
        render_png(doc_id, page_no, s, e),
        media_type="image/png",
        headers={"Cache-Control": "private, no-cache, must-revalidate"},
    )


@app.get("/api/docs/{doc_id}/pdf")
@app.get("/api/pdf/{doc_id}")
def doc_pdf(doc_id: str, request: Request = None):
    """Mở hoặc xem trực tiếp tệp PDF gốc của văn bản lưu trữ (chặn Path Traversal)."""
    if not _SAFE_DOC_ID.match(doc_id) or ".." in doc_id:
        raise HTTPException(400, "Mã văn bản không hợp lệ")
    role = _resolve_request_role(request, None)
    if not _archive_mgr().can_access_doc(doc_id, user_role=role):
        raise HTTPException(403, "Bạn không có quyền truy cập tệp PDF của văn bản thuộc chế độ hạn chế/nội bộ.")
    with _state_lock:
        path = state.get("paths", {}).get(doc_id)
    if path is None or not path.exists():
        raw_root = RAW_DIR.resolve()
        candidate = (raw_root / f"{doc_id}.pdf").resolve()
        if candidate.is_relative_to(raw_root) and candidate.exists():
            path = candidate
        else:
            fetched = get_cloud_store().ensure_raw_pdf(doc_id, RAW_DIR) or _local_fallback_pdf(doc_id)
            if fetched is None or not fetched.exists():
                raise HTTPException(404, "Không tìm thấy tệp PDF của văn bản này trong kho nguồn")
            with _state_lock:
                state.setdefault("paths", {})[doc_id] = fetched
            path = fetched
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=path.name,
        headers={"Content-Disposition": f'inline; filename="{path.name}"'},
    )


def _register_uploaded_doc(doc_id: str, pages: list[dict], meta: dict, raw_name: str, request: Request | None = None) -> dict:
    with _state_lock:
        state.setdefault("paths", {})[doc_id] = uploads.upload_folder(doc_id, UPLOAD_DIR) / uploads.PDF_NAME
        state.setdefault("meta", {})[doc_id] = meta | {"group": "upload", "split": "upload"}
        _assistant().add_document(pages)
        _archive_mgr().ensure_upload_doc(doc_id, raw_name)
        render_png.cache_clear()
        return get_doc(doc_id, request=request)


@app.post("/api/upload")
async def upload(request: Request):
    """Nhận một PDF, OCR trang scan, lấy chữ, trích thẻ và nạp vào hồ sơ tiếp nhận số hóa."""
    _require_auth(request, ("admin", "internal"))
    content_length = request.headers.get("content-length")
    if content_length and content_length.isdigit() and int(content_length) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, "Tệp quá lớn (tối đa 30 MB)")
    chunks: list[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total_bytes += len(chunk)
        if total_bytes > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Tệp quá lớn (tối đa 30 MB)")
        chunks.append(chunk)
    body = b"".join(chunks)
    if not body.startswith(b"%PDF"):
        raise HTTPException(400, "Tệp không phải PDF")
    raw_name = Path(unquote(request.headers.get("x-filename", "tai_len.pdf")).replace("\\", "/")).name or "tai_len.pdf"
    try:
        doc_id, pages, meta = await run_in_threadpool(uploads.save_upload, body, raw_name, UPLOAD_DIR, OCR_DIR)
        doc_out = await run_in_threadpool(_register_uploaded_doc, doc_id, pages, meta, raw_name, request)
        get_cloud_store().sync_upload(doc_id, UPLOAD_DIR, OCR_DIR)
        get_cloud_store().sync_archive_structure(_archive_mgr().structure_path)
        _release_memory()
        return doc_out
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, f"Không đọc được PDF: {e}") from e


@app.get("/api/uploads")
def list_uploaded(request: Request = None):
    role = _resolve_request_role(request, None)
    mgr = _archive_mgr()
    with _state_lock:
        return [
            m
            for doc_id, m in state.get("meta", {}).items()
            if m.get("group") == "upload" and mgr.can_access_doc(doc_id, user_role=role)
        ]


@app.delete("/api/uploads/{doc_id}")
def delete_uploaded(doc_id: str, request: Request):
    _require_auth(request, ("admin", "internal"))
    from src.summarize import SUMMARY_DIR, cache_path

    with _state_lock:
        if state.get("meta", {}).get(doc_id, {}).get("group") != "upload":
            raise HTTPException(404, "Không có tệp tải lên này (văn bản của kho chính không xóa qua web)")
        _assistant().remove_document(doc_id)
        _archive_mgr().remove_upload_doc(doc_id)
        state.get("paths", {}).pop(doc_id, None)
        state.get("meta", {}).pop(doc_id, None)
        render_png.cache_clear()
    uploads.delete_upload(doc_id, UPLOAD_DIR, OCR_DIR)
    get_cloud_store().delete_remote_upload(doc_id)
    get_cloud_store().sync_archive_structure(_archive_mgr().structure_path)
    for p in (cache_path(doc_id, False), cache_path(doc_id, True), SUMMARY_DIR / f"{doc_id}.json"):
        if p.exists():
            try:
                p.unlink()
            except OSError:
                pass
    _release_memory()
    return {"deleted": doc_id}
