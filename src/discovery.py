"""Tìm kiếm tài liệu từ câu hỏi mơ hồ, thu hẹp/điều chỉnh qua hội thoại và cổng từ chối có hướng dẫn."""
from __future__ import annotations

import copy
import re
from typing import Any

from src.retrieval import index_tokens
from src.text import normalize_text, remove_diacritics

DEFAULT_PAGE_SIZE = 5

_ORDINAL_WORDS = {
    "dau": 0,
    "dau tien": 0,
    "nhat": 0,
    "thu nhat": 0,
    "mot": 0,
    "hai": 1,
    "nhi": 1,
    "thu hai": 1,
    "ba": 2,
    "thu ba": 2,
    "tu": 3,
    "bon": 3,
    "thu tu": 3,
    "nam": 4,
    "thu nam": 4,
    "sau": 5,
    "thu sau": 5,
    "bay": 6,
    "thu bay": 6,
    "tam": 7,
    "thu tam": 7,
    "chin": 8,
    "thu chin": 8,
    "muoi": 9,
    "thu muoi": 9,
}

_ORDINAL_PREFIX_RE = re.compile(
    r"^\s*(?:toi chon|chon|lay|xem|mo)?\s*"
    r"(?:(?:cai|muc|van ban|tai lieu|ket qua|quyet dinh|cong van|bao cao|nghi dinh|thong tu|chi thi)\s+)?"
    r"(?:(?:thu|so)\s+)?(\d+|dau tien|thu nhat|thu hai|thu ba|thu tu|thu nam|thu sau|thu bay|thu tam|thu chin|thu muoi|dau|nhat|hai|nhi|ba|tu|bon|sau|bay|tam|chin|muoi)\b"
    r"(?:\s*(?:trong danh sach|do|nay|kia))?(?:[,:;.?\s]+(.*))?$"
)

_SOFT_CERTAINTY_RE = re.compile(r"\b(hinh nhu|co le|khoang|chac la|tam|khong chac|hinh nhu la)\b")
_CORRECTION_RE = re.compile(r"\b(nho nham|nham roi|khong phai|doi sang|sua lai|thuc ra|chu khong phai)\b")
_DONT_REMEMBER_RE = re.compile(r"\b(toi khong nho|khong nho|khong ro|quen mat|khong biet nua|khong chac)\b")
_AFFIRMATIVE_RE = re.compile(
    r"^(?:co|co a|vang|da co|da vang|u|uh|duoc|ok|oke|okay|dong y|tim di|mo giup toi|mo giup|mo di|mo pdf|mo xem|bo nam di|tim tat ca(?: cac nam)?|xem tat ca)\b"
)
_SHOW_MORE_RE = re.compile(r"\b(xem them|con nua khong|tiep theo|trang sau|cac van ban khac|nhung cai khac|hien them)\b")
_RELAX_YEAR_RE = re.compile(r"\b(bo nam|bo dieu kien nam|tat ca cac nam|moi nam|khong gioi han nam)\b")
_RETURN_LIST_RE = re.compile(r"\b(cho danh sach|hien danh sach|xem danh sach|liet ke lai|danh sach cac van ban)\b")

_DOC_TYPES = (
    ("quyết định", ("quyet dinh",)),
    ("nghị định", ("nghi dinh",)),
    ("thông tư", ("thong tu",)),
    ("công văn", ("cong van",)),
    ("báo cáo", ("bao cao",)),
    ("chỉ thị", ("chi thi",)),
    ("thông báo", ("thong bao",)),
    ("kế hoạch", ("ke hoach",)),
    ("tờ trình", ("to trinh",)),
)

_QUESTION_INTERROGATIVES = re.compile(
    r"\b(la gi|nhu the nao|the nao|bao nhieu|khi nao|o dau|tai sao|vi sao|ai ky|nguoi ky|co quan nao|noi nhan|gui cho ai|tom tat|tom luoc|khai quat|quy dinh gi|noi dung gi)\b"
)
_EXPLICIT_DISCOVERY_RE = re.compile(
    r"^(?:toi muon |hay |vui long |giup toi )?(?:doi chu de(?: sang)?|chuyen sang|tim chu de|tim|tra cuu|tim kiem|cho xem|co)\s+"
    r"(?:(?:cac |nhung )?(?:tai lieu|van ban)(?: ve)?\s+)?"
)
_EXPLICIT_NEW_TOPIC_RE = re.compile(
    r"^(?:toi muon |hay |vui long |giup toi )?(?:doi chu de(?: sang)?|chuyen sang chu de|tim chu de|(?:tim|tra cuu|tim kiem)\s+(?:tai lieu|van ban)\b)"
)
_EXPLICIT_DOC_FIND_RE = re.compile(
    r"^(?:toi muon |hay |vui long |giup toi )?(?:tim|tra cuu|tim kiem|cho xem|co)\s+(?:cac |nhung )?(?:tai lieu|van ban)\b"
)
_STOP_CONTENT = set(
    "tim kiem tra cuu tai lieu van ban ve cua cho trong voi cac nhung nay do kia "
    "giup toi muon hoi xem co khong la duoc ve van de chu de muc mo ban goc pdf "
    "gi nao ai bao nhieu dau sao the tai".split()
)


