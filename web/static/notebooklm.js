"use strict";
const SOURCE_LABEL = {digital: "chữ số", ocr_layer: "lớp OCR ẩn", tesseract: "Tesseract", missing: "chưa OCR"};

const WELCOME_CARDS = [
  {icon: "messageSquare", title: "Hỏi đáp văn bản", q: "Phạm vi điều chỉnh của nghị định về kiểm soát thủ tục hành chính?"},
  {icon: "listTree", title: "Trích xuất siêu dữ liệu", q: "Ai ký Nghị định 385/2026/NĐ-CP?"},
  {icon: "layers", title: "Tổng hợp nhiều văn bản", q: "Những văn bản nào nói về chuyển đổi số?"},
  {icon: "sparkles", title: "Tóm tắt có dẫn nguồn", q: "Tóm tắt công văn 10790/VPCP-CN"},
];
const REFUSAL_TEST_QUESTION = "Thủ đô của nước Pháp là gì?";

function defaultLeftWidth() { return innerWidth >= 1280 ? 304 : 272; }
const LEFT_DEFAULT = 304;
const RIGHT_DEFAULT = 480;
const LEFT_MIN = 220;
const LEFT_MAX = 420;
const RIGHT_MIN = 320;
const CHAT_MIN = 340;

const $ = (id) => document.getElementById(id);
const store = {
  get(k, d) { try { const v = localStorage.getItem("tlvb." + k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem("tlvb." + k, JSON.stringify(v)); } catch { /* bỏ qua */ } },
  remove(k) { try { localStorage.removeItem("tlvb." + k); } catch { /* bỏ qua */ } },
};
// Dọn khóa lưu cache phiên dùng chung cũ để không rò rỉ lịch sử giữa các tài khoản/khách
store.remove("sessionsCache");
store.remove("activeSessionId");
if ((store.get("layout.version", 1) || 1) < 2) {
  if (store.get("layout.leftPanelWidth", null) === 280) store.set("layout.leftPanelWidth", LEFT_DEFAULT);
  store.set("layout.version", 2);
}

const S = {
  docs: [],
  selected: new Set(),
  sessions: [],
  sessionId: null,
  sessionTitle: "Cuộc trò chuyện mới",
  sessionPersisted: false,
  sidebarTab: store.get("sidebarTab", "chats"),
  messages: [],
  viewer: null,
  busy: false,
  llm: null,
  user: null,
  quota: null,
  statusData: null,
  cloudStatus: null,
};

function authHeaders(extra = {}) {
  let tok = "";
  try { tok = localStorage.getItem("archive_token") || ""; } catch {}
  return tok ? { ...extra, Authorization: `Bearer ${tok}` } : { ...extra };
}

function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v == null || v === false) continue;
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat()) if (c != null && c !== false) e.append(c);
  return e;
}

async function api(path, opts = {}) {
  let r;
  const mergedOpts = { ...opts, headers: authHeaders(opts.headers || {}) };
  try {
    r = await fetch(path, mergedOpts);
  } catch {
    throw new Error("Không kết nối được tới máy chủ. Vui lòng kiểm tra kết nối hoặc thử lại.");
  }
  if (!r.ok) {
    const body = await r.json().catch(() => ({}));
    let msg = body.detail || "";
    if (!msg) {
      if (r.status === 401) msg = "Vui lòng đăng nhập Quản trị viên để thực hiện thao tác này (401).";
      else if (r.status === 403) msg = "Tài khoản không đủ quyền thực hiện thao tác này (403).";
      else if (r.status === 429) msg = "Quá nhiều yêu cầu / giới hạn tốc độ OpenRouter (429), vui lòng thử lại sau ít giây.";
      else if (r.status === 503) msg = "Dịch vụ LLM tạm thời chưa sẵn sàng (503).";
      else msg = r.statusText || `Lỗi HTTP ${r.status}`;
    }
    const err = new Error(msg);
    err.status = r.status;
    throw err;
  }
  return r.json();
}

