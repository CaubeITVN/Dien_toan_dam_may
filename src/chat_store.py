"""Lưu trữ bền vững các phiên trò chuyện (Chat Sessions) ra tệp JSON nguyên tử."""
from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import tempfile
import threading
from typing import Any
import uuid

from src.config import DATA_DIR

CHAT_SESSIONS_FILENAME = "chat_sessions.json"
DEFAULT_SESSION_TITLE = "Cuộc trò chuyện mới"
GUEST_MAX_TURNS_PER_SESSION = 3
GUEST_MAX_SESSION_CREATES = 5
_SAFE_SESSION_ID = re.compile(r"^[A-Za-z0-9_\-]{3,80}$")
_UNSET = object()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _auto_title(question: str) -> str:
    cleaned = re.sub(r"\s+", " ", (question or "")).strip()
    if not cleaned:
        return DEFAULT_SESSION_TITLE
    if len(cleaned) <= 56:
        return cleaned
    return cleaned[:55].rstrip() + "…"


def _compact_answer(answer: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(answer, dict):
        return {"status": "refused", "kind": "text", "text": "", "citations": []}
    out: dict[str, Any] = {}
    for key in ("status", "kind", "text", "reason", "citations", "warnings", "suggestions", "meta", "open_viewer"):
        if key in answer and answer[key] is not None:
            out[key] = copy.deepcopy(answer[key])
    retrieved = answer.get("retrieved")
    if isinstance(retrieved, list):
        compact_ret = []
        for item in retrieved[:6]:
            if not isinstance(item, dict):
                continue
            rec = dict(item)
            if isinstance(rec.get("text"), str) and len(rec["text"]) > 240:
                rec["text"] = rec["text"][:239] + "…"
            compact_ret.append(rec)
        out["retrieved"] = compact_ret
    return out


class ChatSessionStore:
    """Quản lý phiên chat tách biệt theo từng tài khoản; phiên của khách chỉ giữ tạm trong RAM."""

    def __init__(self, path: Path | None = None, max_sessions: int = 100, max_messages: int = 60):
        self._lock = threading.RLock()
        self.path = Path(path) if path is not None else (DATA_DIR / CHAT_SESSIONS_FILENAME)
        self.max_sessions = max(1, int(max_sessions))
        self.max_messages = max(2, int(max_messages))
        self._sessions: dict[str, dict[str, Any]] = {}
        self._ephemeral_sessions: dict[str, dict[str, Any]] = {}
        self._guest_usage: dict[str, dict[str, Any]] = {}
        self._inflight_turns: dict[str, int] = {}
        self._inflight_creates: dict[str, int] = {}
        self.reload()

    @staticmethod
    def _normalize_owner(owner: str | None) -> str:
        return owner.strip() if isinstance(owner, str) and owner.strip() else ""

    def _prune_ephemeral_unlocked(self) -> None:
        if len(self._ephemeral_sessions) <= 200:
            return
        ordered = sorted(
            self._ephemeral_sessions.values(),
            key=lambda s: (str(s.get("updated_at") or ""), str(s.get("created_at") or ""), str(s.get("session_id") or "")),
            reverse=True,
        )
        self._ephemeral_sessions = {s["session_id"]: s for s in ordered[:200]}

    def count_persisted_sessions(self) -> int:
        with self._lock:
            return len(self._sessions)

    def reload(self) -> None:
        with self._lock:
            self._sessions = {}
            self._guest_usage = {}
            if not self.path.is_file():
                return
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return
            if not isinstance(raw, dict):
                return
            raw_sessions = raw.get("sessions", raw) if isinstance(raw.get("sessions", raw), dict) else {}
            for sid, item in raw_sessions.items():
                if not isinstance(sid, str) or not _SAFE_SESSION_ID.match(sid) or not isinstance(item, dict):
                    continue
                owner = self._normalize_owner(item.get("owner"))
                if not owner:
                    # Bỏ qua mọi phiên không gắn chủ sở hữu (hoặc dữ liệu khách cũ) để tránh rò rỉ
                    continue
                sess = dict(item)
                sess["session_id"] = sid
                sess["owner"] = owner
                sess["ephemeral"] = False
                sess.setdefault("title", DEFAULT_SESSION_TITLE)
                sess.setdefault("created_at", _utc_now_iso())
                sess.setdefault("updated_at", sess["created_at"])
                msgs = sess.get("messages")
                sess["messages"] = list(msgs[-self.max_messages:]) if isinstance(msgs, list) else []
                self._sessions[sid] = sess
            raw_guest = raw.get("guest_usage")
            if isinstance(raw_guest, dict):
                for gkey, gval in raw_guest.items():
                    if not isinstance(gkey, str) or not gkey or not isinstance(gval, dict):
                        continue
                    self._guest_usage[gkey] = {
                        "created_sessions": max(0, int(gval.get("created_sessions", 0) or 0)),
                        "updated_at": str(gval.get("updated_at") or _utc_now_iso()),
                    }

    def _save_unlocked(self) -> None:
        if len(self._sessions) > self.max_sessions:
            ordered = sorted(
                self._sessions.values(),
                key=lambda s: (str(s.get("updated_at") or ""), str(s.get("created_at") or ""), str(s.get("session_id") or "")),
                reverse=True,
            )
            self._sessions = {s["session_id"]: s for s in ordered[:self.max_sessions]}

        if len(self._guest_usage) > 500:
            ordered_g = sorted(
                self._guest_usage.items(),
                key=lambda kv: str(kv[1].get("updated_at") or ""),
                reverse=True,
            )
            self._guest_usage = dict(ordered_g[:500])

        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "sessions": self._sessions, "guest_usage": self._guest_usage}
        fd, tmp_name = tempfile.mkstemp(prefix=".chat_sessions.", suffix=".tmp", dir=str(self.path.parent))
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            os.replace(tmp_path, self.path)
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _summary(sess: dict[str, Any]) -> dict[str, Any]:
        msgs = sess.get("messages") or []
        preview = ""
        for m in reversed(msgs):
            if not isinstance(m, dict):
                continue
            txt = ""
            if m.get("role") == "user":
                txt = str(m.get("text") or "")
            elif isinstance(m.get("answer"), dict):
                txt = str(m["answer"].get("text") or "")
            else:
                txt = str(m.get("text") or "")
            txt = re.sub(r"\s+", " ", txt).strip()
            if txt:
                preview = txt[:89] + ("…" if len(txt) > 90 else "")
                break
        sel = sess.get("selected_doc_ids")
        user_turns = sum(1 for m in msgs if isinstance(m, dict) and m.get("role") == "user")
        return {
            "session_id": sess["session_id"],
            "title": sess.get("title") or DEFAULT_SESSION_TITLE,
            "created_at": sess.get("created_at") or "",
            "updated_at": sess.get("updated_at") or "",
            "message_count": len(msgs),
            "user_turn_count": user_turns,
            "preview": preview,
            "selected_doc_ids": list(sel) if isinstance(sel, list) else None,
            "ephemeral": bool(sess.get("ephemeral", False)),
        }

    def list_sessions(self, *, owner: str | None = None) -> list[dict[str, Any]]:
        own = self._normalize_owner(owner)
        if not own:
            return []
        with self._lock:
            items = sorted(
                (s for s in self._sessions.values() if s.get("owner") == own),
                key=lambda s: (str(s.get("updated_at") or ""), str(s.get("created_at") or ""), str(s.get("session_id") or "")),
                reverse=True,
            )
            return [self._summary(s) for s in items]

    def get_session(
        self,
        session_id: str,
        *,
        owner: str | None = None,
        guest_key: str | None = None,
    ) -> dict[str, Any] | None:
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            return None
        own = self._normalize_owner(owner)
        gk = (guest_key or "").strip()
        with self._lock:
            if own:
                sess = self._sessions.get(sid)
                if sess is None or sess.get("owner") != own:
                    return None
                return copy.deepcopy(sess)
            sess = self._ephemeral_sessions.get(sid)
            if sess is None or not gk or sess.get("guest_key") != gk:
                return None
            return copy.deepcopy(sess)

    def create_session(
        self,
        *,
        title: str | None = None,
        selected_doc_ids: list[str] | None = None,
        session_id: str | None = None,
        owner: str | None = None,
        guest_key: str | None = None,
    ) -> dict[str, Any]:
        own = self._normalize_owner(owner)
        gk = (guest_key or "").strip()
        with self._lock:
            sid = (session_id or "").strip()
            if not _SAFE_SESSION_ID.match(sid):
                sid = f"chat_{uuid.uuid4().hex[:8]}"
            now = _utc_now_iso()
            clean_title = re.sub(r"\s+", " ", (title or "")).strip()[:120] or DEFAULT_SESSION_TITLE
            sel = [str(d) for d in selected_doc_ids if str(d).strip()] if isinstance(selected_doc_ids, list) else None
            if own:
                existing = self._sessions.get(sid)
                if existing is not None:
                    if existing.get("owner") == own:
                        return copy.deepcopy(existing)
                    sid = f"chat_{uuid.uuid4().hex[:8]}"
                elif sid in self._ephemeral_sessions:
                    sid = f"chat_{uuid.uuid4().hex[:8]}"
                sess = {
                    "session_id": sid,
                    "owner": own,
                    "ephemeral": False,
                    "title": clean_title,
                    "created_at": now,
                    "updated_at": now,
                    "selected_doc_ids": sel,
                    "active_doc_id": None,
                    "active_file_code": None,
                    "discovery_state": {},
                    "messages": [],
                }
                self._sessions[sid] = sess
                self._save_unlocked()
                return copy.deepcopy(sess)

            # Khách chưa đăng nhập -> chỉ giữ tạm trong RAM theo guest_key, không lưu đĩa
            eff_gk = gk or "anon"
            existing_eph = self._ephemeral_sessions.get(sid)
            if existing_eph is not None:
                if gk and existing_eph.get("guest_key") == gk:
                    return copy.deepcopy(existing_eph)
                sid = f"chat_{uuid.uuid4().hex[:8]}"
            elif sid in self._sessions:
                sid = f"chat_{uuid.uuid4().hex[:8]}"
            sess = {
                "session_id": sid,
                "owner": None,
                "guest_key": eff_gk,
                "ephemeral": True,
                "title": clean_title,
                "created_at": now,
                "updated_at": now,
                "selected_doc_ids": sel,
                "active_doc_id": None,
                "active_file_code": None,
                "discovery_state": {},
                "messages": [],
            }
            self._ephemeral_sessions[sid] = sess
            self._prune_ephemeral_unlocked()
            return copy.deepcopy(sess)

    def update_session(
        self,
        session_id: str,
        *,
        title: str | None = None,
        selected_doc_ids: list[str] | None | object = _UNSET,
        owner: str | None = None,
        guest_key: str | None = None,
    ) -> dict[str, Any]:
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            raise KeyError(session_id)
        own = self._normalize_owner(owner)
        gk = (guest_key or "").strip()
        with self._lock:
            if own:
                sess = self._sessions.get(sid)
                if sess is None or sess.get("owner") != own:
                    raise KeyError(session_id)
            else:
                sess = self._ephemeral_sessions.get(sid)
                if sess is None or not gk or sess.get("guest_key") != gk:
                    raise KeyError(session_id)
            if title is not None:
                clean_title = re.sub(r"\s+", " ", title).strip()[:120]
                if clean_title:
                    sess["title"] = clean_title
            if selected_doc_ids is not _UNSET:
                if selected_doc_ids is None:
                    sess["selected_doc_ids"] = None
                elif isinstance(selected_doc_ids, list):
                    sess["selected_doc_ids"] = [str(d) for d in selected_doc_ids if str(d).strip()]
            sess["updated_at"] = _utc_now_iso()
            if own:
                self._save_unlocked()
            return copy.deepcopy(sess)

    def append_turn(
        self,
        session_id: str,
        question: str,
        answer: dict[str, Any],
        *,
        selected_doc_ids: list[str] | None | object = _UNSET,
        active_doc_id: str | None = None,
        active_file_code: str | None = None,
        discovery_state: dict[str, Any] | None = None,
        release_guest_turn_sid: str | None = None,
        commit_guest_create_key: str | None = None,
        owner: str | None = None,
        guest_key: str | None = None,
    ) -> dict[str, Any]:
        own = self._normalize_owner(owner)
        gk = (guest_key or "").strip()
        with self._lock:
            sid = (session_id or "").strip()
            if not _SAFE_SESSION_ID.match(sid):
                sid = f"chat_{uuid.uuid4().hex[:8]}"
            now = _utc_now_iso()

            if own:
                sess = self._sessions.get(sid)
                if (sess is not None and sess.get("owner") != own) or sid in self._ephemeral_sessions:
                    sid = f"chat_{uuid.uuid4().hex[:8]}"
                    sess = None
                if sess is None:
                    sess = {
                        "session_id": sid,
                        "owner": own,
                        "ephemeral": False,
                        "title": DEFAULT_SESSION_TITLE,
                        "created_at": now,
                        "updated_at": now,
                        "selected_doc_ids": None,
                        "active_doc_id": None,
                        "active_file_code": None,
                        "discovery_state": {},
                        "messages": [],
                    }
                    self._sessions[sid] = sess
            else:
                eff_gk = gk or "anon"
                sess = self._ephemeral_sessions.get(sid)
                if (sess is not None and (not gk or sess.get("guest_key") != gk)) or sid in self._sessions:
                    sid = f"chat_{uuid.uuid4().hex[:8]}"
                    sess = None
                if sess is None:
                    sess = {
                        "session_id": sid,
                        "owner": None,
                        "guest_key": eff_gk,
                        "ephemeral": True,
                        "title": DEFAULT_SESSION_TITLE,
                        "created_at": now,
                        "updated_at": now,
                        "selected_doc_ids": None,
                        "active_doc_id": None,
                        "active_file_code": None,
                        "discovery_state": {},
                        "messages": [],
                    }
                    self._ephemeral_sessions[sid] = sess

            if (sess.get("title") or DEFAULT_SESSION_TITLE) == DEFAULT_SESSION_TITLE:
                sess["title"] = _auto_title(question)
            if selected_doc_ids is not _UNSET:
                if selected_doc_ids is None:
                    sess["selected_doc_ids"] = None
                elif isinstance(selected_doc_ids, list):
                    sess["selected_doc_ids"] = [str(d) for d in selected_doc_ids if str(d).strip()]
            if active_doc_id:
                sess["active_doc_id"] = active_doc_id
            if active_file_code:
                sess["active_file_code"] = active_file_code
            if isinstance(discovery_state, dict):
                sess["discovery_state"] = copy.deepcopy(discovery_state)

            msgs = sess.setdefault("messages", [])
            msgs.append({"role": "user", "text": question, "created_at": now})
            msgs.append({"role": "bot", "answer": _compact_answer(answer), "created_at": now})
            if len(msgs) > self.max_messages:
                sess["messages"] = msgs[-self.max_messages:]
            sess["updated_at"] = now
            if not own:
                self._prune_ephemeral_unlocked()
            if release_guest_turn_sid:
                cur_inf = self._inflight_turns.get(release_guest_turn_sid, 0)
                if cur_inf <= 1:
                    self._inflight_turns.pop(release_guest_turn_sid, None)
                else:
                    self._inflight_turns[release_guest_turn_sid] = cur_inf - 1
            if commit_guest_create_key:
                cur_cr_inf = self._inflight_creates.get(commit_guest_create_key, 0)
                if cur_cr_inf <= 1:
                    self._inflight_creates.pop(commit_guest_create_key, None)
                else:
                    self._inflight_creates[commit_guest_create_key] = cur_cr_inf - 1
                rec = self._guest_usage.get(commit_guest_create_key)
                cur = max(0, int(rec.get("created_sessions", 0) or 0)) if isinstance(rec, dict) else 0
                self._guest_usage[commit_guest_create_key] = {"created_sessions": cur + 1, "updated_at": now}
            if own or commit_guest_create_key:
                self._save_unlocked()
            return self._summary(sess)

    def session_exists(self, session_id: str | None) -> bool:
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            return False
        with self._lock:
            return sid in self._sessions or sid in self._ephemeral_sessions

    def count_user_turns(self, session_id: str | None) -> int:
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            return 0
        with self._lock:
            sess = self._ephemeral_sessions.get(sid) or self._sessions.get(sid)
            if sess is None:
                return 0
            return sum(1 for m in (sess.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user")

    def reserve_guest_turn(self, session_id: str | None, max_turns: int = GUEST_MAX_TURNS_PER_SESSION) -> bool:
        """Giữ chỗ nguyên tử cho 1 lượt hỏi của khách trên phiên tạm hiện có để chặn race condition."""
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            return False
        with self._lock:
            sess = self._ephemeral_sessions.get(sid)
            if sess is None:
                return False
            used = sum(1 for m in (sess.get("messages") or []) if isinstance(m, dict) and m.get("role") == "user")
            inflight = self._inflight_turns.get(sid, 0)
            if used + inflight >= max_turns:
                return False
            self._inflight_turns[sid] = inflight + 1
            return True

    def release_guest_turn(self, session_id: str | None) -> None:
        sid = (session_id or "").strip()
        if not sid:
            return
        with self._lock:
            cur = self._inflight_turns.get(sid, 0)
            if cur <= 1:
                self._inflight_turns.pop(sid, None)
            else:
                self._inflight_turns[sid] = cur - 1

    def get_guest_created_count(self, guest_key: str) -> int:
        if not guest_key:
            return 0
        with self._lock:
            rec = self._guest_usage.get(guest_key)
            return max(0, int(rec.get("created_sessions", 0) or 0)) if isinstance(rec, dict) else 0

    def reserve_guest_session_create(self, guest_key: str, max_creates: int = GUEST_MAX_SESSION_CREATES) -> bool:
        """Giữ chỗ nguyên tử cho 1 lượt tạo phiên mới của khách để chặn race condition."""
        if not guest_key:
            return False
        with self._lock:
            rec = self._guest_usage.get(guest_key)
            used = max(0, int(rec.get("created_sessions", 0) or 0)) if isinstance(rec, dict) else 0
            inflight = self._inflight_creates.get(guest_key, 0)
            if used + inflight >= max_creates:
                return False
            self._inflight_creates[guest_key] = inflight + 1
            return True

    def release_guest_session_create(self, guest_key: str) -> None:
        if not guest_key:
            return
        with self._lock:
            cur = self._inflight_creates.get(guest_key, 0)
            if cur <= 1:
                self._inflight_creates.pop(guest_key, None)
            else:
                self._inflight_creates[guest_key] = cur - 1

    def commit_guest_session_create(self, guest_key: str) -> int:
        if not guest_key:
            return 0
        with self._lock:
            cur_inf = self._inflight_creates.get(guest_key, 0)
            if cur_inf <= 1:
                self._inflight_creates.pop(guest_key, None)
            else:
                self._inflight_creates[guest_key] = cur_inf - 1
            rec = self._guest_usage.get(guest_key)
            cur = max(0, int(rec.get("created_sessions", 0) or 0)) if isinstance(rec, dict) else 0
            nxt = cur + 1
            self._guest_usage[guest_key] = {"created_sessions": nxt, "updated_at": _utc_now_iso()}
            self._save_unlocked()
            return nxt

    def increment_guest_created_count(self, guest_key: str) -> int:
        if not guest_key:
            return 0
        with self._lock:
            rec = self._guest_usage.get(guest_key)
            cur = max(0, int(rec.get("created_sessions", 0) or 0)) if isinstance(rec, dict) else 0
            nxt = cur + 1
            self._guest_usage[guest_key] = {"created_sessions": nxt, "updated_at": _utc_now_iso()}
            self._save_unlocked()
            return nxt

    def delete_session(
        self,
        session_id: str,
        *,
        owner: str | None = None,
        guest_key: str | None = None,
    ) -> bool:
        sid = (session_id or "").strip()
        if not _SAFE_SESSION_ID.match(sid):
            return False
        own = self._normalize_owner(owner)
        gk = (guest_key or "").strip()
        with self._lock:
            if own:
                sess = self._sessions.get(sid)
                if sess is None or sess.get("owner") != own:
                    return False
                self._sessions.pop(sid, None)
                self._save_unlocked()
                return True
            sess = self._ephemeral_sessions.get(sid)
            if sess is None or not gk or sess.get("guest_key") != gk:
                return False
            self._ephemeral_sessions.pop(sid, None)
            return True


_CHAT_STORE_LOCK = threading.Lock()
_chat_store: ChatSessionStore | None = None


def get_chat_store() -> ChatSessionStore:
    global _chat_store
    with _CHAT_STORE_LOCK:
        if _chat_store is None:
            _chat_store = ChatSessionStore()
        return _chat_store


def reset_chat_store(instance: ChatSessionStore | None = None) -> ChatSessionStore:
    global _chat_store
    with _CHAT_STORE_LOCK:
        _chat_store = instance if instance is not None else ChatSessionStore()
        return _chat_store