def _norm_ascii(text: str) -> str:
    return re.sub(r"\s+", " ", remove_diacritics(normalize_text(text or "")).lower()).strip()


def _norm_exact(text: str) -> str:
    return re.sub(r"\s+", " ", normalize_text(text or "").lower()).strip()


def _has_diacritics(text: str) -> bool:
    n = normalize_text(text or "")
    return remove_diacritics(n) != n


def _extract_year(text: str | None) -> str | None:
    if not text:
        return None
    m = re.search(r"\b(19\d{2}|20\d{2})\b", str(text))
    return m.group(1) if m else None


def default_discovery_state() -> dict[str, Any]:
    return {
        "origin": "discovery",
        "topic_query": None,
        "sub_queries": [],
        "clues": {},
        "candidate_doc_ids": [],
        "displayed_doc_ids": [],
        "page_offset": 0,
        "page_size": DEFAULT_PAGE_SIZE,
        "selected_doc_id": None,
        "pending_action": None,
        "last_question_dim": None,
        "dismissed_clues": [],
    }


def sanitize_discovery_state(raw: dict[str, Any] | None, allowed_ids: set[str]) -> dict[str, Any]:
    """Khôi phục trạng thái tra cứu từ phiên và kiểm tra lại quyền truy cập trên mọi mã văn bản."""
    st = default_discovery_state()
    if not isinstance(raw, dict):
        return st
    st["origin"] = "guided_refusal" if raw.get("origin") == "guided_refusal" else "discovery"
    if isinstance(raw.get("topic_query"), str) and raw["topic_query"].strip():
        st["topic_query"] = raw["topic_query"].strip()
    if isinstance(raw.get("sub_queries"), list):
        st["sub_queries"] = [str(s).strip() for s in raw["sub_queries"] if str(s).strip()][:8]
    if isinstance(raw.get("clues"), dict):
        for k in ("year", "doc_type", "issuer"):
            val = raw["clues"].get(k)
            if isinstance(val, dict) and val.get("value"):
                st["clues"][k] = {
                    "value": str(val["value"]),
                    "certainty": "soft" if val.get("certainty") == "soft" else "hard",
                }
    if isinstance(raw.get("candidate_doc_ids"), list):
        st["candidate_doc_ids"] = [d for d in raw["candidate_doc_ids"] if isinstance(d, str) and d in allowed_ids]
    if isinstance(raw.get("displayed_doc_ids"), list):
        st["displayed_doc_ids"] = [d for d in raw["displayed_doc_ids"] if isinstance(d, str) and d in allowed_ids]
    st["page_offset"] = max(0, int(raw.get("page_offset") or 0))
    st["page_size"] = max(1, min(10, int(raw.get("page_size") or DEFAULT_PAGE_SIZE)))
    sel = raw.get("selected_doc_id")
    if isinstance(sel, str) and sel in allowed_ids:
        st["selected_doc_id"] = sel
    pa = raw.get("pending_action")
    if isinstance(pa, dict) and pa.get("type"):
        pa_copy = copy.deepcopy(pa)
        pa_doc = pa_copy.get("doc_id")
        if pa_doc and pa_doc not in allowed_ids:
            pa_copy = None
        st["pending_action"] = pa_copy
    if isinstance(raw.get("last_question_dim"), str):
        st["last_question_dim"] = raw["last_question_dim"]
    if isinstance(raw.get("dismissed_clues"), list):
        st["dismissed_clues"] = [str(x) for x in raw["dismissed_clues"] if str(x).strip()]
    return st


def _doc_year(card: Any) -> str | None:
    if not card:
        return None
    for field_name in ("issue_date", "doc_number", "subject", "title"):
        yr = _extract_year(card.value(field_name))
        if yr:
            return yr
    return None


def _doc_type_norm(card: Any, label: str) -> str:
    raw = (card.value("doc_type") if card else None) or label or ""
    low = _norm_ascii(raw)
    for canonical, patterns in _DOC_TYPES:
        if any(p in low for p in patterns):
            return canonical
    return (raw.split("·")[0].strip().lower() if raw else "")


def _query_terms(query: str) -> list[str]:
    toks = index_tokens(query, strip_accents=True)
    out: list[str] = []
    for t in toks:
        if t in _STOP_CONTENT or len(t) < 2:
            continue
        if t not in out:
            out.append(t)
    return out