/* ---------- biểu tượng SVG chuẩn Lucide ---------- */
const SVG_NS = "http://www.w3.org/2000/svg";
const ICONS = {
  file: ["M6 3h9l4 4v14H6z", "M14 3v5h5M9 13h7M9 17h5"],
  trash: ["M3 6h18", "M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6", "M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"],
  pin: ["M12 17v5", "M9 3h6l-1 6 3 4H7l3-4z"],
  landmark: ["M3 21h18M5 21V10M19 21V10M9 21V10M15 21V10", "M2 10l10-6 10 6z"],
  sparkle: ["M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z"],
  sparkles: ["M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z", "M19 16l.7 1.8L21.5 18.5l-1.8.7L19 21l-.7-1.8-1.8-.7 1.8-.7z"],
  copy: ["M9 9h11v11H9z", "M5 15H4V4h11v1"],
  check: ["M5 12.5l4.5 4.5L19 7"],
  checkCircle: ["M22 11.08V12a10 10 0 1 1-5.93-9.14", "m9 11 3 3L22 4"],
  warn: ["M12 3l10 18H2z", "M12 10v5M12 18h.01"],
  shieldAlert: ["M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z", "M12 8v4M12 16h.01"],
  alertCircle: ["M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20z", "M12 8v4M12 16h.01"],
  zoomIn: ["M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "m20 20-4-4M11 8v6M8 11h6"],
  zoomOut: ["M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14z", "m20 20-4-4M8 11h6"],
  expand: ["M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3"],
  maximize2: ["M15 3h6v6", "M9 21H3v-6", "M21 3l-7 7", "M3 21l7-7"],
  minimize2: ["M4 14h6v6", "M20 10h-6V4", "M14 10l7-7", "M3 21l7-7"],
  panelLeftOpen: ["M3 3h18v18H3z", "M9 3v18", "m14 9 3 3-3 3"],
  panelLeftClose: ["M3 3h18v18H3z", "M9 3v18", "m16 15-3-3 3-3"],
  panelRightOpen: ["M3 3h18v18H3z", "M15 3v18", "m10 15-3-3 3-3"],
  panelRightClose: ["M3 3h18v18H3z", "M15 3v18", "m8 9 3 3-3 3"],
  chevronLeft: ["M15 18l-6-6 6-6"],
  chevronRight: ["M9 18l6-6-6-6"],
  upload: ["M12 16V4M7 9l5-5 5 5", "M4 16v4h16v-4"],
  scissors: ["M6 6a3 3 0 1 0 0 .01M6 18a3 3 0 1 0 0 .01", "M8.1 8.1L20 20M8.1 15.9L20 4"],
  edit: ["M12 20h9", "M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"],
  messageSquare: ["M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"],
  folderOpen: ["M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2z"],
  listTree: ["M21 12h-8", "M21 6H8", "M21 18h-8", "M3 6v4c0 1.1.9 2 2 2h3", "M3 10v6c0 1.1.9 2 2 2h3"],
  layers: ["M12 2 2 7l10 5 10-5-10-5z", "m2 17 10 5 10-5", "m2 12 10 5 10-5"],
  bookOpen: ["M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2z", "M22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"],
  cloud: ["M17.5 19H9a7 7 0 1 1 6.71-9h1.79a4.5 4.5 0 1 1 0 9z"],
  fitWidth: ["M4 12h16", "M8 8l-4 4 4 4", "M16 8l4 4-4 4", "M2 5v14", "M22 5v14"],
  fitPage: ["M6 3h12v18H6z", "M9 8h6M9 12h6M9 16h4"],
};

function svgIcon(name, size = 16) {
  const s = document.createElementNS(SVG_NS, "svg");
  s.setAttribute("class", "ic");
  s.setAttribute("width", String(size));
  s.setAttribute("height", String(size));
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("fill", "none");
  s.setAttribute("stroke", "currentColor");
  s.setAttribute("stroke-width", "1.75");
  s.setAttribute("stroke-linecap", "round");
  s.setAttribute("stroke-linejoin", "round");
  s.setAttribute("aria-hidden", "true");
  for (const d of ICONS[name] || []) {
    const p = document.createElementNS(SVG_NS, "path");
    p.setAttribute("d", d);
    s.append(p);
  }
  return s;
}

function setBtnIcon(btn, iconName, size = 17) {
  if (!btn) return;
  const svg = svgIcon(iconName, size);
  const existing = btn.querySelector("svg");
  if (existing) existing.replaceWith(svg);
  else btn.prepend(svg);
}

/* ---------- giao diện sáng/tối ---------- */
function effectiveTheme() {
  const explicit = document.documentElement.dataset.theme;
  if (explicit === "dark" || explicit === "light") return explicit;
  return matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
}
function applyTheme(t) {
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
  const cur = effectiveTheme();
  $("themeLightBtn")?.classList.toggle("active", cur === "light");
  $("themeDarkBtn")?.classList.toggle("active", cur === "dark");
}
applyTheme(store.get("theme", null));
if ($("themeLightBtn")) $("themeLightBtn").onclick = () => { applyTheme("light"); store.set("theme", "light"); };
if ($("themeDarkBtn")) $("themeDarkBtn").onclick = () => { applyTheme("dark"); store.set("theme", "dark"); };

/* ---------- quản lý layout 3 cột kiểu VS Code ---------- */
const L = {
  leftW: Number(store.get("layout.leftPanelWidth", defaultLeftWidth())) || defaultLeftWidth(),
  rightW: Number(store.get("layout.rightPanelWidth", RIGHT_DEFAULT)) || RIGHT_DEFAULT,
  leftCollapsed: store.get("layout.leftPanelCollapsed", false) === true,
  rightCollapsed: true,
  focusMode: false,
  maximized: false,
  drawerLeft: false,
  drawerRight: false,
  lastNormal: store.get("layout.lastNormalLayout", {
    leftCollapsed: false,
    rightCollapsed: true,
    leftW: LEFT_DEFAULT,
    rightW: RIGHT_DEFAULT,
  }),
};

function isDrawerViewport() {
  return innerWidth < 1024;
}

function saveLayoutState() {
  store.set("layout.leftPanelWidth", Math.round(L.leftW));
  store.set("layout.rightPanelWidth", Math.round(L.rightW));
  store.set("layout.leftPanelCollapsed", !!L.leftCollapsed);
  store.set("layout.rightPanelCollapsed", !!L.rightCollapsed);
  store.set("layout.focusMode", !!L.focusMode);
  store.set("layout.lastNormalLayout", L.lastNormal);
}

function rememberNormalLayout() {
  if (!L.maximized && !L.focusMode) {
    L.lastNormal = {
      leftCollapsed: L.leftCollapsed,
      rightCollapsed: L.rightCollapsed,
      leftW: L.leftW,
      rightW: L.rightW,
    };
  }
}

function applyLayout() {
  const ws = $("layout");
  if (!ws) return;
  const rect = ws.getBoundingClientRect();
  const cs = getComputedStyle(ws);
  const avail = Math.max(0, rect.width - (parseFloat(cs.paddingLeft) || 0) - (parseFloat(cs.paddingRight) || 0));

  if (isDrawerViewport()) {
    ws.classList.remove("left-collapsed", "right-collapsed", "focus-mode", "viewer-maximized");
    ws.classList.toggle("drawer-left-open", L.drawerLeft);
    ws.classList.toggle("drawer-right-open", L.drawerRight);
    $("drawerBackdrop")?.classList.toggle("hidden", !(L.drawerLeft || L.drawerRight));
    return;
  }

  ws.classList.remove("drawer-left-open", "drawer-right-open");
  $("drawerBackdrop")?.classList.add("hidden");

  let wL = Math.max(LEFT_MIN, Math.min(LEFT_MAX, L.leftW));
  let wR = Math.max(RIGHT_MIN, L.rightW);
  if (avail > 0) {
    const leftGap = L.leftCollapsed ? 60 : (wL + 8);
    const rightResizer = L.rightCollapsed ? 0 : 8;
    if (!L.leftCollapsed && !L.rightCollapsed) {
      const maxR = Math.max(RIGHT_MIN, avail - 16 - CHAT_MIN - LEFT_MIN);
      wR = Math.min(wR, maxR);
      const maxL = Math.max(LEFT_MIN, Math.min(LEFT_MAX, avail - 16 - CHAT_MIN - wR));
      wL = Math.min(wL, maxL);
    } else if (!L.leftCollapsed) {
      wL = Math.min(wL, Math.max(LEFT_MIN, Math.min(LEFT_MAX, avail - 8 - CHAT_MIN)));
    } else if (!L.rightCollapsed) {
      wR = Math.min(wR, Math.max(RIGHT_MIN, avail - leftGap - rightResizer - CHAT_MIN));
    }
  }
  ws.style.setProperty("--left-w", `${Math.round(wL)}px`);
  ws.style.setProperty("--right-w", `${Math.round(wR)}px`);

  const focusMode = !L.maximized && !!L.focusMode;
  ws.classList.toggle("left-collapsed", !L.maximized && !focusMode && L.leftCollapsed);
  ws.classList.toggle("right-collapsed", !L.maximized && !focusMode && L.rightCollapsed);
  ws.classList.toggle("focus-mode", focusMode);
  ws.classList.toggle("viewer-maximized", L.maximized);

  const maxBtn = $("btnMaximizeViewer");
  if (maxBtn) {
    setBtnIcon(maxBtn, L.maximized ? "minimize2" : "maximize2", 15);
    maxBtn.title = L.maximized ? "Khôi phục bố cục trước đó" : "Phóng to vùng đọc tài liệu";
    maxBtn.setAttribute("aria-pressed", String(L.maximized));
  }

  $("railChats")?.classList.toggle("active", S.sidebarTab === "chats");
  $("railSources")?.classList.toggle("active", S.sidebarTab === "sources");
}

function restoreFromModes() {
  const prev = L.lastNormal || { leftCollapsed: false, rightCollapsed: false, leftW: defaultLeftWidth(), rightW: RIGHT_DEFAULT };
  L.maximized = false;
  L.focusMode = false;
  L.leftCollapsed = !!prev.leftCollapsed;
  L.rightCollapsed = !!prev.rightCollapsed;
  L.leftW = Number(prev.leftW) || defaultLeftWidth();
  L.rightW = Number(prev.rightW) || RIGHT_DEFAULT;
}

function toggleLeftPanel(forceOpen) {
  if (isDrawerViewport()) {
    const next = forceOpen !== undefined ? !!forceOpen : !L.drawerLeft;
    L.drawerLeft = next;
    if (next) L.drawerRight = false;
    applyLayout();
    return;
  }
  if (forceOpen === true) {
    L.maximized = false;
    L.focusMode = false;
    L.leftCollapsed = false;
  } else if (forceOpen === false) {
    L.maximized = false;
    L.focusMode = false;
    rememberNormalLayout();
    L.leftCollapsed = true;
  } else if (L.maximized || L.focusMode) {
    L.maximized = false;
    L.focusMode = false;
    L.leftCollapsed = false;
  } else {
    rememberNormalLayout();
    L.leftCollapsed = !L.leftCollapsed;
  }
  saveLayoutState();
  applyLayout();
}

function toggleRightPanel(forceOpen) {
  if (isDrawerViewport()) {
    const next = forceOpen !== undefined ? !!forceOpen : !L.drawerRight;
    L.drawerRight = next;
    if (next) L.drawerLeft = false;
    applyLayout();
    return;
  }
  if (forceOpen === true) {
    L.maximized = false;
    L.focusMode = false;
    L.rightCollapsed = false;
  } else if (forceOpen === false) {
    L.maximized = false;
    L.focusMode = false;
    rememberNormalLayout();
    L.rightCollapsed = true;
  } else if (L.focusMode) {
    L.focusMode = false;
    L.rightCollapsed = false;
  } else if (L.maximized) {
    L.maximized = false;
    L.rightCollapsed = true;
  } else {
    rememberNormalLayout();
    L.rightCollapsed = !L.rightCollapsed;
  }
  saveLayoutState();
  applyLayout();
}

function toggleFocusMode() {
  if (isDrawerViewport()) {
    L.drawerLeft = false;
    L.drawerRight = false;
    applyLayout();
    return;
  }
  if (L.focusMode && !L.maximized) {
    restoreFromModes();
  } else {
    rememberNormalLayout();
    L.maximized = false;
    L.focusMode = true;
  }
  saveLayoutState();
  applyLayout();
}

function toggleMaximizeViewer() {
  if (isDrawerViewport()) {
    L.drawerRight = true;
    L.drawerLeft = false;
    applyLayout();
    return;
  }
  if (L.maximized) {
    restoreFromModes();
    L.rightCollapsed = false;
  } else {
    rememberNormalLayout();
    L.focusMode = false;
    L.maximized = true;
    L.rightCollapsed = false;
  }
  saveLayoutState();
  applyLayout();
}

function resetLayoutDefaults() {
  L.leftW = defaultLeftWidth();
  L.rightW = RIGHT_DEFAULT;
  L.leftCollapsed = false;
  L.rightCollapsed = S.viewer ? false : true;
  L.focusMode = false;
  L.maximized = false;
  L.drawerLeft = false;
  L.drawerRight = false;
  L.lastNormal = {
    leftCollapsed: false,
    rightCollapsed: L.rightCollapsed,
    leftW: L.leftW,
    rightW: RIGHT_DEFAULT,
  };
  saveLayoutState();
  applyLayout();
}

function showViewer() {
  if (isDrawerViewport()) {
    L.drawerRight = true;
    L.drawerLeft = false;
    applyLayout();
  } else {
    let changed = false;
    if (L.focusMode) { L.focusMode = false; changed = true; }
    if (L.rightCollapsed) { L.rightCollapsed = false; changed = true; }
    if (changed) saveLayoutState();
    applyLayout();
  }
  const vp = $("viewerViewport");
  if (vp && S.viewer?.scrollTop) {
    requestAnimationFrame(() => { vp.scrollTop = S.viewer.scrollTop; });
  }
}

function hideViewer() {
  const viewportEl = $("viewer")?.querySelector(".page-viewport");
  if (S.viewer && viewportEl) {
    S.viewer.scrollTop = viewportEl.scrollTop;
  }
  if (isDrawerViewport()) {
    L.drawerRight = false;
    applyLayout();
    return;
  }
  L.maximized = false;
  L.rightCollapsed = true;
  saveLayoutState();
  applyLayout();
}

/* ---------- thanh kéo resize (chuột + bàn phím + nhấp đúp) ---------- */
function setupResizer(handle, side) {
  if (!handle) return;
  let active = false;
  handle.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || isDrawerViewport()) return;
    e.preventDefault();
    active = true;
    handle.setPointerCapture(e.pointerId);
    handle.classList.add("dragging");
    $("layout").classList.add("is-resizing");
  });
  handle.addEventListener("pointermove", (e) => {
    if (!active) return;
    const ws = $("layout");
    const rect = ws.getBoundingClientRect();
    const cs = getComputedStyle(ws);
    const padL = parseFloat(cs.paddingLeft) || 0;
    const padR = parseFloat(cs.paddingRight) || 0;
    const avail = rect.width - padL - padR;
    if (side === "left") {
      const rightUsed = L.rightCollapsed ? 0 : (L.rightW + 8);
      const maxL = Math.max(LEFT_MIN, Math.min(LEFT_MAX, avail - rightUsed - CHAT_MIN - 8));
      L.leftW = Math.round(Math.max(LEFT_MIN, Math.min(maxL, e.clientX - rect.left - padL - 4)));
    } else {
      const leftUsed = L.leftCollapsed ? 60 : (L.leftW + 8);
      const maxR = Math.max(RIGHT_MIN, avail - leftUsed - CHAT_MIN - 8);
      L.rightW = Math.round(Math.max(RIGHT_MIN, Math.min(maxR, rect.right - padR - e.clientX - 4)));
    }
    applyLayout();
  });
  const stop = (e) => {
    if (!active) return;
    active = false;
    if (handle.hasPointerCapture && handle.hasPointerCapture(e.pointerId)) {
      handle.releasePointerCapture(e.pointerId);
    }
    handle.classList.remove("dragging");
    $("layout").classList.remove("is-resizing");
    rememberNormalLayout();
    saveLayoutState();
  };
  handle.addEventListener("pointerup", stop);
  handle.addEventListener("pointercancel", stop);
  handle.addEventListener("dblclick", () => {
    if (side === "left") L.leftW = defaultLeftWidth();
    else L.rightW = RIGHT_DEFAULT;
    rememberNormalLayout();
    saveLayoutState();
    applyLayout();
  });
  handle.addEventListener("keydown", (e) => {
    if (isDrawerViewport()) return;
    const step = 16;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      e.preventDefault();
      const dir = e.key === "ArrowRight" ? 1 : -1;
      if (side === "left") {
        L.leftW = Math.max(LEFT_MIN, Math.min(LEFT_MAX, L.leftW + dir * step));
      } else {
        L.rightW = Math.max(RIGHT_MIN, L.rightW - dir * step);
      }
      rememberNormalLayout();
      saveLayoutState();
      applyLayout();
    } else if (e.key === "Home") {
      e.preventDefault();
      if (side === "left") L.leftW = defaultLeftWidth();
      else L.rightW = RIGHT_DEFAULT;
      rememberNormalLayout();
      saveLayoutState();
      applyLayout();
    }
  });
}
setupResizer($("resizerLeft"), "left");
setupResizer($("resizerRight"), "right");
window.addEventListener("resize", () => applyLayout());
applyLayout();

/* ---------- điều khiển thanh bên & trình xem ---------- */
if ($("btnMobileMenu")) $("btnMobileMenu").onclick = () => toggleLeftPanel();
if ($("btnCollapseCol1")) $("btnCollapseCol1").onclick = () => toggleLeftPanel(false);
if ($("railExpand")) $("railExpand").onclick = () => toggleLeftPanel(true);
if ($("railChats")) $("railChats").onclick = () => { setSidebarTab("chats"); toggleLeftPanel(true); };
if ($("railSources")) $("railSources").onclick = () => { setSidebarTab("sources"); toggleLeftPanel(true); };
if ($("railNewChat")) $("railNewChat").onclick = () => { toggleLeftPanel(true); createNewSession(true); };
if ($("btnMaximizeViewer")) $("btnMaximizeViewer").onclick = () => toggleMaximizeViewer();
if ($("vClose")) $("vClose").onclick = () => hideViewer();
if ($("vMobileBack")) $("vMobileBack").onclick = () => hideViewer();
if ($("drawerBackdrop")) {
  $("drawerBackdrop").onclick = () => {
    L.drawerLeft = false;
    L.drawerRight = false;
    applyLayout();
  };
}

/* ---------- zoom modal xem toàn màn hình ---------- */
let modalZoom = 1.0;
function modalIsOpen() { return !$("imgModal").classList.contains("hidden"); }
function setModalZoom(delta, reset = false) {
  if (reset) modalZoom = 1.0;
  else modalZoom = Math.min(3, Math.max(0.5, Math.round((modalZoom + delta) * 10) / 10));
  $("modalImg").style.width = `${Math.round(modalZoom * 100)}%`;
  const z = $("modalZoomReset");
  if (z) z.title = `Đặt lại 100% (hiện ${Math.round(modalZoom * 100)}%)`;
}
function syncModal() {
  const img = $("pageImg");
  if (!img || !img.src) return;
  $("modalImg").src = img.src;
  const titleEl = $("vTitleText") || $("vTitle");
  $("modalTitle").textContent = ($("vTitle").title || titleEl.textContent || "Văn bản") + (S.viewer ? ` — Trang ${S.viewer.pageNo}` : "");
  const v = S.viewer;
  if (v) {
    $("modalPrev").disabled = v.pageNo <= 1;
    $("modalNext").disabled = v.pageNo >= v.doc.pages.length;
  }
}
function openFullscreenModal() {
  const img = $("pageImg");
  if (!img || !img.src) return;
  modalZoom = 1.0;
  $("modalImg").style.width = "100%";
  syncModal();
  $("imgModal").classList.remove("hidden");
}
async function modalGo(delta) {
  const v = S.viewer;
  if (!v) return;
  const next = v.pageNo + delta;
  if (next < 1 || next > v.doc.pages.length) return;
  await openSource(v.docId, next, 0, 0, "page", null, null);
  modalZoom = 1.0;
  $("modalImg").style.width = "100%";
  syncModal();
}
function closeImgModal(e) {
  const t = e && e.target;
  if (!t || t === $("imgModal") || (t.classList && t.classList.contains("img-modal-body")) || (t.closest && t.closest("#modalClose"))) {
    $("imgModal").classList.add("hidden");
  }
}
window.closeImgModal = closeImgModal;

if ($("btnFullscreenPage")) $("btnFullscreenPage").onclick = openFullscreenModal;
if ($("imgModal")) $("imgModal").addEventListener("click", closeImgModal);
if ($("modalClose")) $("modalClose").addEventListener("click", closeImgModal);
if ($("modalPrev")) $("modalPrev").addEventListener("click", () => modalGo(-1));
if ($("modalNext")) $("modalNext").addEventListener("click", () => modalGo(1));
if ($("modalZoomOut")) $("modalZoomOut").addEventListener("click", () => setModalZoom(-0.2));
if ($("modalZoomReset")) $("modalZoomReset").addEventListener("click", () => setModalZoom(0, true));
if ($("modalZoomIn")) $("modalZoomIn").addEventListener("click", () => setModalZoom(0.2));

/* ---------- Popover Trạng thái & Modal Cài đặt ---------- */
function closeSystemPopover() {
  $("systemPopover")?.classList.add("hidden");
  $("btnConnStatus")?.setAttribute("aria-expanded", "false");
}
async function renderSystemPopover(forceFetch = false) {
  const body = $("sysPopBody");
  if (!body) return;
  if (!S.cloudStatus || forceFetch) {
    try {
      S.cloudStatus = await api("/api/cloud/status");
    } catch {
      body.innerHTML = '<div class="small muted">Không thể kết nối tới dịch vụ giám sát.</div>';
      return;
    }
  }
  const st = S.cloudStatus;
  const rt = st.telemetry?.runtime || {};
  const storage = st.storage || {};
  const llm = st.llm || {};
  const corpus = st.corpus || {};
  const ramTxt = rt.memory_rss_mb != null ? `${rt.memory_rss_mb} / ${rt.memory_limit_mb || "?"} MB` : "Cục bộ";

  const srcBreakdown = S.statusData?.by_source
    ? Object.entries(S.statusData.by_source).map(([k, v]) => `${SOURCE_LABEL[k] || k}: ${v}`).join(" · ")
    : "";

  body.replaceChildren(
    el("div", {class: "sys-kv"}, el("span", {}, "Kho tài liệu"), el("strong", {}, `${corpus.n_docs ?? 0} văn bản · ${corpus.n_pages ?? 0} trang`)),
    srcBreakdown ? el("div", {class: "sys-kv"}, el("span", {}, "Phân loại trang"), el("strong", {}, srcBreakdown)) : null,
    el("div", {class: "sys-kv"}, el("span", {}, "Bộ nhớ tiến trình"), el("strong", {}, ramTxt)),
    el("div", {class: "sys-kv"}, el("span", {}, "Lưu trữ Cloud"), el("strong", {}, `${storage.backend || "ephemeral"} (${storage.durable ? "Bền vững" : "Tạm"})`)),
    el("div", {class: "sys-kv"}, el("span", {}, "Mô hình AI"), el("strong", {}, (llm.openrouter_model || llm.model || "Chưa chọn").split("/").pop()))
  );
  if ($("settingsCorpusInfo")) {
    $("settingsCorpusInfo").textContent = `${corpus.n_docs ?? 0} văn bản · ${corpus.n_pages ?? 0} trang` + (srcBreakdown ? ` (${srcBreakdown})` : "");
  }
}

if ($("btnConnStatus")) {
  $("btnConnStatus").onclick = (e) => {
    e.stopPropagation();
    const pop = $("systemPopover");
    const willOpen = pop.classList.contains("hidden");
    pop.classList.toggle("hidden", !willOpen);
    $("btnConnStatus").setAttribute("aria-expanded", String(willOpen));
    if (willOpen) renderSystemPopover(true);
  };
}
document.addEventListener("click", (e) => {
  const pop = $("systemPopover");
  if (pop && !pop.classList.contains("hidden") && !pop.contains(e.target) && !$("btnConnStatus")?.contains(e.target)) {
    closeSystemPopover();
  }
});

function setOcrSettingsMsg(msg, isOk = false) {
  const box = $("ocrSettingsMsg");
  if (!box) return;
  box.textContent = msg || "";
  box.classList.toggle("hidden", !msg);
  box.classList.toggle("ok", Boolean(isOk));
}

function applyOcrStatus(st) {
  if (!st) return;
  if ($("ocrInfo")) {
    const gLabel = st.google_api_mode === "gemini_api"
      ? "Google Gemini Vision OCR"
      : "Google Vision / Gemini OCR";
    const modeLabel = st.active_engine === "google_vision"
      ? `${gLabel} · ${st.render_dpi || 240} DPI`
      : st.active_engine === "tesseract"
        ? `Tesseract (${st.tessdata_best ? "tessdata_best" : "chuẩn"}) · ${st.render_dpi || 240} DPI`
        : `${st.active_engine}`;
    $("ocrInfo").textContent = `Đang dùng: ${modeLabel}`;
  }
  if ($("ocrEngineSel") && st.configured_engine) $("ocrEngineSel").value = st.configured_engine;
  if ($("ocrKeyStatus")) {
    $("ocrKeyStatus").textContent = st.google_vision_configured
      ? `Đã lưu khóa: ${st.google_vision_key_masked || "••••"} (để trống nếu giữ nguyên)`
      : "Chưa có GOOGLE_VISION_API_KEY (hỗ trợ khóa Google AI Studio AQ.../AIza... miễn phí).";
  }
  if ($("ocrClearKeyBtn")) $("ocrClearKeyBtn").classList.toggle("hidden", !st.google_vision_configured);
}

async function refreshOcrSettings() {
  try {
    const st = await api("/api/ocr/status");
    applyOcrStatus(st);
  } catch {
    if ($("ocrInfo")) $("ocrInfo").textContent = "(Chưa kiểm tra được trạng thái OCR)";
  }
}

function openSettingsModal() {
  closeSystemPopover();
  applyTheme(store.get("theme", null));
  renderSystemPopover(false);
  if ($("ocrApiKeyInput")) $("ocrApiKeyInput").value = "";
  setOcrSettingsMsg("");
  refreshOcrSettings();
  $("settingsModal")?.classList.remove("hidden");
}
function closeSettingsModal() {
  $("settingsModal")?.classList.add("hidden");
}
if ($("railSettings")) $("railSettings").onclick = openSettingsModal;
if ($("btnPopOpenSettings")) $("btnPopOpenSettings").onclick = openSettingsModal;
if ($("settingsModalClose")) $("settingsModalClose").onclick = closeSettingsModal;
if ($("settingsModal")) $("settingsModal").addEventListener("click", (e) => { if (e.target === $("settingsModal")) closeSettingsModal(); });
if ($("btnResetLayout")) $("btnResetLayout").onclick = () => { resetLayoutDefaults(); closeSettingsModal(); };
if ($("btnOpenLlmFromSettings")) $("btnOpenLlmFromSettings").onclick = () => { closeSettingsModal(); openLlmModal(); };
if ($("btnTestRefusal")) $("btnTestRefusal").onclick = () => { closeSettingsModal(); send(REFUSAL_TEST_QUESTION); };

if ($("ocrSaveBtn")) {
  $("ocrSaveBtn").onclick = async () => {
    const engine = $("ocrEngineSel")?.value || "auto";
    const rawKey = ($("ocrApiKeyInput")?.value || "").trim();
    const payload = {engine};
    if (rawKey) payload.google_vision_api_key = rawKey;
    $("ocrSaveBtn").disabled = true;
    setOcrSettingsMsg("");
    try {
      const st = await api("/api/ocr/config", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      if ($("ocrApiKeyInput")) $("ocrApiKeyInput").value = "";
      applyOcrStatus(st);
      setOcrSettingsMsg("Đã lưu cấu hình OCR.", true);
    } catch (e) {
      setOcrSettingsMsg(e.status === 401 || e.status === 403
        ? "Vui lòng đăng nhập Quản trị viên (Admin) trước khi lưu cấu hình OCR."
        : (e.message || "Không lưu được cấu hình OCR."));
    } finally {
      $("ocrSaveBtn").disabled = false;
    }
  };
}
if ($("ocrClearKeyBtn")) {
  $("ocrClearKeyBtn").onclick = async () => {
    $("ocrClearKeyBtn").disabled = true;
    setOcrSettingsMsg("");
    try {
      const st = await api("/api/ocr/config", {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({clear_api_key: true}),
      });
      if ($("ocrApiKeyInput")) $("ocrApiKeyInput").value = "";
      applyOcrStatus(st);
      setOcrSettingsMsg("Đã xóa GOOGLE_VISION_API_KEY.", true);
    } catch (e) {
      setOcrSettingsMsg(e.status === 401 || e.status === 403
        ? "Vui lòng đăng nhập Quản trị viên (Admin) trước khi xóa khóa OCR."
        : (e.message || "Không xóa được khóa OCR."));
    } finally {
      $("ocrClearKeyBtn").disabled = false;
    }
  };
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (modalIsOpen()) { $("imgModal").classList.add("hidden"); return; }
    if (!$("loginModal")?.classList.contains("hidden")) { closeLoginModal(); return; }
    if (!$("llmModal").classList.contains("hidden")) { closeLlmModal(); return; }
    if (!$("settingsModal")?.classList.contains("hidden")) { closeSettingsModal(); return; }
    if (!$("systemPopover")?.classList.contains("hidden")) { closeSystemPopover(); return; }
    if (isDrawerViewport() && (L.drawerLeft || L.drawerRight)) {
      L.drawerLeft = false;
      L.drawerRight = false;
      applyLayout();
      return;
    }
    if (L.maximized) { toggleMaximizeViewer(); }
  } else if (modalIsOpen() && e.key === "ArrowLeft") {
    e.preventDefault();
    modalGo(-1);
  } else if (modalIsOpen() && e.key === "ArrowRight") {
    e.preventDefault();
    modalGo(1);
  }
});

/* ---------- nguồn tài liệu ---------- */
async function loadStatus() {
  try {
    const s = await api("/api/status");
    S.statusData = s;
    const summaryText = `${s.n_docs} văn bản · ${s.n_pages} trang`;
    if ($("corpusFoot")) $("corpusFoot").textContent = summaryText;
    if ($("settingsCorpusInfo")) {
      const src = Object.entries(s.by_source || {}).map(([k, v]) => `${SOURCE_LABEL[k] || k} ${v}`).join(" · ");
      $("settingsCorpusInfo").textContent = `${summaryText} (${src})`;
    }
    if ($("connStatusLabel")) $("connStatusLabel").textContent = "Trực tuyến";
    $("connDot")?.classList.remove("warn", "err");
  } catch (e) {
    if ($("connStatusLabel")) $("connStatusLabel").textContent = "Mất kết nối";
    $("connDot")?.classList.add("err");
    throw e;
  }
}

async function loadDocs() {
  S.docs = await api("/api/docs");
  const saved = store.get("selected", null);
  const ids = new Set(S.docs.map(d => d.doc_id));
  S.selected = saved ? new Set(saved.filter(id => ids.has(id))) : new Set(ids);
  renderSources();
}
function docById(id) { return S.docs.find(d => d.doc_id === id); }
function firstDocId() {
  if (!S.docs.length) return null;
  return S.selected.size > 0 ? [...S.selected][0] : S.docs[0].doc_id;
}

function renderSources() {
  const f = ($("filter")?.value || "").trim().toLowerCase();
  const list = $("srcList");
  if (!list) return;
  list.replaceChildren();
  for (const d of S.docs) {
    const hay = [d.doc_id, d.label, d.doc_number, d.subject, d.doc_type].join(" ").toLowerCase();
    if (f && !hay.includes(f)) continue;
    const cb = el("input", {type: "checkbox", class: "src-check", "aria-label": "Dùng nguồn " + d.label});
    cb.checked = S.selected.has(d.doc_id);
    cb.onchange = () => { cb.checked ? S.selected.add(d.doc_id) : S.selected.delete(d.doc_id); saveSel(); };
    const badges = el("span", {class: "src-badges"},
      el("span", {class: "badge-pages"}, `${d.n_pages} tr.`),
      d.upload ? el("span", {class: "badge-upload"}, "Tải lên") : null,
      d.n_missing > 0 ? el("span", {class: "badge-miss"}, `${d.n_missing} chưa OCR`) : null);
    list.append(el("li", {class: "src-item" + (S.viewer?.docId === d.doc_id ? " active" : "")},
      cb,
      el("button", {class: "src-main", type: "button", onclick: () => openSource(d.doc_id), title: "Mở xem nguồn " + d.label},
        el("div", {class: "src-head"},
          el("span", {class: "src-title", title: d.label}, d.label),
          badges),
        el("div", {class: "src-sub"}, d.subject || "(chưa trích được trích yếu)"),
        d.upload ? el("div", {class: "src-up"}, `Tải lên ${fmtTime(d.upload.uploaded_at)} · ${fmtSize(d.upload.size_bytes)}`) : null),
      d.upload ? el("button", {class: "icon-btn del", type: "button", title: "Xóa tệp tải lên", "aria-label": "Xóa " + d.label,
        onclick: () => deleteUpload(d)}, svgIcon("trash", 14)) : null));
  }
  updateSelInfo();
}