def _matches_phrase_or_all_terms(phrase: str, haystack: str, *, accented: bool = False) -> bool:
    if not phrase or not haystack:
        return False
    p_norm = _norm_exact(phrase) if accented else _norm_ascii(phrase)
    h_norm = _norm_exact(haystack) if accented else _norm_ascii(haystack)
    if p_norm in h_norm:
        return True
    toks = index_tokens(phrase, strip_accents=not accented)
    terms = [t for t in dict.fromkeys(toks) if remove_diacritics(t) not in _STOP_CONTENT and len(t) >= 2]
    if not terms:
        return False
    h_toks = set(index_tokens(haystack, strip_accents=not accented))
    return all(t in h_toks for t in terms)


def is_broad_discovery_query(raw_question: str, assistant: Any) -> bool:
    """Nhận diện truy vấn tìm tài liệu mở/mơ hồ (vd. 'sở giáo dục', 'tìm tài liệu về chuyển đổi số')."""
    from src.qa import _DOC_REF, _LIST_INTENT, _SUMMARY_INTENT, detect_field

    q = normalize_text(raw_question or "").strip()
    if not q or len(q) > 120:
        return False
    q_ascii = _norm_ascii(q)
    if _DOC_REF.search(q) or assistant.find_doc(q) is not None:
        return False
    if detect_field(q) is not None or _SUMMARY_INTENT.search(q_ascii):
        return False
    if _LIST_INTENT.search(q_ascii):
        return False
    if _QUESTION_INTERROGATIVES.search(q_ascii):
        return False
    if _EXPLICIT_DOC_FIND_RE.search(q_ascii) or _EXPLICIT_NEW_TOPIC_RE.search(q_ascii):
        return True
    if "?" in q and re.search(r"\b(gi|nao|sao|dau|ai)\b", q_ascii):
        return False
    words = q_ascii.split()
    terms = _query_terms(q)
    return 1 <= len(words) <= 6 and 1 <= len(terms) <= 5


def extract_topic_phrase(raw_question: str) -> str:
    """Rút cụm chủ đề sạch nếu người dùng mở đầu bằng 'đổi chủ đề sang ...' hoặc 'tìm tài liệu về ...'."""
    q = normalize_text(raw_question or "").strip(" .?!")
    cleaned = re.sub(
        r"^(?:tôi muốn |hãy |vui lòng |giúp tôi )?"
        r"(?:đổi chủ đề(?:\s+sang)?|chuyển sang(?:\s+chủ đề)?|tìm chủ đề|"
        r"(?:tìm|tra cứu|tìm kiếm|cho xem)\s+(?:các |những )?(?:tài liệu|văn bản)(?:\s+về)?)\s*",
        "",
        q,
        flags=re.IGNORECASE,
    ).strip(" .?!")
    return cleaned or q


def parse_ordinal_reference(raw_question: str, displayed_doc_ids: list[str]) -> tuple[int | None, str]:
    """Nhận diện tham chiếu thứ tự trong danh sách đang hiển thị ('cái thứ hai ai ký?', 'số 1')."""
    if not displayed_doc_ids:
        return None, ""
    q_ascii = _norm_ascii(raw_question)
    m = _ORDINAL_PREFIX_RE.match(q_ascii)
    if not m:
        return None, ""
    token = m.group(1).strip()
    if token.isdigit():
        idx = int(token) - 1
    else:
        idx = _ORDINAL_WORDS.get(token)
    if idx is None or idx < 0 or idx >= len(displayed_doc_ids):
        return None, ""

    # Lấy phần câu hỏi gốc (giữ nguyên dấu tiếng Việt) bằng cách tách sau từ khóa thứ tự
    raw_norm = normalize_text(raw_question).strip()
    raw_m = re.match(
        r"^\s*(?:tôi chọn|chọn|lấy|xem|mở)?\s*"
        r"(?:(?:cái|mục|văn bản|tài liệu|kết quả|quyết định|công văn|báo cáo|nghị định|thông tư|chỉ thị)\s+)?"
        r"(?:(?:thứ|số)\s+)?(?:[^\s,.;:?]+(?:\s+tiên|\s+nhất|\s+hai|\s+ba|\s+tư|\s+năm|\s+sáu|\s+bảy|\s+tám|\s+chín|\s+mười)?)"
        r"(?:\s*(?:trong danh sách|đó|này|kia))?(?:[,:;.?\s]+(.*))?$",
        raw_norm,
        re.IGNORECASE,
    )
    remainder = (raw_m.group(1) or "").strip() if raw_m else (m.group(2) or "").strip()
    return idx, remainder


def _extract_doc_type_clue(q_ascii: str) -> str | None:
    for canonical, patterns in _DOC_TYPES:
        for p in patterns:
            if re.search(rf"\b{re.escape(p)}\b", q_ascii):
                return canonical
    return None


def parse_refinement_or_correction(raw_question: str, state: dict[str, Any]) -> dict[str, Any] | None:
    """Phân tích lượt bồi đắp/sửa manh mối, xác nhận đề xuất hoặc trả lời 'không nhớ'."""
    q = normalize_text(raw_question or "").strip()
    q_ascii = _norm_ascii(q)
    has_topic = bool(state.get("topic_query"))
    has_pending = bool(state.get("pending_action"))
    has_list = bool(state.get("displayed_doc_ids"))

    if not q_ascii:
        return None

    if has_pending and _AFFIRMATIVE_RE.match(q_ascii) and len(q_ascii.split()) <= 7:
        return {"action": "confirm_pending"}

    if (has_topic or has_pending or has_list) and _DONT_REMEMBER_RE.search(q_ascii):
        return {"action": "dont_remember"}

    if has_topic and _RELAX_YEAR_RE.search(q_ascii):
        return {"action": "relax_year"}

    if has_topic and _SHOW_MORE_RE.search(q_ascii):
        return {"action": "show_more"}

    if has_topic and _RETURN_LIST_RE.search(q_ascii):
        return {"action": "show_list"}

    if not has_topic:
        return None

    if _EXPLICIT_NEW_TOPIC_RE.search(q_ascii) or _EXPLICIT_DOC_FIND_RE.search(q_ascii):
        return None

    is_correction = bool(_CORRECTION_RE.search(q_ascii))
    is_soft = bool(_SOFT_CERTAINTY_RE.search(q_ascii))
    yr = _extract_year(q_ascii)
    dtype = _extract_doc_type_clue(q_ascii)

    # Tránh bắt nhầm câu hỏi trực tiếp hoàn toàn mới (như "Ai ký Nghị định 385/2026/NĐ-CP?")
    if _QUESTION_INTERROGATIVES.search(q_ascii) and not (is_correction or is_soft or (len(q_ascii.split()) <= 6 and (yr or dtype))):
        return None

    # Loại bỏ phần cụm từ năm / sửa nhầm để xem còn từ khóa chủ đề phụ nào không
    cleaned = q_ascii
    for pat in (
        r"\b(hinh nhu|co le|khoang|chac la|tam|khong chac|nho nham|nham roi|khong phai|doi sang|sua lai|thuc ra|chu khong phai)\b",
        r"\b(nam|vao nam|tu nam|trong nam|chi lay|chi tim|chi xem|ve van de|ve|la)\b",
        r"\b(19\d{2}|20\d{2})\b",
    ):
        cleaned = re.sub(pat, " ", cleaned)
    if dtype:
        cleaned = re.sub(re.escape(remove_diacritics(dtype)), " ", cleaned)
    extra_terms = _query_terms(cleaned)

    if yr or dtype or is_correction or is_soft:
        raw_sub = ""
        if extra_terms and not is_correction:
            raw_sub = " ".join(extra_terms)
        return {
            "action": "refine",
            "year": yr,
            "year_certainty": "soft" if is_soft else ("hard" if yr else None),
            "doc_type": dtype,
            "is_correction": is_correction,
            "sub_query": raw_sub,
        }

    # Cụm bổ sung ngắn bắt đầu bằng "về ...", "chỉ ...", "liên quan ..." hoặc danh từ <= 6 từ
    if (
        re.match(r"^(?:ve|chi|lien quan|phan|mang|linh vuc|noi dung)\b", q_ascii)
        or (
            state.get("origin") != "guided_refusal"
            and 1 <= len(q_ascii.split()) <= 6
            and not _QUESTION_INTERROGATIVES.search(q_ascii)
        )
    ) and _query_terms(q):
        sub_txt = re.sub(r"^(?:về|chỉ|liên quan đến|liên quan|phần)\s+", "", q, flags=re.IGNORECASE).strip(" .?!")
        return {
            "action": "refine",
            "year": None,
            "year_certainty": None,
            "doc_type": None,
            "is_correction": False,
            "sub_query": sub_txt or q,
        }

    return None


def _doc_citation_with_meta(
    assistant: Any,
    archive_mgr: Any,
    doc_id: str,
    page_no: int,
    start: int,
    end: int,
    fallback_text: str = "",
) -> dict[str, Any]:
    page = assistant.pages.get((doc_id, page_no))
    if page and end > start:
        cite = assistant.citation(doc_id, page_no, start, end)
    elif page:
        snippet = page["text"][:220].strip()
        cite = {"doc_id": doc_id, "page_no": page_no, "start": 0, "end": len(snippet), "text": snippet}
    else:
        cite = {"doc_id": doc_id, "page_no": page_no, "start": 0, "end": 0, "text": fallback_text[:220]}
    cite["label"] = assistant.doc_label(doc_id)
    arch_info = archive_mgr.get_doc_archive_info(doc_id)
    cite["fond_name"] = arch_info.get("fond_name", "")
    cite["file_code"] = arch_info.get("file_code", "")
    cite["dossier_title"] = arch_info.get("dossier_title", "")
    cite["retention_period"] = arch_info.get("retention_period", "")
    return cite