function fmtTime(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${p(d.getHours())}:${p(d.getMinutes())} ${p(d.getDate())}/${p(d.getMonth() + 1)}`;
}
function fmtSize(b) { return b == null ? "" : b < 1048576 ? `${Math.round(b / 1024)} KB` : `${(b / 1048576).toFixed(1)} MB`; }

async function deleteUpload(d) {
  if (!confirm(`Xóa tệp tải lên "${d.upload.original_name || d.label}" khỏi kho và đám mây?`)) return;
  try {
    await api(`/api/uploads/${encodeURIComponent(d.doc_id)}`, {method: "DELETE"});
    S.selected.delete(d.doc_id);
    docCache.delete(d.doc_id);
    saveSel();
    if (S.viewer?.docId === d.doc_id) {
      S.viewer = null;
      hideViewer();
    }
    await Promise.all([loadDocs(), loadStatus()]);
  } catch (e) { alert("Không xóa được: " + e.message); }
}

function saveSel() {
  store.set("selected", [...S.selected]);
  updateSelInfo();
  scheduleSyncSessionSources();
}

function updateSelInfo() {
  const n = S.selected.size, total = S.docs.length;
  if ($("srcCount")) $("srcCount").textContent = `${n}/${total}`;
  if ($("selAll")) {
    $("selAll").checked = n === total && total > 0;
    $("selAll").indeterminate = n > 0 && n < total;
  }
  if (!S.messages.length) renderChat();
}

if ($("selAll")) {
  $("selAll").onchange = (e) => {
    S.selected = e.target.checked ? new Set(S.docs.map(d => d.doc_id)) : new Set();
    saveSel();
    renderSources();
  };
}
if ($("filter")) $("filter").oninput = renderSources;
if ($("addBtn")) $("addBtn").onclick = () => $("upFile").click();

async function uploadPdfFile(file) {
  if (!file) return;
  const msg = $("upMsg");
  msg.classList.remove("hidden");
  msg.textContent = `Đang đọc ${file.name}…`;
  try {
    const d = await api("/api/upload", {method: "POST", body: file,
      headers: {"Content-Type": "application/pdf", "X-Filename": encodeURIComponent(file.name)}});
    S.selected.add(d.doc_id);
    saveSel();
    await Promise.all([loadDocs(), loadStatus()]);
    msg.textContent = d.n_missing ? `Đã thêm; ${d.n_missing}/${d.n_pages} trang là scan chưa OCR.` : "Đã thêm vào nguồn.";
    openSource(d.doc_id);
  } catch (err) {
    msg.textContent = err.status === 401
      ? "Lỗi: Cần bấm 'Đăng nhập' ở thanh trên cùng trước khi tải PDF lên."
      : "Lỗi: " + err.message;
  }
}
if ($("upFile")) {
  $("upFile").onchange = async (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    await uploadPdfFile(file);
  };
}
(function setupDrop() {
  const btn = $("addBtn");
  if (!btn) return;
  for (const ev of ["dragenter", "dragover"]) {
    btn.addEventListener(ev, (e) => { e.preventDefault(); btn.classList.add("dragover"); });
  }
  for (const ev of ["dragleave", "drop"]) {
    btn.addEventListener(ev, (e) => {
      e.preventDefault();
      btn.classList.remove("dragover");
      if (ev !== "drop") return;
      const file = e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files[0];
      if (!file) return;
      if (!/\.pdf$/i.test(file.name) && file.type !== "application/pdf") {
        const msg = $("upMsg");
        msg.classList.remove("hidden");
        msg.textContent = "Chỉ hỗ trợ tệp PDF.";
        return;
      }
      uploadPdfFile(file);
    });
  }
})();

/* ---------- xem nguồn & Document Viewer ---------- */
const docCache = new Map();
async function getDoc(id) {
  if (!docCache.has(id)) docCache.set(id, await api(`/api/docs/${encodeURIComponent(id)}`));
  return docCache.get(id);
}

function setViewerTab(tabName) {
  if (S.viewer) {
    S.viewer.tab = tabName;
    renderViewer();
  } else if (S.docs.length) {
    openSource(firstDocId(), 1, 0, 0, tabName);
  }
}
if ($("tabPage")) $("tabPage").onclick = () => setViewerTab("page");
if ($("tabSummary")) $("tabSummary").onclick = () => setViewerTab("summary");
if ($("tabMeta")) $("tabMeta").onclick = () => setViewerTab("meta");

async function openSource(docId, pageNo = 1, start = 0, end = 0, tab = null, citedText = undefined, citeIndex = undefined) {
  if (!docId || String(docId).startsWith("GUIDE_")) return;
  const d = await getDoc(docId);
  const prev = S.viewer;
  const sameDoc = prev && prev.docId === docId;
  const nextCitedText = citedText !== undefined ? citedText : (end > start && sameDoc ? prev.citedText : null);
  const nextCiteIndex = citeIndex !== undefined ? citeIndex : (sameDoc ? prev.citeIndex : null);
  S.viewer = {
    docId,
    doc: d,
    pageNo,
    start: Number(start) || 0,
    end: Number(end) || 0,
    tab: tab || (end > start || nextCitedText ? "page" : (prev?.tab || "page")),
    citedText: nextCitedText,
    citeIndex: nextCiteIndex,
    zoomMode: prev?.zoomMode || "fit-width",
    zoomScale: prev?.zoomScale || 1.0,
    quoteExpanded: false,
    scrollTop: 0,
  };
  showViewer();
  renderViewer();
  renderSources();
}

function applyViewerZoom(mode = null, delta = 0) {
  const v = S.viewer;
  if (!v) return;
  if (mode === "fit-width" || mode === "fit-page") {
    v.zoomMode = mode;
    v.zoomScale = 1.0;
  } else if (delta !== 0) {
    v.zoomMode = "custom-zoom";
    v.zoomScale = Math.min(2.5, Math.max(0.5, Math.round((v.zoomScale + delta) * 10) / 10));
  } else {
    v.zoomMode = "custom-zoom";
    v.zoomScale = 1.0;
  }
  const vp = $("viewerViewport");
  if (vp) {
    vp.classList.remove("fit-width", "fit-page", "custom-zoom", "custom");
    vp.classList.add(v.zoomMode);
    vp.style.setProperty("--pdf-zoom", `${Math.round(v.zoomScale * 100)}%`);
  }
  const zv = $("zoomVal");
  if (zv) zv.textContent = `${Math.round(v.zoomScale * 100)}%`;
  $("btnFitWidth")?.classList.toggle("active", v.zoomMode === "fit-width");
  $("btnFitPage")?.classList.toggle("active", v.zoomMode === "fit-page");
}

function renderViewer() {
  const v = S.viewer;
  if (!v) return;
  const d = v.doc;
  const vTitleText = $("vTitleText");
  if (vTitleText) vTitleText.textContent = d.label;
  $("vTitle").title = d.label + (d.doc_number ? ` (${d.doc_number})` : "");
  const docNumEl = $("vDocNum");
  if (docNumEl) {
    if (d.doc_number) {
      docNumEl.textContent = d.doc_number;
      docNumEl.classList.remove("hidden");
    } else {
      docNumEl.classList.add("hidden");
    }
  }

  $("tabPage")?.classList.toggle("on", v.tab === "page");
  $("tabPage")?.setAttribute("aria-selected", String(v.tab === "page"));
  $("tabSummary")?.classList.toggle("on", v.tab === "summary");
  $("tabSummary")?.setAttribute("aria-selected", String(v.tab === "summary"));
  $("tabMeta")?.classList.toggle("on", v.tab === "meta");
  $("tabMeta")?.setAttribute("aria-selected", String(v.tab === "meta"));

  const body = $("vBody");
  body.replaceChildren();

  if (v.tab === "summary") {
    body.append(renderSummaryBox(d));
    if (d.suggestions?.length) {
      body.append(
        el("div", {class: "quick-label"}, "Gợi ý hỏi nhanh về tài liệu này"),
        el("div", {class: "follow"}, d.suggestions.map(q =>
          el("button", {type: "button", onclick: () => { S.selected.add(d.doc_id); saveSel(); renderSources(); send(q); }}, q)))
      );
    }
    return;
  }

  if (v.tab === "meta") {
    const guide = el("div", {class: "guide"},
      el("h3", {}, "Trích yếu / Tiêu đề"),
      el("div", {}, d.subject || "Chưa trích được trích yếu."));
    const tb = el("tbody");
    for (const f of d.fields) {
      const val = Array.isArray(f.value) ? f.value.join("; ") : f.value;
      tb.append(el("tr", {},
        el("th", {}, f.label),
        el("td", {}, val,
          el("button", {class: "pg-link", type: "button", onclick: () => openSource(d.doc_id, f.page_no, f.start, f.end, "page", val)}, `tr. ${f.page_no}`))));
    }
    const notes = [];
    if (d.flags.includes("issue_date_blank")) notes.push("PDF để trống ngày ban hành (thường nằm trên chữ ký số dạng ảnh).");
    if (d.flags.includes("doc_number_blank")) notes.push("PDF để trống phần số của số ký hiệu.");
    if (d.flags.includes("first_page_missing") || d.flags.includes("no_text")) notes.push("Trang đầu là scan chưa OCR nên thẻ có thể thiếu trường.");
    body.append(guide, el("table", {class: "fields"}, tb),
      el("p", {class: "small muted"}, "Siêu dữ liệu được trích tự động từ cấu trúc văn bản. " + notes.join(" ")));
    return;
  }

  // Tab Trang & Căn cứ
  const page = d.pages.find(p => p.page_no === v.pageNo) || d.pages[0];

  if (v.citedText) {
    const isLong = v.citedText.length > 220;
    const quoteEl = el("div", {class: "ev-text" + (isLong && !v.quoteExpanded ? " clamped" : "")}, `“${v.citedText}”`);
    const toggleQuoteBtn = isLong ? el("button", {
      class: "ev-toggle-btn",
      type: "button",
      onclick: () => {
        v.quoteExpanded = !v.quoteExpanded;
        quoteEl.classList.toggle("clamped", !v.quoteExpanded);
        toggleQuoteBtn.textContent = v.quoteExpanded ? "Thu gọn đoạn trích" : "Xem thêm đoạn trích";
      }
    }, v.quoteExpanded ? "Thu gọn đoạn trích" : "Xem thêm đoạn trích") : null;

    body.append(el("div", {class: "evidence-box"},
      el("div", {class: "ev-badge"},
        el("span", {class: "ev-label"}, svgIcon("pin", 14), "Căn cứ trích dẫn" + (v.citeIndex ? ` [${v.citeIndex}]` : "")),
        el("span", {class: "ev-page"}, `Trang ${page.page_no}/${d.pages.length}`)
      ),
      quoteEl,
      toggleQuoteBtn,
      el("div", {class: "ev-meta"},
        el("span", {class: "ev-doc"}, svgIcon("landmark", 13), d.label),
        d.doc_number ? el("span", {}, `Số hiệu: ${d.doc_number}`) : null,
        el("span", {}, svgIcon("sparkle", 13), "Vị trí căn cứ được tô vàng trên bản gốc")
      )
    ));
  }

  const toolbar = el("div", {class: "viewer-toolbar"},
    el("div", {class: "page-nav"},
      el("button", {class: "sum-btn", type: "button", onclick: () => openSource(d.doc_id, page.page_no - 1, 0, 0, "page", null, null), disabled: page.page_no <= 1, title: "Trang trước"},
        svgIcon("chevronLeft", 14), "Trước"),
      el("span", {class: "page-no"}, `${page.page_no} / ${d.pages.length}`),
      el("button", {class: "sum-btn", type: "button", onclick: () => openSource(d.doc_id, page.page_no + 1, 0, 0, "page", null, null), disabled: page.page_no >= d.pages.length, title: "Trang sau"},
        "Sau", svgIcon("chevronRight", 14)),
      el("span", {class: "small muted"}, `(${SOURCE_LABEL[page.source] || page.source})`)
    ),
    el("div", {class: "zoom-btn-group"},
      el("button", {type: "button", title: "Thu nhỏ", "aria-label": "Thu nhỏ", onclick: () => applyViewerZoom(null, -0.2)}, svgIcon("zoomOut", 14)),
      el("button", {type: "button", title: "Đặt lại 100%", id: "zoomVal", onclick: () => applyViewerZoom(null, 0)}, `${Math.round(v.zoomScale * 100)}%`),
      el("button", {type: "button", title: "Phóng to", "aria-label": "Phóng to", onclick: () => applyViewerZoom(null, 0.2)}, svgIcon("zoomIn", 14)),
      el("button", {type: "button", id: "btnFitWidth", class: v.zoomMode === "fit-width" ? "active" : "", title: "Vừa chiều ngang khung xem", onclick: () => applyViewerZoom("fit-width")}, svgIcon("fitWidth", 14), "Vừa ngang"),
      el("button", {type: "button", id: "btnFitPage", class: v.zoomMode === "fit-page" ? "active" : "", title: "Vừa trọn trang", onclick: () => applyViewerZoom("fit-page")}, svgIcon("fitPage", 14), "Vừa trang"),
      el("button", {type: "button", title: "Mở ảnh toàn màn hình", onclick: openFullscreenModal}, svgIcon("expand", 14))
    )
  );
  body.append(toolbar);

  if (page.source === "missing") {
    body.append(el("div", {class: "missing-note"}, svgIcon("warn", 15), "Trang scan chưa OCR: chưa có lớp chữ để nhận diện và trích dẫn."));
  }

  const viewport = el("div", {id: "viewerViewport", class: `page-viewport ${v.zoomMode}`});
  viewport.style.setProperty("--pdf-zoom", `${Math.round(v.zoomScale * 100)}%`);
  const imgUrl = `/api/page/${encodeURIComponent(d.doc_id)}/${page.page_no}.png?start=${v.start}&end=${v.end}`;
  const img = el("img", {
    id: "pageImg",
    class: "page-img",
    alt: `${d.label}, trang ${page.page_no}`,
    src: imgUrl,
    loading: "eager",
    title: "Nhấp đúp chuột để xem toàn màn hình",
    ondblclick: openFullscreenModal
  });
  viewport.append(img);
  body.append(viewport);
  if (v.scrollTop) {
    requestAnimationFrame(() => { viewport.scrollTop = v.scrollTop; });
  }
}

/* ---------- tóm tắt văn bản ---------- */
const summaryCache = new Map();
function renderSummaryBox(d) {
  const box = el("div", {class: "guide"});
  const head = el("div", {class: "sum-head"}, el("h3", {}, "Tóm tắt có dẫn nguồn"));
  const content = el("div", {});
  const useLlm = () => true;
  const btn = el("button", {class: "sum-btn", type: "button", onclick: () => load(false)}, "Tạo tóm tắt");
  head.append(btn);
  box.append(head, content);

  function show(s) {
    btn.textContent = s.points.length ? "Tạo lại" : "Tạo tóm tắt";
    if (!s.points.length) {
      const hint = S.llm?.provider === "openrouter"
        ? "Bấm “Tạo tóm tắt” để mô hình AI đọc các đoạn tiêu biểu và tổng hợp có dẫn nguồn."
        : "Bấm “Tạo tóm tắt” để mô hình cục bộ đọc các đoạn tiêu biểu.";
      content.replaceChildren(el("div", {class: "small muted"}, hint));
      return;
    }
    const ul = el("ul", {class: "sum-list"});
    for (const p of s.points) {
      const li = el("li", {}, p.text.trim(), " ");
      for (const n of p.sources) if (s.citations[n - 1]) li.append(citeChip(n, s.citations[n - 1]));
      ul.append(li);
    }
    const m = s.meta || {};
    const info = s.kind === "llm"
      ? `Tổng hợp LLM (${(m.model || "").split("/").pop()}) · ${m.seconds ?? "?"}s · từ ${m.n_passages} đoạn (trang ${(m.pages || []).join(", ")})`
        + (m.dropped?.length ? ` · đã lọc ${m.dropped.length} ý không khớp nguồn` : "")
      : `Trích nguyên văn từ ${m.n_passages} đoạn tiêu biểu (trang ${(m.pages || []).join(", ")})`
        + (m.fallback ? " · " + m.fallback : "");
    content.replaceChildren(ul, el("div", {class: "small muted"}, info));
  }

  async function load(cachedOnly) {
    const use_llm = useLlm();
    const key = `${d.doc_id}:${use_llm}:${S.llm?.provider || ""}:${S.llm?.model || ""}`;
    if (cachedOnly && summaryCache.has(key)) return show(summaryCache.get(key));
    if (!cachedOnly) {
      btn.disabled = true;
      const waitTxt = use_llm ? "Đang tổng hợp tóm tắt…" : "Đang chọn câu tiêu biểu…";
      content.replaceChildren(el("div", {class: "typing"}, el("i"), el("i"), el("i"),
        el("span", {class: "typing-text"}, waitTxt)));
    }
    try {
      const s = await api(`/api/docs/${encodeURIComponent(d.doc_id)}/summary?use_llm=${use_llm}&cached_only=${cachedOnly}&refresh=${cachedOnly ? "false" : "true"}`);
      if (s.points.length) summaryCache.set(key, s);
      show(s);
    } catch (e) { content.replaceChildren(el("div", {class: "warn"}, "Lỗi: " + e.message)); }
    btn.disabled = false;
    refreshLlm();
  }
  load(true);
  return box;
}

/* ---------- trò chuyện & màn hình chào mừng ---------- */
function renderChat() {
  const inner = $("chatInner");
  inner.replaceChildren();
  $("chat").classList.toggle("has-msgs", S.messages.length > 0);
  if (!S.messages.length) {
    const n = S.selected.size;
    inner.append(
      el("div", {class: "empty empty-studio"},
        el("div", {class: "empty-icon"}, svgIcon("sparkle", 24)),
        el("h1", {class: "empty-title"}, "Bạn muốn tìm hiểu điều gì?"),
        el("p", {class: "empty-sub"}, "Tra cứu, phân tích và tổng hợp thông tin từ kho tài liệu của bạn."),
        n === 0 ? el("div", {class: "empty-warn"}, svgIcon("warn", 15), "Chưa chọn nguồn nào. Hãy mở tab Nguồn ở thanh bên trái để chọn tài liệu.") : null,
        el("div", {class: "suggest-grid"},
          WELCOME_CARDS.map(item =>
            el("button", {class: "suggest-card", type: "button", onclick: () => send(item.q)},
              el("div", {class: "suggest-head"}, svgIcon(item.icon, 15), el("span", {}, item.title)),
              el("span", {class: "suggest-q"}, item.q)
            )
          )
        )
      )
    );
    return;
  }
  for (const m of S.messages) inner.append(m.role === "user" ? renderUser(m) : renderBot(m));
  requestAnimationFrame(() => { $("chatScroll").scrollTop = $("chatScroll").scrollHeight; });
}
function renderUser(m) { return el("div", {class: "msg user"}, el("div", {class: "bubble"}, m.text)); }

function inlineNodes(text, cites) {
  const out = [];
  for (const part of text.split(/(\[\d+\]|\*\*[^*]+\*\*|\*[^*\n]+\*|`[^`]+`)/)) {
    if (!part) continue;
    const mm = part.match(/^\[(\d+)\]$/);
    if (mm && cites[+mm[1] - 1]) out.push(citeChip(+mm[1], cites[+mm[1] - 1]));
    else if (/^\*\*[^*]+\*\*$/.test(part)) out.push(el("strong", {}, part.slice(2, -2)));
    else if (/^\*[^*\n]+\*$/.test(part)) out.push(el("em", {}, part.slice(1, -1)));
    else if (/^`[^`]+`$/.test(part)) out.push(el("code", {}, part.slice(1, -1)));
    else out.push(document.createTextNode(part));
  }
  return out;
}

function splitLongParagraph(line) {
  const s = String(line || "").trim();
  if (s.length <= 340) return [s];
  const parts = s.split(/(?<=[.!?](?:\s*\[\d+\])*)\s+(?=[A-ZÀ-ỸĐ“"])/);
  if (parts.length < 3) return [s];
  const chunks = [];
  for (let idx = 0; idx < parts.length; idx += 2) {
    chunks.push(parts.slice(idx, idx + 2).join(" "));
  }
  return chunks;
}

function richText(text, cites) {
  const box = el("div", {});
  const lines = String(text || "").split("\n");
  let listEl = null;
  let listTag = null;
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) { listEl = null; listTag = null; continue; }

    // Bảng Markdown | a | b |
    if (line.trim().startsWith("|") && i + 1 < lines.length && /^\s*\|?[\s:-]+\|/.test(lines[i + 1])) {
      listEl = null; listTag = null;
      const parseRow = (r) => r.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
      const headers = parseRow(line);
      i += 1; // bỏ dòng phân cách
      const tbody = el("tbody");
      while (i + 1 < lines.length && lines[i + 1].trim().startsWith("|")) {
        i += 1;
        const cells = parseRow(lines[i]);
        tbody.append(el("tr", {}, cells.map(c => el("td", {}, inlineNodes(c, cites)))));
      }
      box.append(el("div", {class: "md-table-wrap"},
        el("table", {class: "md-table"},
          el("thead", {}, el("tr", {}, headers.map(h => el("th", {}, inlineNodes(h, cites))))),
          tbody
        )
      ));
      continue;
    }

    const hd = line.match(/^#{2,3}\s+(.*)$/);
    if (hd) { listEl = null; listTag = null; box.append(el("h4", {}, inlineNodes(hd[1], cites))); continue; }
    const olMatch = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (olMatch) {
      if (!listEl || listTag !== "ol") { listEl = el("ol"); listTag = "ol"; box.append(listEl); }
      listEl.append(el("li", {}, inlineNodes(olMatch[1], cites)));
      continue;
    }
    const li = line.match(/^\s*[-•*]\s+(.*)$/);
    if (li) {
      if (!listEl || listTag !== "ul") { listEl = el("ul"); listTag = "ul"; box.append(listEl); }
      listEl.append(el("li", {}, inlineNodes(li[1], cites)));
    } else {
      listEl = null; listTag = null;
      for (const seg of splitLongParagraph(line)) {
        box.append(el("p", {}, inlineNodes(seg, cites)));
      }
    }
  }
  return box;
}

function citeChip(n, c) {
  const b = el("button", {
    class: "cite",
    type: "button",
    "aria-label": `Nguồn [${n}]: ${c.label}, trang ${c.page_no}`,
    title: `Mở xem trang ${c.page_no} của ${c.label}`,
    onclick: () => openSource(c.doc_id, c.page_no, c.start ?? 0, c.end ?? 0, "page", c.text, n)
  }, String(n));
  b.addEventListener("mouseenter", () => showTip(b, c));
  b.addEventListener("mouseleave", hideTip);
  b.addEventListener("focus", () => showTip(b, c));
  b.addEventListener("blur", hideTip);
  return b;
}

function showTip(anchor, c) {
  const tip = $("tip");
  const snippet = c.text.length > 240 ? c.text.slice(0, 240) + "…" : c.text;
  tip.replaceChildren(el("b", {}, `${c.label} · trang ${c.page_no}`), el("div", {}, snippet));
  tip.classList.remove("hidden");
  const r = anchor.getBoundingClientRect(), w = Math.min(360, innerWidth - 16);
  tip.style.left = Math.max(8, Math.min(r.left - 20, innerWidth - w - 8)) + "px";
  const below = r.bottom + 8, h = tip.offsetHeight;
  tip.style.top = (below + h > innerHeight ? r.top - h - 8 : below) + "px";
}
function hideTip() { $("tip")?.classList.add("hidden"); }

function copyButton(text) {
  const btn = el("button", {class: "tool-btn", type: "button", title: "Sao chép câu trả lời", "aria-label": "Sao chép câu trả lời"});
  const reset = () => { btn.classList.remove("copied"); btn.replaceChildren(svgIcon("copy", 13), "Sao chép"); };
  reset();
  btn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      btn.classList.add("copied");
      btn.replaceChildren(svgIcon("check", 13), "Đã chép");
      setTimeout(reset, 1500);
    } catch { btn.replaceChildren(svgIcon("warn", 13), "Không chép được"); setTimeout(reset, 1500); }
  });
  return btn;
}

function renderBot(m) {
  if (m.pending) {
    return el("div", {class: "msg bot"}, el("div", {class: "typing"}, el("i"), el("i"), el("i"),
      el("span", {class: "typing-text"}, m.useLlm ? "Đang truy hồi nguồn và tổng hợp câu trả lời…" : "Đang truy hồi từ kho tài liệu…")));
  }
  if (m.error) {
    return el("div", {class: "msg bot"},
      el("div", {class: "err-box"}, svgIcon("alertCircle", 16), el("span", {}, "Lỗi: " + m.error)));
  }

  const a = m.answer || {}, ok = a.status === "answered";
  const isGuided = !ok && (a.kind === "guided_refusal" || a.meta?.guided_refusal);
  const citations = Array.isArray(a.citations) ? a.citations : [];
  const warnings = Array.isArray(a.warnings) ? a.warnings : [];
  const retrieved = Array.isArray(a.retrieved) ? a.retrieved : [];

  const body = el("div", {class: "body"});
  if (isGuided) {
    body.append(el("div", {class: "guided-tag"}, svgIcon("sparkles", 14), "Gợi ý bước tra cứu tiếp theo"));
  } else if (!ok) {
    body.append(el("div", {class: "refused-tag"}, svgIcon("shieldAlert", 14), "Không đủ căn cứ trong tài liệu để trả lời"));
  }
  body.append(richText(a.text || "", citations));
  if (!ok && !isGuided && a.reason) body.append(el("div", {class: "small muted"}, a.reason));

  const flow = el("div", {class: "bot-flow"},
    el("div", {class: "bot-label"}, svgIcon("sparkle", 14), "Trợ lý tài liệu"),
    body);
  const node = el("div", {class: "msg bot" + (ok ? "" : (isGuided ? " guided" : " refused"))}, flow);

  if (citations.length) {
    const groups = new Map();
    citations.forEach((c, i) => {
      const key = `${c.doc_id}|${c.page_no}`;
      if (!groups.has(key)) groups.set(key, { first: c, entries: [] });
      groups.get(key).entries.push({ index: i + 1, cite: c });
    });

    const pills = el("div", {class: "pills"});
    for (const grp of groups.values()) {
      const firstEntry = grp.entries[0];
      const firstCite = grp.first;
      const isGuide = String(firstCite.doc_id || "").startsWith("GUIDE_");
      const docTitle = isGuide ? (firstCite.label || firstCite.doc_id) : `${firstCite.label} · tr. ${firstCite.page_no}`;

      if (grp.entries.length === 1) {
        const pillBtn = el("button", {
          class: "src-pill",
          type: "button",
          "aria-label": isGuide ? docTitle : `Mở trích dẫn [${firstEntry.index}]: ${docTitle}`,
          onclick: isGuide ? null : () => openSource(firstCite.doc_id, firstCite.page_no, firstCite.start ?? 0, firstCite.end ?? 0, "page", firstCite.text, firstEntry.index),
          title: isGuide ? (firstCite.label || "Tài liệu hướng dẫn") : `Mở xem [${firstEntry.index}] ở trang ${firstCite.page_no} của ${firstCite.label}`
        },
          el("span", {class: "n"}, String(firstEntry.index)),
          el("span", {class: "t"}, svgIcon("file", 13), docTitle)
        );
        if (!isGuide) {
          pillBtn.addEventListener("mouseenter", () => showTip(pillBtn, firstCite));
          pillBtn.addEventListener("mouseleave", hideTip);
        }
        pills.append(pillBtn);
      } else {
        const citeBtns = grp.entries.map(({ index, cite }) => {
          const btn = el("button", {
            class: "src-cite-btn",
            type: "button",
            "aria-label": `Xem căn cứ [${index}] trên ${docTitle}`,
            title: `Xem đoạn trích [${index}] · trang ${cite.page_no} của ${cite.label}`,
            onclick: isGuide ? null : () => openSource(cite.doc_id, cite.page_no, cite.start ?? 0, cite.end ?? 0, "page", cite.text, index),
          }, String(index));
          if (!isGuide) {
            btn.addEventListener("mouseenter", () => showTip(btn, cite));
            btn.addEventListener("mouseleave", hideTip);
            btn.addEventListener("focus", () => showTip(btn, cite));
            btn.addEventListener("blur", hideTip);
          }
          return btn;
        });

        const groupOpen = el("button", {
          class: "src-group-open",
          type: "button",
          title: isGuide ? docTitle : `Mở trang ${firstCite.page_no} của ${firstCite.label}`,
          onclick: isGuide ? null : () => openSource(firstCite.doc_id, firstCite.page_no, firstCite.start ?? 0, firstCite.end ?? 0, "page", firstCite.text, firstEntry.index),
        }, svgIcon("file", 13), el("span", {class: "t"}, docTitle));

        pills.append(el("div", {class: "src-pill-group"},
          el("div", {class: "src-cite-list"}, citeBtns),
          groupOpen
        ));
      }
    }
    node.append(pills);
  }

  const toolbar = el("div", {class: "bot-toolbar"}, copyButton(a.text || ""));
  if (ok && (a.kind === "llm" || a.kind === "summary") && citations.length) {
    toolbar.append(el("span", {class: "verify-chip verified"}, svgIcon("checkCircle", 13), "Đã kiểm chứng theo nguồn"));
  } else if (ok) {
    const modeNote = a.kind === "field" ? "Từ siêu dữ liệu"
      : a.kind === "discovery" ? "Kết quả tìm tài liệu"
      : a.kind === "discovery_action" ? "Mở tài liệu theo yêu cầu"
      : a.kind === "list" ? "Danh sách văn bản"
      : a.kind === "conversation" ? "Hội thoại trợ lý"
      : a.kind === "procedure" ? "Quy trình nghiệp vụ"
      : "Trích nguyên văn";
    toolbar.append(el("span", {class: "verify-chip"}, modeNote));
  }
  node.append(toolbar);

  const metrics = el("div", {class: "more-metrics"});
  const g = a.meta?.gate;
  if (g?.dense != null) {
    metrics.append(el("span", {title: "Độ tương đồng ngữ nghĩa"},
      `Độ gần nghĩa ${g.dense.toFixed(2)}` + (g.via === "nghĩa" ? " (theo nghĩa)" : "")));
  }
  if (a.meta?.seconds != null) metrics.append(el("span", {}, `Thời gian LLM ${a.meta.seconds}s · ${a.meta.new_tokens} token`));

  const hasMetrics = metrics.childNodes.length > 0;
  const hasRewrites = !!a.meta?.rewrites?.length;
  const hasDropped = !!a.meta?.dropped?.length;
  if (hasMetrics || retrieved.length || hasRewrites || hasDropped) {
    const panel = el("div", {class: "more-panel"});
    if (hasMetrics) panel.append(metrics);
    if (hasRewrites) panel.append(el("div", {class: "more-note"}, "Truy vấn mở rộng: " + a.meta.rewrites.join(" · ")));
    if (retrieved.length) {
      const t = el("tbody");
      for (const r of retrieved.slice(0, 8)) {
        t.append(el("tr", {},
          el("td", {}, `${docById(r.doc_id)?.label || r.doc_id} · tr. ${r.page_no}${r.section ? " · " + r.section : ""}`),
          el("td", {}, `RRF ${r.rrf.toFixed(4)}`),
          el("td", {}, `phủ ${r.coverage.toFixed(2)}`),
          el("td", {}, r.dense != null ? `nghĩa ${r.dense.toFixed(2)}` : "")));
      }
      panel.append(el("div", {class: "more-table-wrap"}, el("table", {}, t)));
    }
    if (hasDropped) {
      panel.append(el("div", {class: "more-note"}, "Câu bị lọc do thiếu căn cứ:"));
      for (const d of a.meta.dropped) panel.append(el("div", {class: "dropped-row"}, svgIcon("scissors", 13), `“${d.text}” — ${d.reason}`));
    }
    node.append(el("details", {class: "more"}, el("summary", {}, "Chi tiết truy hồi"), panel));
  }

  if (Array.isArray(a.suggestions) && a.suggestions.length) {
    const visible = a.suggestions.slice(0, 3);
    const sugWrap = el("div", {class: "follow"},
      visible.map(q => el("button", {type: "button", onclick: () => send(q)}, q))
    );
    node.append(el("div", {class: "follow-label"}, "Gợi ý tiếp theo"), sugWrap);
  }
  for (const w of warnings) node.append(el("div", {class: "warn"}, svgIcon("warn", 14), w));
  return node;
}

/* ---------- quản lý phiên chat (lưu & phân nhóm thời gian) ---------- */
let pendingQuestionAfterConfig = null;
let pendingRetryPair = null;
let syncSourcesTimer = null;

function setSidebarTab(which) {
  const tab = which === "sources" ? "sources" : "chats";
  S.sidebarTab = tab;
  store.set("sidebarTab", tab);
  const cBtn = $("tabSideChats"), sBtn = $("tabSideSources");
  if (cBtn) { cBtn.classList.toggle("active", tab === "chats"); cBtn.setAttribute("aria-selected", String(tab === "chats")); }
  if (sBtn) { sBtn.classList.toggle("active", tab === "sources"); sBtn.setAttribute("aria-selected", String(tab === "sources")); }
  if ($("paneChats")) $("paneChats").classList.toggle("hidden", tab !== "chats");
  if ($("paneSources")) $("paneSources").classList.toggle("hidden", tab !== "sources");
  $("railChats")?.classList.toggle("active", tab === "chats");
  $("railSources")?.classList.toggle("active", tab === "sources");
}
if ($("tabSideChats")) $("tabSideChats").onclick = () => setSidebarTab("chats");
if ($("tabSideSources")) $("tabSideSources").onclick = () => setSidebarTab("sources");

function updateSessionHeader(badgeText = null) {
  const title = S.sessionTitle || "Cuộc trò chuyện mới";
  if ($("activeSessionTitle")) {
    $("activeSessionTitle").textContent = title;
    $("activeSessionTitle").title = S.sessionPersisted ? "Bấm vào tên phiên để đổi tên" : title;
  }
  const badge = $("saveStateBadge");
  const txt = $("saveStateText");
  if (badge && badgeText != null) {
    if (txt) txt.textContent = badgeText;
    else badge.textContent = badgeText;
    badge.classList.toggle("saving", /Đang/.test(badgeText));
  }
}

function updateQuotaUI() {
  const qEl = $("quotaInfo");
  if (!qEl) return;
  if (S.user || S.quota?.unlimited || !S.quota) {
    qEl.classList.add("hidden");
    qEl.classList.remove("limit");
    return;
  }
  const maxTurns = S.quota.max_turns_per_session ?? 3;
  const serverTurns = (S.quota.session_id && S.quota.session_id === S.sessionId && typeof S.quota.session_turns_used === "number")
    ? S.quota.session_turns_used
    : S.messages.filter(m => m.role === "user" && !m.pending && !m.failed).length;
  const shownTurns = Math.min(serverTurns, maxTurns);
  const turnExhausted = serverTurns >= maxTurns;
  const rem = Math.max(0, S.quota.remaining_session_creates ?? 5);
  const maxSess = S.quota.max_session_creates ?? 5;
  qEl.textContent = turnExhausted
    ? `Khách: ${maxTurns}/${maxTurns} câu (hết lượt phiên này) · còn ${rem}/${maxSess} lượt tạo phiên`
    : `Khách: ${shownTurns}/${maxTurns} câu · còn ${rem}/${maxSess} lượt tạo phiên`;
  qEl.classList.toggle("limit", turnExhausted || rem <= 0);
  qEl.classList.remove("hidden");
  qEl.onclick = () => { if (!S.user) handleQuickAuth(); };
}

function sessionTimeGroup(iso) {
  const d = new Date(iso);
  if (isNaN(d)) return "Cũ hơn";
  const now = new Date();
  const startToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dayMs = 86400000;
  const t = d.getTime();
  if (t >= startToday) return "Hôm nay";
  if (t >= startToday - dayMs) return "Hôm qua";
  if (t >= startToday - 7 * dayMs) return "7 ngày trước";
  return "Cũ hơn";
}

function renderSessions() {
  const list = $("sessionList");
  if (!list) return;
  const f = ($("chatFilter")?.value || "").trim().toLowerCase();
  if ($("chatCountBadge")) $("chatCountBadge").textContent = String(S.sessions.length);
  const items = S.sessions.filter(s => {
    if (!f) return true;
    return `${s.title || ""} ${s.preview || ""}`.toLowerCase().includes(f);
  });
  list.replaceChildren();
  if (!items.length) {
    const emptyMsg = !S.user
      ? "Chế độ khách không lưu lịch sử phiên chat. Đăng nhập để lưu các cuộc trò chuyện theo tài khoản của bạn."
      : S.sessions.length
        ? "Không tìm thấy phiên chat phù hợp."
        : "Chưa có phiên chat nào được lưu cho tài khoản này. Đặt câu hỏi để tự động lưu lịch sử.";
    list.append(el("li", {class: "session-empty"}, emptyMsg));
    return;
  }

  let lastGroup = null;
  for (const item of items) {
    const grp = sessionTimeGroup(item.updated_at || item.created_at);
    if (grp !== lastGroup) {
      lastGroup = grp;
      list.append(el("li", {class: "session-group-label", role: "presentation"}, grp));
    }
    const isAct = item.session_id === S.sessionId;
    const nTurns = Math.floor((item.message_count || 0) / 2);
    const metaTxt = `${fmtTime(item.updated_at || item.created_at)} · ${nTurns > 0 ? `${nTurns} lượt` : "Phiên trống"}`;
    const title = item.title || "Cuộc trò chuyện mới";
    list.append(el("li", {class: "session-item" + (isAct ? " active" : "")},
      el("button", {class: "session-main", type: "button", onclick: () => openSession(item.session_id), title},
        el("div", {class: "session-title"}, title),
        el("div", {class: "session-meta"}, metaTxt)
      ),
      el("div", {class: "session-actions"},
        el("button", {class: "icon-btn del", type: "button", title: "Xóa phiên chat", "aria-label": "Xóa " + title,
          onclick: (e) => { e.stopPropagation(); deleteSession(item.session_id); }}, svgIcon("trash", 13))
      )
    ));
  }
}

function accountSessionKey() {
  return S.user && S.user.username ? `activeSessionId.${S.user.username}` : null;
}

function resetClientChatState() {
  S.sessionId = null;
  S.sessionTitle = "Cuộc trò chuyện mới";
  S.sessionPersisted = false;
  S.messages = [];
  S.sessions = [];
  S.viewer = null;
  if (typeof hideViewer === "function") hideViewer();
  updateSessionHeader(S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)");
  renderSessions();
  renderChat();
  updateQuotaUI();
}

async function openSavedAccountSession() {
  if (!S.user || !S.user.username || !S.sessions.length) return;
  const sk = accountSessionKey();
  const savedId = sk ? store.get(sk, null) : null;
  const target = (savedId && S.sessions.find(s => s.session_id === savedId)) || S.sessions[0];
  if (target) await openSession(target.session_id);
}

async function loadSessions() {
  try {
    const res = await api("/api/sessions");
    S.sessions = S.user && Array.isArray(res.sessions) ? res.sessions : [];
    if (res.quota) S.quota = res.quota;
  } catch {
    S.sessions = [];
  }
  renderSessions();
  updateQuotaUI();
}

function applySessionSelectedDocs(selIds) {
  if (!S.docs.length) return;
  const available = new Set(S.docs.map(d => d.doc_id));
  if (selIds === null) S.selected = new Set(available);
  else if (Array.isArray(selIds)) S.selected = new Set(selIds.filter(id => available.has(id)));
  else return;
  store.set("selected", [...S.selected]);
  renderSources();
}

async function openSession(sessionId) {
  if (!sessionId) return;
  try {
    const data = await api(`/api/sessions/${encodeURIComponent(sessionId)}`);
    S.sessionId = data.session_id;
    S.sessionTitle = data.title || "Cuộc trò chuyện mới";
    S.sessionPersisted = Boolean(S.user && !data.ephemeral);
    S.messages = Array.isArray(data.messages) ? data.messages : [];
    if (data.quota) S.quota = data.quota;
    const sk = accountSessionKey();
    if (S.sessionPersisted && sk) store.set(sk, S.sessionId);
    if ("selected_doc_ids" in data) applySessionSelectedDocs(data.selected_doc_ids);
    updateSessionHeader(S.sessionPersisted ? "Đã lưu" : "Phiên tạm (không lưu)");
    renderSessions();
    renderChat();
    updateQuotaUI();
    if (isDrawerViewport()) {
      L.drawerLeft = false;
      applyLayout();
    }
  } catch (e) {
    if (e.status === 404) {
      S.sessions = S.sessions.filter(s => s.session_id !== sessionId);
      renderSessions();
    }
  }
}

async function createNewSession(switchToChat = true) {
  const all = S.selected.size === S.docs.length;
  updateSessionHeader(S.user ? "Đang tạo…" : "Đang khởi tạo…");
  try {
    const sess = await api("/api/sessions", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({selected_doc_ids: all ? null : [...S.selected]}),
    });
    S.sessionId = sess.session_id;
    S.sessionTitle = sess.title || "Cuộc trò chuyện mới";
    S.sessionPersisted = Boolean(S.user && !sess.ephemeral);
    S.messages = [];
    if (sess.quota) S.quota = sess.quota;
    const sk = accountSessionKey();
    if (S.sessionPersisted && sk) store.set(sk, S.sessionId);
    updateSessionHeader(S.sessionPersisted ? "Đã lưu" : "Phiên tạm (không lưu)");
    await loadSessions();
    renderChat();
    updateQuotaUI();
    if (switchToChat && isDrawerViewport()) {
      L.drawerLeft = false;
      applyLayout();
    }
    $("q")?.focus();
  } catch (e) {
    updateSessionHeader(S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)");
    alert(e.message || "Không tạo được phiên mới.");
    updateQuotaUI();
  }
}

async function saveSessionTitle(sessionId, newTitle) {
  const clean = (newTitle || "").trim();
  if (!sessionId || !clean || clean === S.sessionTitle) return false;
  updateSessionHeader("Đang lưu…");
  try {
    const upd = await api(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({title: clean}),
    });
    if (sessionId === S.sessionId) {
      S.sessionTitle = upd.title || clean;
      updateSessionHeader("Đã lưu");
    }
    await loadSessions();
    return true;
  } catch (e) {
    updateSessionHeader(S.sessionPersisted ? "Đã lưu" : (S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)"));
    alert("Không đổi tên được: " + e.message);
    return false;
  }
}

function startInlineRename() {
  const titleEl = $("activeSessionTitle");
  if (!titleEl) return;
  if (!S.sessionId || !S.sessionPersisted) {
    updateSessionHeader("Gửi câu hỏi để lưu phiên trước");
    setTimeout(() => {
      if (!S.sessionPersisted) updateSessionHeader("Sẵn sàng");
    }, 1800);
    return;
  }
  if (titleEl.parentElement?.querySelector(".chat-title-input")) return;

  const current = S.sessionTitle || titleEl.textContent || "";
  const input = el("input", {
    type: "text",
    class: "chat-title-input",
    value: current,
    maxlength: "120",
    "aria-label": "Tên mới cho phiên trò chuyện",
  });
  let done = false;
  const finish = async (commit) => {
    if (done) return;
    done = true;
    const nextVal = input.value.trim();
    input.remove();
    titleEl.classList.remove("hidden");
    if (commit && nextVal && nextVal !== current) {
      await saveSessionTitle(S.sessionId, nextVal);
    }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", () => finish(true));

  titleEl.classList.add("hidden");
  titleEl.insertAdjacentElement("afterend", input);
  input.focus();
  input.select();
}

async function deleteSession(sessionId) {
  if (!sessionId) return;
  if (!confirm("Xóa phiên trò chuyện này khỏi máy chủ và đám mây?")) return;
  try {
    await api(`/api/sessions/${encodeURIComponent(sessionId)}`, {method: "DELETE"});
  } catch (e) {
    if (e.status !== 404) {
      alert("Không xóa được phiên chat: " + e.message);
      return;
    }
  }
  S.sessions = S.sessions.filter(s => s.session_id !== sessionId);
  if (S.sessionId === sessionId) {
    if (S.sessions.length > 0) {
      await openSession(S.sessions[0].session_id);
      return;
    }
    S.sessionId = null;
    S.sessionTitle = "Cuộc trò chuyện mới";
    S.sessionPersisted = false;
    S.messages = [];
    const sk = accountSessionKey();
    if (sk) store.set(sk, null);
    updateSessionHeader(S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)");
    renderChat();
    updateQuotaUI();
  }
  renderSessions();
}

function scheduleSyncSessionSources() {
  if (!S.sessionPersisted || !S.sessionId) return;
  clearTimeout(syncSourcesTimer);
  syncSourcesTimer = setTimeout(async () => {
    const all = S.selected.size === S.docs.length;
    try {
      await api(`/api/sessions/${encodeURIComponent(S.sessionId)}`, {
        method: "PATCH",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify({selected_doc_ids: all ? null : [...S.selected]}),
      });
    } catch { /* bỏ qua lỗi nền */ }
  }, 400);
}

if ($("chatFilter")) $("chatFilter").oninput = renderSessions;
if ($("newChatBtn")) $("newChatBtn").onclick = () => createNewSession(true);
if ($("activeSessionTitle")) {
  $("activeSessionTitle").onclick = () => startInlineRename();
  $("activeSessionTitle").addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      startInlineRename();
    }
  });
}

async function send(text) {
  const q = (text ?? $("q").value).trim();
  if (!q || S.busy) return;
  const useLlm = true;
  if (S.llm && S.llm.provider === "openrouter" && !S.llm.has_api_key) {
    pendingQuestionAfterConfig = q;
    pendingRetryPair = null;
    openLlmModal("Vui lòng nhập OPENROUTER_API_KEY để sử dụng LLM qua OpenRouter.");
    return;
  }
  $("q").value = "";
  autoGrow();
  S.busy = true;
  updateSend();
  updateSessionHeader(S.user ? "Đang lưu…" : "Đang trả lời…");
  const userMsg = {role: "user", text: q, pending: true};
  const pending = {role: "bot", pending: true, useLlm};
  S.messages.push(userMsg, pending);
  renderChat();
  try {
    const all = S.selected.size === S.docs.length;
    pending.answer = await api("/api/ask", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({question: q, doc_ids: all ? null : [...S.selected], use_llm: useLlm, session_id: S.sessionId})});
    delete userMsg.pending;
    if (pending.answer?.quota) S.quota = pending.answer.quota;
    if (pending.answer?.session) {
      S.sessionId = pending.answer.session.session_id;
      S.sessionTitle = pending.answer.session.title || S.sessionTitle;
      const persisted = Boolean(S.user && !pending.answer.session.ephemeral);
      S.sessionPersisted = persisted;
      const sk = accountSessionKey();
      if (persisted && sk) {
        store.set(sk, S.sessionId);
        updateSessionHeader("Đã lưu");
        loadSessions().catch(() => {});
      } else {
        updateSessionHeader("Phiên tạm (không lưu)");
      }
    } else {
      updateSessionHeader(S.sessionPersisted ? "Đã lưu" : (S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)"));
    }
    const ov = pending.answer?.open_viewer;
    if (ov && ov.doc_id && !String(ov.doc_id).startsWith("GUIDE_")) {
      openSource(ov.doc_id, ov.page_no || 1, ov.start ?? 0, ov.end ?? 0, "page", ov.text || null, null);
    }
  } catch (e) {
    delete userMsg.pending;
    userMsg.failed = true;
    pending.error = e.message;
    if (e.status === 403) {
      S.messages = S.messages.filter(m => m !== userMsg);
      loadSessions().catch(() => {});
    }
    updateSessionHeader(S.sessionPersisted ? "Đã lưu" : (S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)"));
    if (/OPENROUTER_API_KEY/i.test(e.message)) {
      pendingQuestionAfterConfig = q;
      pendingRetryPair = [userMsg, pending];
      openLlmModal(e.message);
    }
  }
  pending.pending = false;
  S.busy = false;
  updateSend();
  renderChat();
  updateQuotaUI();
  refreshLlm();
}

function updateSend() { $("sendBtn").disabled = S.busy || !$("q").value.trim(); }
function autoGrow() {
  const t = $("q");
  t.style.height = "auto";
  const nextH = Math.min(t.scrollHeight, 160);
  t.style.height = nextH + "px";
  t.style.overflowY = t.scrollHeight > 160 ? "auto" : "hidden";
}
autoGrow();
$("q").addEventListener("input", () => { autoGrow(); updateSend(); });
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(); } });
$("sendBtn").onclick = () => send();
$("clearBtn").onclick = () => {
  if (S.sessionPersisted && S.sessionId) {
    deleteSession(S.sessionId);
  } else {
    S.messages = [];
    S.sessionTitle = "Cuộc trò chuyện mới";
    updateSessionHeader("Sẵn sàng");
    renderChat();
    updateQuotaUI();
  }
};

/* ---------- Xác thực & Cấu hình OpenRouter ---------- */
function setLlmModalMsg(msg = "", isInfo = false) {
  const errEl = $("llmModalErr");
  if (!errEl) return;
  errEl.classList.remove("warn", "info", "hidden");
  if (!msg) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
    return;
  }
  errEl.textContent = msg;
  errEl.classList.add(isInfo ? "info" : "warn");
}

function syncLlmAuthUI() {
  const isAdmin = S.user && S.user.role === "admin";
  $("llmAuthBox")?.classList.toggle("hidden", !!isAdmin);
  const qBtn = $("btnQuickAuth");
  if (qBtn) {
    if (S.user) {
      qBtn.textContent = `${S.user.username || "admin"} · Thoát`;
      qBtn.title = "Bấm để đăng xuất";
    } else {
      qBtn.textContent = "Đăng nhập";
      qBtn.title = "Đăng nhập Quản trị viên để chat không giới hạn, tải PDF lên hoặc truy cập hồ sơ nội bộ";
    }
  }
  updateQuotaUI();
}

function setLoginModalMsg(msg = "") {
  const errEl = $("loginModalErr");
  if (!errEl) return;
  errEl.classList.remove("warn", "info", "hidden");
  if (!msg) {
    errEl.textContent = "";
    errEl.classList.add("hidden");
    return;
  }
  errEl.textContent = msg;
  errEl.classList.add("warn");
}

function openLoginModal() {
  closeSystemPopover();
  setLoginModalMsg("");
  if ($("loginUsername")) $("loginUsername").value = "";
  if ($("loginPassword")) $("loginPassword").value = "";
  $("loginModal")?.classList.remove("hidden");
  requestAnimationFrame(() => $("loginUsername")?.focus());
}

function closeLoginModal() {
  $("loginModal")?.classList.add("hidden");
  setLoginModalMsg("");
}

async function submitLoginForm(e) {
  e.preventDefault();
  const uEl = $("loginUsername");
  const pEl = $("loginPassword");
  const btn = $("loginSubmitBtn");
  const username = (uEl?.value || "").trim();
  const password = pEl?.value || "";
  if (!username) {
    setLoginModalMsg("Vui lòng nhập tên đăng nhập.");
    uEl?.focus();
    return;
  }
  if (!password) {
    setLoginModalMsg("Vui lòng nhập mật khẩu.");
    pEl?.focus();
    return;
  }
  setLoginModalMsg("");
  if (btn) { btn.disabled = true; btn.textContent = "Đang đăng nhập…"; }
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({username, password}),
    });
    if (res && res.token) {
      try { localStorage.setItem("archive_token", res.token); } catch {}
      S.user = res.user || {username, role: "admin"};
      closeLoginModal();
      docCache.clear();
      resetClientChatState();
      syncLlmAuthUI();
      await Promise.all([loadDocs(), loadStatus(), loadSessions()]).catch(() => {});
      await openSavedAccountSession().catch(() => {});
    }
  } catch (err) {
    setLoginModalMsg(err.message || "Tên đăng nhập hoặc mật khẩu không chính xác.");
    if (pEl) { pEl.value = ""; pEl.focus(); }
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = "Đăng nhập"; }
  }
}

if ($("loginForm")) $("loginForm").addEventListener("submit", submitLoginForm);
if ($("loginModalClose")) $("loginModalClose").onclick = closeLoginModal;
if ($("loginCancelBtn")) $("loginCancelBtn").onclick = closeLoginModal;
if ($("loginModal")) $("loginModal").addEventListener("click", (e) => { if (e.target === $("loginModal")) closeLoginModal(); });

async function handleQuickAuth() {
  if (S.user) {
    try { await fetch("/api/auth/logout", {method: "POST", headers: authHeaders()}); } catch {}
    try { localStorage.removeItem("archive_token"); } catch {}
    store.remove("sessionsCache");
    store.remove("activeSessionId");
    S.user = null;
    docCache.clear();
    resetClientChatState();
    syncLlmAuthUI();
    await Promise.all([loadDocs(), loadStatus(), loadSessions()]).catch(() => {});
    return;
  }
  openLoginModal();
}
if ($("btnQuickAuth")) $("btnQuickAuth").onclick = handleQuickAuth;

async function refreshAuth() {
  try {
    const me = await api("/api/auth/me");
    if (me && me.authenticated && me.user) {
      S.user = me.user;
    } else {
      S.user = null;
      try { localStorage.removeItem("archive_token"); } catch {}
    }
  } catch {
    S.user = null;
  }
  syncLlmAuthUI();
}

async function quickAdminLogin() {
  const pwEl = $("llmAdminPw");
  const pw = pwEl ? pwEl.value : "";
  if (!pw) {
    setLlmModalMsg("Vui lòng nhập mật khẩu Quản trị viên.");
    if (pwEl) pwEl.focus();
    return;
  }
  const btn = $("llmAdminLoginBtn");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/auth/login", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({username: "admin", password: pw}),
    });
    if (res && res.token) {
      try { localStorage.setItem("archive_token", res.token); } catch {}
      S.user = res.user || {username: "admin", role: "admin"};
      if (pwEl) pwEl.value = "";
      syncLlmAuthUI();
      setLlmModalMsg("Đã đăng nhập Quản trị viên. Bạn có thể lưu cấu hình API.", true);
      docCache.clear();
      resetClientChatState();
      Promise.all([loadDocs(), loadStatus(), loadSessions()])
        .then(() => openSavedAccountSession())
        .catch(() => {});
    }
  } catch (e) {
    setLlmModalMsg(e.message || "Đăng nhập thất bại.");
  } finally {
    if (btn) btn.disabled = false;
  }
}
if ($("llmAdminLoginBtn")) $("llmAdminLoginBtn").onclick = quickAdminLogin;
if ($("llmAdminPw")) $("llmAdminPw").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); quickAdminLogin(); } });

function syncModalProviderUI() {
  const isOr = $("llmProviderSel").value === "openrouter";
  $("openrouterFields").classList.toggle("hidden", !isOr);
  $("llmClearKeyBtn").classList.toggle("hidden", !isOr);
}
function highlightPreset(val) {
  const cur = (val || "").trim();
  for (const btn of $("llmPresetList").querySelectorAll(".llm-preset")) {
    btn.classList.toggle("active", btn.dataset.model === cur);
  }
}
function openLlmModal(msg = "", isInfo = false) {
  const st = S.llm || {};
  $("llmProviderSel").value = st.provider || "openrouter";
  $("llmApiKeyInput").value = "";
  $("llmKeyStatus").textContent = st.has_api_key
    ? `Đã lưu khóa: ${st.api_key_masked || "••••"} (để trống nếu muốn giữ nguyên)`
    : "Chưa có khóa OpenRouter API. Dán khóa dạng sk-or-v1-... vào đây.";
  $("llmModelInput").value = st.openrouter_model || st.model || "google/gemini-2.0-flash-001";
  highlightPreset($("llmModelInput").value);
  syncModalProviderUI();
  syncLlmAuthUI();
  setLlmModalMsg(msg, isInfo);
  $("llmModal").classList.remove("hidden");
  if ($("llmProviderSel").value === "openrouter" && !st.has_api_key) $("llmApiKeyInput").focus();
}
function closeLlmModal() {
  $("llmModal").classList.add("hidden");
  pendingQuestionAfterConfig = null;
  pendingRetryPair = null;
}

async function refreshLlm() {
  try {
    S.llm = await api("/api/llm/status");
    const cfgBtn = $("btnLlmConfig");
    if (S.llm.provider === "openrouter") {
      const shortName = (S.llm.openrouter_model || S.llm.model || "").split("/").pop();
      if ($("llmInfo")) {
        $("llmInfo").textContent = S.llm.has_api_key
          ? `OpenRouter · ${shortName}`
          : "OpenRouter · chưa cấu hình khóa API";
      }
      if (cfgBtn) {
        if (S.llm.has_api_key) {
          cfgBtn.classList.add("hidden");
          cfgBtn.classList.remove("needs-key");
        } else {
          cfgBtn.classList.remove("hidden");
          cfgBtn.classList.add("needs-key");
        }
      }
    } else {
      const name = (S.llm.local_model || S.llm.model || "").split("/").pop();
      if ($("llmInfo")) {
        $("llmInfo").textContent = !S.llm.downloaded ? `(chưa tải ${name})`
          : S.llm.loaded ? `${name} · ${S.llm.device === "cuda" ? "GPU" : "CPU"}` : `${name} · nạp khi hỏi`;
      }
      if (cfgBtn) {
        cfgBtn.classList.add("hidden");
        cfgBtn.classList.remove("needs-key");
      }
    }
  } catch {
    if ($("llmInfo")) $("llmInfo").textContent = "(LLM chưa sẵn sàng)";
  }
}

$("btnLlmConfig").onclick = () => openLlmModal();
$("llmModalClose").onclick = closeLlmModal;
$("llmModal").addEventListener("click", (e) => { if (e.target === $("llmModal")) closeLlmModal(); });
$("llmProviderSel").onchange = syncModalProviderUI;
$("llmModelInput").addEventListener("input", () => highlightPreset($("llmModelInput").value));
$("llmPresetList").addEventListener("click", (e) => {
  const b = e.target.closest(".llm-preset");
  if (!b) return;
  $("llmModelInput").value = b.dataset.model;
  highlightPreset(b.dataset.model);
});
$("llmClearKeyBtn").onclick = async () => {
  try {
    S.llm = await api("/api/llm/config", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({api_key: ""})});
    summaryCache.clear();
    await refreshLlm();
    if (S.viewer?.tab === "summary") renderViewer();
    openLlmModal("Đã xóa OPENROUTER_API_KEY khỏi cấu hình.", true);
  } catch (e) {
    if (e.status === 401 || e.status === 403) {
      $("llmAuthBox")?.classList.remove("hidden");
      $("llmAdminPw")?.focus();
    }
    setLlmModalMsg(e.message);
  }
};
$("llmSaveBtn").onclick = async () => {
  const provider = $("llmProviderSel").value;
  const rawKey = $("llmApiKeyInput").value.trim();
  const model = $("llmModelInput").value.trim();
  if (provider === "openrouter" && !rawKey && !S.llm?.has_api_key) {
    setLlmModalMsg("Vui lòng nhập khóa OPENROUTER_API_KEY (sk-or-v1-...) trước khi lưu.");
    $("llmApiKeyInput").focus();
    return;
  }
  const payload = {provider};
  if (provider === "openrouter") {
    if (rawKey) payload.api_key = rawKey;
    if (model) payload.model = model;
  }
  $("llmSaveBtn").disabled = true;
  try {
    S.llm = await api("/api/llm/config", {method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify(payload)});
    summaryCache.clear();
    await refreshLlm();
    if (S.viewer?.tab === "summary") renderViewer();
    const qPending = pendingQuestionAfterConfig;
    const retryPair = pendingRetryPair;
    closeLlmModal();
    if (qPending && (S.llm.provider !== "openrouter" || S.llm.has_api_key)) {
      if (retryPair) S.messages = S.messages.filter(m => m !== retryPair[0] && m !== retryPair[1]);
      send(qPending);
    }
  } catch (e) {
    if (e.status === 401 || e.status === 403) {
      $("llmAuthBox")?.classList.remove("hidden");
      $("llmAdminPw")?.focus();
      setLlmModalMsg("Cần đăng nhập Quản trị viên (ô phía trên) trước khi lưu cấu hình API.");
    } else {
      setLlmModalMsg("Lỗi: " + e.message);
    }
  } finally {
    $("llmSaveBtn").disabled = false;
  }
};

/* ---------- khởi tạo ứng dụng ---------- */
setSidebarTab(S.sidebarTab === "sources" ? "sources" : "chats");
updateSessionHeader("Phiên tạm (không lưu)");
renderChat();
refreshAuth()
  .then(() => {
    updateSessionHeader(S.user ? "Sẵn sàng" : "Phiên tạm (không lưu)");
    return Promise.all([loadStatus(), loadDocs(), refreshLlm(), loadSessions()]);
  })
  .then(() => openSavedAccountSession())
  .catch(() => {
    if ($("connStatusLabel")) $("connStatusLabel").textContent = "Lỗi tải dữ liệu";
  });