def _evaluate_doc_match(
    doc_id: str,
    topic_query: str,
    sub_queries: list[str],
    chunk_hits_by_doc: dict[str, list[dict]],
    assistant: Any,
    archive_mgr: Any,
) -> dict[str, Any] | None:
    """Chấm điểm một văn bản dựa trên cả siêu dữ liệu và nội dung toàn văn trong phạm vi được phép."""
    card = assistant.cards.get(doc_id)
    pages = assistant.doc_pages.get(doc_id, [])
    label = assistant.doc_label(doc_id)
    arch_info = archive_mgr.get_doc_archive_info(doc_id)

    issuer = (card.value("issuer") if card else None) or ""
    subject = (card.value("subject") or card.value("title") if card else None) or ""
    rec_raw = (card.value("recipients") if card else None) or ""
    recipients = "; ".join(rec_raw) if isinstance(rec_raw, list) else str(rec_raw)
    signer = (card.value("signer") if card else None) or ""
    doc_num = (card.value("doc_number") if card else None) or ""
    dossier_title = arch_info.get("dossier_title") or ""
    fond_name = arch_info.get("fond_name") or ""
    yr = _doc_year(card)
    dtype = _doc_type_norm(card, label)

    issuer_raw = issuer
    rec_raw_s = recipients
    subj_raw = subject
    meta_raw = " ".join([label, doc_num, issuer, recipients, subject, signer, dossier_title, fond_name])
    full_pages_raw = [p.get("text") or "" for p in pages]
    full_text_raw = " ".join(full_pages_raw)
    combined_raw = meta_raw + " " + full_text_raw

    use_accent = _has_diacritics(topic_query)
    meta_a = _norm_ascii(meta_raw)
    topic_terms = _query_terms(topic_query)
    doc_chunks = chunk_hits_by_doc.get(doc_id, [])

    meta_hit = _matches_phrase_or_all_terms(topic_query, meta_raw, accented=use_accent)
    text_hit = _matches_phrase_or_all_terms(topic_query, full_text_raw, accented=use_accent)
    partial_meta_hits = sum(1 for t in topic_terms if t in meta_a)

    if not meta_hit and not text_hit:
        # Nếu câu hỏi có dấu, chỉ cho fallback chunk khi cụm không dấu không bị ghép nhầm rời rạc
        if use_accent:
            return None
        full_text_a = _norm_ascii(full_text_raw)
        partial_text_hits = sum(1 for t in topic_terms if t in full_text_a)
        if len(topic_terms) >= 2:
            if not (doc_chunks and max(partial_meta_hits, partial_text_hits) >= max(2, len(topic_terms) - 1)):
                return None
        elif not doc_chunks:
            return None

    # Mọi điều kiện chủ đề phụ (sub_queries) đều phải xuất hiện trong siêu dữ liệu hoặc nội dung văn bản
    sub_matched_count = 0
    sub_failed = None
    for sq in sub_queries:
        if _matches_phrase_or_all_terms(sq, combined_raw, accented=_has_diacritics(sq)):
            sub_matched_count += 1
        else:
            sub_failed = sq
            break

    # Tính điểm liên quan & lý do khớp có căn cứ
    score = 0.0
    reasons: list[str] = []
    if _matches_phrase_or_all_terms(topic_query, issuer_raw, accented=use_accent):
        score += 5.0
        reasons.append(f"Do {issuer.strip()} ban hành")
    if _matches_phrase_or_all_terms(topic_query, rec_raw_s, accented=use_accent):
        score += 4.0
        reasons.append("Gửi đến cơ quan được hỏi")
    if _matches_phrase_or_all_terms(topic_query, subj_raw, accented=use_accent):
        score += 4.5
        reasons.append("Trích yếu đề cập trực tiếp")

    # Tìm trang & đoạn trích tốt nhất từ kết quả truy hồi hoặc quét trang trực tiếp
    best_page_no = 1
    best_start = 0
    best_end = 0
    best_snippet = ""

    target_search_terms = _query_terms(" ".join([topic_query] + sub_queries))
    if doc_chunks:
        top_hit = doc_chunks[0]
        c = top_hit["chunk"]
        best_page_no = c.page_no
        best_start = c.start
        best_end = c.end
        best_snippet = c.text.strip()
        score += min(4.0, float(top_hit.get("rrf", 0.0)) * 120.0)
    else:
        for idx_p, raw_p in enumerate(full_pages_raw):
            p_a = _norm_ascii(raw_p)
            if any(t in p_a for t in target_search_terms):
                best_page_no = pages[idx_p]["page_no"]
                best_snippet = raw_p[:240].strip()
                best_start = 0
                best_end = min(len(raw_p), 240)
                break

    if not reasons:
        if _matches_phrase_or_all_terms(topic_query, full_text_raw, accented=use_accent):
            reasons.append(f"Nội dung trang {best_page_no} đề cập")
            score += 2.5
        elif partial_meta_hits > 0:
            reasons.append("Siêu dữ liệu liên quan")
            score += 1.5
        else:
            reasons.append(f"Đoạn trang {best_page_no} có từ khóa liên quan")
            score += 1.0

    for sq in sub_queries[:sub_matched_count]:
        if _matches_phrase_or_all_terms(sq, subj_raw, accented=_has_diacritics(sq)):
            score += 5.0
            reasons.append(f"trích yếu khớp “{sq}”")
        else:
            score += 3.5
            reasons.append(f"nội dung đề cập “{sq}”")

    # Nếu chưa có trích yếu ở thẻ, ưu tiên câu ngắn từ trang
    desc = subject.strip() if subject.strip() else (best_snippet.replace("\n", " ")[:150] + ("…" if len(best_snippet) > 150 else ""))
    if not desc:
        desc = f"Tài liệu thuộc {arch_info.get('dossier_title') or 'kho lưu trữ số hóa'}."

    best_cite = _doc_citation_with_meta(
        assistant, archive_mgr, doc_id, best_page_no, best_start, best_end, fallback_text=desc
    )

    return {
        "doc_id": doc_id,
        "label": label,
        "year": yr,
        "doc_type": dtype,
        "issuer": issuer.strip(),
        "signer": signer.strip(),
        "description": desc,
        "dossier_title": dossier_title,
        "match_reason": "; ".join(reasons[:2]),
        "score": round(score, 3),
        "sub_failed": sub_failed,
        "best_citation": best_cite,
    }


def search_documents(
    assistant: Any,
    archive_mgr: Any,
    allowed_ids: set[str],
    topic_query: str,
    sub_queries: list[str] | None = None,
    clues: dict[str, dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Tìm và xếp hạng toàn bộ văn bản trong `allowed_ids` theo siêu dữ liệu, nội dung và manh mối."""
    sub_list = list(sub_queries or [])
    clue_map = dict(clues or {})
    combined_q = " ".join([topic_query] + sub_list).strip()
    k_chunks = max(20, min(len(getattr(assistant, "chunks", [])), 200))
    raw_hits = assistant.index.search(combined_q, k=k_chunks, doc_ids=allowed_ids) if combined_q else []

    hits_by_doc: dict[str, list[dict]] = {}
    for h in raw_hits:
        hits_by_doc.setdefault(h["chunk"].doc_id, []).append(h)

    topic_matches: list[dict[str, Any]] = []
    sub_failed_sample: str | None = None
    for doc_id in sorted(allowed_ids):
        ev = _evaluate_doc_match(doc_id, topic_query, sub_list, hits_by_doc, assistant, archive_mgr)
        if ev is None:
            continue
        if ev["sub_failed"]:
            if sub_failed_sample is None:
                sub_failed_sample = ev["sub_failed"]
            continue
        topic_matches.append(ev)

    if not topic_matches and sub_list:
        # Có thể điều kiện sub_query mới thêm đã làm rỗng tập kết quả của chủ đề chính
        base_only = [
            ev for d in sorted(allowed_ids)
            if (ev := _evaluate_doc_match(d, topic_query, [], hits_by_doc, assistant, archive_mgr)) is not None
        ]
        if base_only:
            return {
                "items": [],
                "total": 0,
                "unfiltered_total": len(base_only),
                "soft_year_matched": 0,
                "failed_clue": {"type": "sub_query", "value": sub_list[-1]},
            }

    # Áp dụng manh mối (năm, loại văn bản): cứng thì lọc, mềm thì cộng điểm ưu tiên
    yr_clue = clue_map.get("year")
    dtype_clue = clue_map.get("doc_type")
    filtered = list(topic_matches)
    soft_year_matched = 0

    if dtype_clue and dtype_clue.get("value"):
        want_dt = _norm_ascii(dtype_clue["value"])
        if dtype_clue.get("certainty") == "hard":
            dt_filtered = [it for it in filtered if want_dt in _norm_ascii(it.get("doc_type") or "")]
            if not dt_filtered and filtered:
                return {
                    "items": [],
                    "total": 0,
                    "unfiltered_total": len(filtered),
                    "soft_year_matched": 0,
                    "failed_clue": {"type": "doc_type", "value": dtype_clue["value"]},
                }
            filtered = dt_filtered
        else:
            for it in filtered:
                if want_dt in _norm_ascii(it.get("doc_type") or ""):
                    it["score"] += 6.0

    if yr_clue and yr_clue.get("value"):
        want_yr = str(yr_clue["value"]).strip()
        if yr_clue.get("certainty") == "hard":
            yr_filtered = [it for it in filtered if it.get("year") == want_yr]
            if not yr_filtered and filtered:
                return {
                    "items": [],
                    "total": 0,
                    "unfiltered_total": len(filtered),
                    "soft_year_matched": 0,
                    "failed_clue": {"type": "year", "value": want_yr},
                }
            filtered = yr_filtered
        else:
            for it in filtered:
                if it.get("year") == want_yr:
                    it["score"] += 8.0
                    soft_year_matched += 1

    filtered.sort(key=lambda it: (-it["score"], it["doc_id"]))
    return {
        "items": filtered,
        "total": len(filtered),
        "unfiltered_total": len(topic_matches),
        "soft_year_matched": soft_year_matched,
        "failed_clue": None,
    }


def build_differentiating_question(
    items: list[dict[str, Any]],
    dismissed_clues: list[str] | None = None,
    page_offset: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> tuple[str | None, str | None, list[str]]:
    """Sinh tối đa 1 câu hỏi làm rõ hoặc gợi ý thực sự dựa trên điểm khác biệt có thật giữa các ứng viên."""
    dismissed = set(dismissed_clues or [])
    if len(items) <= 1:
        return None, None, []

    suggestions: list[str] = []
    if len(items) > page_offset + page_size:
        suggestions.append("Xem thêm kết quả tiếp theo")

    years = sorted({it["year"] for it in items if it.get("year")}, reverse=True)
    dtypes = list(dict.fromkeys(it["doc_type"] for it in items if it.get("doc_type")))
    dossiers = list(dict.fromkeys(it["dossier_title"] for it in items if it.get("dossier_title")))

    if "year" not in dismissed and len(years) >= 2:
        sample_yrs = ", ".join(years[:3])
        q = f"Anh/chị đang tìm tài liệu thuộc năm nào (trong kết quả có năm {sample_yrs}), hay muốn thu hẹp thêm nội dung?"
        return q, "year", suggestions + [f"Năm {years[0]}", "Tôi không nhớ"]

    if "doc_type" not in dismissed and len(dtypes) >= 2:
        pair = " hay ".join(dtypes[:2])
        q = f"Anh/chị đang cần xem nhóm {pair}, hay muốn hỏi chi tiết một mục trong danh sách (ví dụ “cái thứ hai ai ký?”)?"
        return q, "doc_type", suggestions + [f"Chỉ lấy {dtypes[0]}", "Cái thứ hai ai ký?"]

    if "subtopic" not in dismissed and len(dossiers) >= 2:
        q = "Anh/chị muốn thu hẹp theo nội dung cụ thể nào, hoặc chọn trực tiếp một tài liệu theo số thứ tự?"
        return q, "subtopic", suggestions + ["Cái đầu tiên là gì?", "Cái thứ hai ai ký?"]

    q = "Anh/chị có thể chọn theo số thứ tự (ví dụ “cái thứ hai ai ký?”) hoặc thêm từ khóa để thu hẹp tiếp."
    return q, None, suggestions + ["Cái đầu tiên ai ký?", "Cái thứ hai ai ký?"]


def format_discovery_reply(
    search_res: dict[str, Any],
    state: dict[str, Any],
    *,
    header_note: str = "",
) -> tuple[str, list[dict], list[str], list[str], str | None]:
    """Định dạng danh sách tài liệu đánh số, citations và câu hỏi thu hẹp từ kết quả thật."""
    items = search_res["items"]
    total = search_res["total"]
    offset = min(state.get("page_offset", 0), max(0, total - 1)) if total else 0
    size = state.get("page_size", DEFAULT_PAGE_SIZE)
    shown = items[offset: offset + size]
    displayed_ids = [it["doc_id"] for it in shown]

    start_idx = offset + 1
    end_idx = offset + len(shown)
    lines: list[str] = []
    if header_note:
        lines.append(header_note)
    lines.append(f"Tìm thấy **{total} văn bản** phù hợp (hiển thị mục {start_idx}–{end_idx}):")

    cites: list[dict] = []
    for i, it in enumerate(shown, start=1):
        cites.append(it["best_citation"])
        yr_tag = f" ({it['year']})" if it.get("year") else ""
        desc = it["description"]
        if len(desc) > 130:
            desc = desc[:129].rstrip() + "…"
        lines.append(
            f"{i}. **{it['label']}**{yr_tag} — {desc} *(Lý do khớp: {it['match_reason']})* [{i}]"
        )

    soft_yr = (state.get("clues") or {}).get("year")
    if soft_yr and soft_yr.get("certainty") == "soft" and search_res.get("soft_year_matched", 0) == 0:
        lines.append(
            f"\n*Lưu ý:* Trong các tài liệu khớp chủ đề hiện chưa ghi nhận văn bản thuộc năm **{soft_yr['value']}**; "
            "hệ thống vẫn giữ các tài liệu phù hợp ở những năm khác để anh/chị chọn hoặc sửa lại năm."
        )

    clarify_q, q_dim, sugs = build_differentiating_question(
        items,
        dismissed_clues=state.get("dismissed_clues"),
        page_offset=offset,
        page_size=size,
    )
    if clarify_q:
        lines.append(f"\n{clarify_q}")

    return "\n".join(lines), cites, displayed_ids, sugs[:3], q_dim


def build_guided_refusal(
    raw_question: str,
    out: dict[str, Any],
    session: Any,
    assistant: Any,
    archive_mgr: Any,
    allowed_ids: set[str],
    *,
    identified_doc_id: str | None = None,
) -> dict[str, Any]:
    """Chuyển trạng thái thiếu căn cứ (từ chối truy hồi hoặc LLM) thành bước hỗ trợ tra cứu tiếp theo."""
    st = sanitize_discovery_state(getattr(session, "discovery_state", None), allowed_ids)
    target_doc = identified_doc_id
    if target_doc is None and session.active_doc_id in allowed_ids and (
        st.get("selected_doc_id") == session.active_doc_id
        or len(allowed_ids) == 1
        or re.search(r"\b(van ban nay|van ban do|tai lieu nay|muc \d+|cai thu)\b", _norm_ascii(raw_question))
    ):
        target_doc = session.active_doc_id

    # --- Tình huống 5c: Đã xác định văn bản nhưng thiếu căn cứ cho câu hỏi cụ thể ---
    if target_doc and target_doc in allowed_ids:
        label = assistant.doc_label(target_doc)
        card = assistant.cards.get(target_doc)
        pages = assistant.doc_pages.get(target_doc, [])
        last_page = pages[-1]["page_no"] if pages else 1
        unverified_note = out.get("reason") or "chưa tìm thấy đoạn xác nhận trực tiếp chi tiết được hỏi"
        if re.search(r"\b(ai ky|nguoi ky)\b", _norm_ascii(raw_question)):
            unverified_note = "siêu dữ liệu và lớp chữ trích xuất hiện chưa xác minh được họ tên người ký (chữ ký có thể nằm ở ảnh trang cuối)"
        text = (
            f"Đã xác định tài liệu đang xét là **{label}**, tuy nhiên {unverified_note}. "
            "Hệ thống không tạo kết luận hay trích dẫn khi nguồn chưa xác nhận.\n\n"
            f"Anh/chị có muốn mở bản PDF gốc của **{label}** (trang {last_page}) để kiểm tra trực tiếp không?"
        )
        st["selected_doc_id"] = target_doc
        st["pending_action"] = {"type": "open_pdf", "doc_id": target_doc, "page_no": last_page}
        session.discovery_state = st
        out["status"] = "refused"
        out["kind"] = "guided_refusal"
        out["text"] = text
        out["reason"] = "Thiếu căn cứ xác nhận trên văn bản đã chọn; đề xuất mở bản PDF gốc."
        out["citations"] = []
        out["suggestions"] = ["Có, mở PDF gốc", "Chọn tài liệu khác"]
        out.setdefault("meta", {})["guided_refusal"] = True
        return out

    # --- Tình huống 5a / 5b: Tìm ứng viên liên quan trong kho được phép xem ---
    llm_refused = bool((out.get("meta") or {}).get("llm_refused"))
    q_terms = _query_terms(raw_question)
    if q_terms and not llm_refused:
        search_res = search_documents(
            assistant, archive_mgr, allowed_ids, " ".join(q_terms), sub_queries=[], clues={}
        )
        if search_res["total"] > 0:
            st["origin"] = "guided_refusal"
            st["topic_query"] = " ".join(q_terms)
            st["sub_queries"] = []
            st["clues"] = {}
            st["page_offset"] = 0
            st["candidate_doc_ids"] = [it["doc_id"] for it in search_res["items"]]
            text, cites, disp_ids, sugs, q_dim = format_discovery_reply(
                search_res,
                st,
                header_note="Chưa đủ căn cứ để kết luận trực tiếp câu hỏi này, nhưng trong kho có các tài liệu liên quan:",
            )
            st["displayed_doc_ids"] = disp_ids
            st["last_question_dim"] = q_dim
            st["pending_action"] = {"type": "clarify", "dimension": q_dim} if q_dim else None
            session.discovery_state = st
            out["status"] = "refused"
            out["kind"] = "guided_refusal"
            out["text"] = text
            out["reason"] = "Hiển thị các tài liệu liên quan để người dùng chọn hoặc làm rõ thêm."
            out["citations"] = cites
            out["suggestions"] = sugs
            out.setdefault("meta", {})["guided_refusal"] = True
            return out

    # --- Tình huống 5b (lượt đầu không có kết quả phù hợp) ---
    st["pending_action"] = {"type": "ask_clue"}
    session.discovery_state = st
    out["status"] = "refused"
    out["kind"] = "guided_refusal"
    out["text"] = (
        "Chưa tìm thấy căn cứ hoặc tài liệu phù hợp trong kho được phép truy cập cho yêu cầu này.\n\n"
        "Để tiếp tục tra cứu, anh/chị hãy cung cấp một đầu mối dễ nhớ như: **một cụm từ trong tiêu đề**, "
        "**tên cơ quan ban hành/nhận**, hoặc **một phần số ký hiệu / năm** của văn bản."
    )
    out["reason"] = "Chưa có tài liệu khớp; gợi ý đầu mối để tiếp tục tìm kiếm."
    out["citations"] = []
    out["suggestions"] = ["Thống kê kho lưu trữ hiện có gì?", "Có những phông lưu trữ nào?"]
    out.setdefault("meta", {})["guided_refusal"] = True
    return out
