import * as api from "./api.js";
import { animateCounter, slidePill, staggerReveal } from "./motion.js";

const CATEGORY_LABELS = {
  rules: { text: "Quy chế", badge: "badge-blue" },
  datn: { text: "ĐATN", badge: "badge-amber" },
  dlib: { text: "Thư viện số", badge: "badge-green" },
  general: { text: "Chung", badge: "badge-neutral" },
};

const SEED_DOC_CATEGORY_FALLBACK = {
  ntu_quy_che_2026: "rules",
  ntu_datn_2026: "datn",
  ntu_dlib_guide_2026: "dlib",
};

const state = {
  authenticated: false,
  activeTab: "docs",
  selectedFile: null,
  isUploading: false,
  docs: [],
  gpaConfig: null,
  tracesSummary: null,
  traces: [],
  expandedTraceIds: new Set(),
  tracesLoaded: false,
  approvals: [],
  approvalsCounts: { total: 0, pending_count: 0, approved_count: 0, rejected_count: 0 },
  approvalsLoaded: false,
  inspectTab: "students",
  overviewDetails: { students: [], sessions: [] },
  renameTargetDocId: null,
  confirmResolve: null,
  sessionExpiredNotified: false,
};

const dom = {};

/* ==========================================================================
   Utilities & Safe Helpers
   ========================================================================== */

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function formatDateTime(isoString) {
  if (!isoString) return "—";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) return String(isoString);
  return new Intl.DateTimeFormat("vi-VN", {
    day: "2-digit",
    month: "2-digit",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(d);
}

function resolveDocCategory(doc) {
  const raw = (doc?.category || "").trim().toLowerCase();
  if (raw && CATEGORY_LABELS[raw]) return raw;
  const fallback = SEED_DOC_CATEGORY_FALLBACK[doc?.doc_id];
  return fallback || "rules";
}

function showToast(message, type = "info", durationMs = 4200) {
  if (!dom.toastContainer || !message) return;
  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;

  const dot = document.createElement("span");
  dot.className = "toast-dot";
  dot.setAttribute("aria-hidden", "true");

  const msg = document.createElement("span");
  msg.className = "toast-msg";
  msg.textContent = message;

  const closeBtn = document.createElement("button");
  closeBtn.type = "button";
  closeBtn.className = "toast-close";
  closeBtn.setAttribute("aria-label", "Đóng thông báo");
  closeBtn.textContent = "×";

  let timerId = null;
  const dismiss = () => {
    if (timerId) clearTimeout(timerId);
    toast.remove();
  };

  closeBtn.addEventListener("click", dismiss);
  toast.append(dot, msg, closeBtn);
  dom.toastContainer.appendChild(toast);

  if (durationMs > 0) {
    timerId = setTimeout(dismiss, durationMs);
  }
}

function openModal(modalId) {
  const modal = document.getElementById(modalId);
  if (!modal) return;
  modal.hidden = false;
  const target = modal.querySelector("input:not([hidden]):not([disabled]), select, button.btn-primary");
  if (target) {
    requestAnimationFrame(() => target.focus());
  }
}

function closeModal(modalId) {
  const modal = document.getElementById(modalId);
  if (!modal) return;
  modal.hidden = true;
  if (modalId === "modal-admin-confirm" && typeof state.confirmResolve === "function") {
    const resolve = state.confirmResolve;
    state.confirmResolve = null;
    resolve(false);
  }
}

function closeAllModals() {
  document.querySelectorAll(".modal-backdrop:not([hidden])").forEach((el) => {
    closeModal(el.id);
  });
}

function askConfirm({ title = "Xác nhận", message = "", confirmLabel = "Xác nhận", danger = true } = {}) {
  return new Promise((resolve) => {
    state.confirmResolve = resolve;
    dom.confirmTitle.textContent = title;
    dom.confirmMessage.textContent = message;
    dom.btnConfirmOk.textContent = confirmLabel;
    dom.btnConfirmOk.className = danger ? "btn btn-danger" : "btn btn-primary";
    openModal("modal-admin-confirm");
  });
}

/* ==========================================================================
   PIN Gate & Session Expiration Handling
   ========================================================================== */

function clearDashboardSensitiveData() {
  state.docs = [];
  state.gpaConfig = null;
  state.tracesSummary = null;
  state.traces = [];
  state.expandedTraceIds.clear();
  state.tracesLoaded = false;
  state.approvals = [];
  state.approvalsCounts = { total: 0, pending_count: 0, approved_count: 0, rejected_count: 0 };
  state.approvalsLoaded = false;
  state.overviewDetails = { students: [], sessions: [] };
  if (dom.adminDocsTbody) {
    dom.adminDocsTbody.innerHTML = "";
  }
  if (dom.adminInspectContent) {
    dom.adminInspectContent.innerHTML = "";
  }
  if (dom.adminGradeScaleTbody) {
    dom.adminGradeScaleTbody.innerHTML = "";
  }
  if (dom.adminTracesList) {
    dom.adminTracesList.innerHTML = "";
  }
  if (dom.adminApprovalsList) {
    dom.adminApprovalsList.innerHTML = "";
  }
  if (dom.adminApprovalsTabBadge) {
    dom.adminApprovalsTabBadge.hidden = true;
    dom.adminApprovalsTabBadge.textContent = "0";
  }
  if (dom.adminTraceIncludeBg) {
    dom.adminTraceIncludeBg.checked = false;
  }
  [
    dom.kpiTotalDocs,
    dom.kpiTotalChunks,
    dom.kpiTotalStudents,
    dom.kpiTotalSessions,
    dom.traceKpiCount,
    dom.traceKpiTokens,
    dom.traceKpiLatency,
    dom.traceKpiCost,
    dom.hitlKpiTotal,
    dom.hitlKpiPending,
    dom.hitlKpiApproved,
    dom.hitlKpiRejected,
  ].forEach((el) => {
    if (el) {
      el.dataset.value = "0";
      el.textContent = "0";
    }
  });
}

function showPinGate(errorMessage = "") {
  state.authenticated = false;
  closeAllModals();
  clearDashboardSensitiveData();
  dom.adminBoot.hidden = true;
  dom.adminShell.hidden = true;
  dom.adminGate.hidden = false;

  if (errorMessage) {
    dom.adminGateErrorText.textContent = errorMessage;
    dom.adminGateError.hidden = false;
  } else {
    dom.adminGateError.hidden = true;
    dom.adminGateErrorText.textContent = "";
  }

  requestAnimationFrame(() => dom.adminPinInput.focus());
}

function handleSessionExpired() {
  api.clearAdminToken();
  showPinGate("Phiên đăng nhập Giáo vụ đã hết hạn hoặc không hợp lệ. Vui lòng nhập lại mã PIN.");
  if (!state.sessionExpiredNotified) {
    state.sessionExpiredNotified = true;
    showToast("Phiên đăng nhập Giáo vụ đã hết hạn.", "warning");
  }
}

function handleAdminError(err, fallbackMsg) {
  if (err && err.status === 401) {
    handleSessionExpired();
    return true;
  }
  showToast(err?.message || fallbackMsg, "error");
  return false;
}

async function enterAuthenticatedDashboard() {
  state.authenticated = true;
  state.sessionExpiredNotified = false;
  dom.adminBoot.hidden = true;
  dom.adminGate.hidden = true;
  dom.adminShell.hidden = false;

  setActiveTab(state.activeTab, false);
  requestAnimationFrame(() => syncAllPills(true));

  await Promise.all([
    loadHealth(),
    loadStats(),
    loadOfficialDocs(),
    loadGpaConfig(),
    loadApprovals(false),
  ]);
}

async function handleLoginSubmit(event) {
  event.preventDefault();
  const pin = dom.adminPinInput.value.trim();
  if (!pin) {
    dom.adminGateErrorText.textContent = "Vui lòng nhập mã PIN Giáo vụ.";
    dom.adminGateError.hidden = false;
    dom.adminPinInput.focus();
    return;
  }

  dom.adminGateError.hidden = true;
  dom.btnAdminLoginSubmit.disabled = true;
  dom.btnAdminLoginSubmit.textContent = "Đang xác thực...";

  try {
    await api.adminLogin(pin);
    dom.adminPinInput.value = "";
    dom.adminPinInput.type = "password";
    await enterAuthenticatedDashboard();
    showToast("Đăng nhập Cổng Giáo vụ thành công.", "success");
  } catch (err) {
    dom.adminGateErrorText.textContent = err?.message || "Đăng nhập Giáo vụ thất bại.";
    dom.adminGateError.hidden = false;
    dom.adminPinInput.focus();
  } finally {
    dom.btnAdminLoginSubmit.disabled = false;
    dom.btnAdminLoginSubmit.textContent = "Đăng nhập Cổng Giáo vụ";
  }
}

async function handleLogout() {
  dom.btnAdminLogout.disabled = true;
  try {
    await api.adminLogout();
  } catch {
    api.clearAdminToken();
  } finally {
    dom.btnAdminLogout.disabled = false;
    showPinGate();
    showToast("Đã đăng xuất phiên Giáo vụ.", "info");
  }
}

/* ==========================================================================
   System Health Pill & KPIs
   ========================================================================== */

function renderHealthPill(health) {
  const isHealthy = health?.status === "healthy" && health?.database === "connected";
  const dbLabel = health?.database === "connected" ? "MongoDB: OK" : "MongoDB: Lỗi";
  const vecBackend = health?.vector_store?.backend || "mongodb";
  const vecStatus = health?.vector_store?.status || "unknown";
  const keys = Number(health?.gemini_keys_available ?? 0);

  dom.adminHealthPill.classList.toggle("is-healthy", isHealthy);
  dom.adminHealthPill.classList.toggle("is-degraded", !isHealthy);
  dom.adminHealthText.textContent = `${dbLabel} · ${vecBackend} (${vecStatus}) · ${keys} keys`;
}

async function loadHealth(notifyOnRefresh = false) {
  try {
    const data = await api.getHealth();
    renderHealthPill(data);
    if (notifyOnRefresh) {
      showToast("Đã cập nhật tình trạng hệ thống.", "success");
    }
  } catch (err) {
    if (err && err.payload && typeof err.payload === "object") {
      renderHealthPill(err.payload);
      if (notifyOnRefresh) {
        showToast("Hệ thống đang ở trạng thái suy giảm (degraded).", "warning");
      }
      return;
    }
    dom.adminHealthPill.classList.remove("is-healthy");
    dom.adminHealthPill.classList.add("is-degraded");
    dom.adminHealthText.textContent = "Không kiểm tra được /health";
  }
}

async function loadStats() {
  try {
    const stats = await api.getAdminStats();
    if (!state.authenticated) return;
    animateCounter(dom.kpiTotalDocs, Number(stats?.total_documents ?? 0));
    animateCounter(dom.kpiTotalChunks, Number(stats?.total_chunks ?? 0));
    animateCounter(dom.kpiTotalStudents, Number(stats?.total_students ?? 0));
    animateCounter(dom.kpiTotalSessions, Number(stats?.total_sessions ?? 0));
  } catch (err) {
    handleAdminError(err, "Không thể tải thống kê hệ thống.");
  }
}

/* ==========================================================================
   Inspect Modal (Students & Sessions)
   ========================================================================== */

function setInspectTab(nextTab, animate = true) {
  state.inspectTab = nextTab === "sessions" ? "sessions" : "students";
  dom.adminInspectTabs.querySelectorAll(".admin-inspect-tab-btn").forEach((btn) => {
    const active = btn.dataset.inspect === state.inspectTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });

  const target = dom.adminInspectTabs.querySelector(`.admin-inspect-tab-btn[data-inspect="${state.inspectTab}"]`);
  if (target) {
    slidePill(dom.adminInspectPill, target, !animate);
  }
  renderInspectTable();
}

function renderInspectTable() {
  const query = (dom.adminInspectSearch.value || "").trim().toLowerCase();

  if (state.inspectTab === "students") {
    const rows = (state.overviewDetails.students || []).filter((st) => {
      if (!query) return true;
      const hay = `${st.student_id || ""} ${st.full_name || ""} ${st.faculty || ""}`.toLowerCase();
      return hay.includes(query);
    });
    dom.adminInspectCount.textContent = `${rows.length} sinh viên`;

    if (!rows.length) {
      dom.adminInspectContent.innerHTML = `<div class="admin-table-empty">Không có sinh viên nào khớp điều kiện lọc.</div>`;
      return;
    }

    const bodyHtml = rows
      .map(
        (st) => `
          <tr>
            <td class="mono-num"><strong>${escapeHtml(st.student_id)}</strong></td>
            <td>${escapeHtml(st.full_name || "—")}</td>
            <td>${escapeHtml(st.faculty || "—")}</td>
            <td class="mono-num">${escapeHtml(formatDateTime(st.last_active))}</td>
          </tr>
        `
      )
      .join("");

    dom.adminInspectContent.innerHTML = `
      <div class="table-scroll-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>MSSV</th>
              <th>Họ và tên</th>
              <th>Khoa / Ngành</th>
              <th>Hoạt động gần nhất</th>
            </tr>
          </thead>
          <tbody>${bodyHtml}</tbody>
        </table>
      </div>
    `;
  } else {
    const rows = (state.overviewDetails.sessions || []).filter((sess) => {
      if (!query) return true;
      const hay = `${sess.title || ""} ${sess.student_id || ""} ${sess.session_id || ""}`.toLowerCase();
      return hay.includes(query);
    });
    dom.adminInspectCount.textContent = `${rows.length} phiên tư vấn`;

    if (!rows.length) {
      dom.adminInspectContent.innerHTML = `<div class="admin-table-empty">Không có phiên tư vấn nào khớp điều kiện lọc.</div>`;
      return;
    }

    const bodyHtml = rows
      .map(
        (sess) => `
          <tr>
            <td>
              <div class="admin-doc-title-main">${escapeHtml(sess.title || "Cuộc trò chuyện mới")}</div>
              <div class="admin-doc-filename mono-num">${escapeHtml(sess.session_id)}</div>
            </td>
            <td class="mono-num">${escapeHtml(sess.student_id || "Khách")}</td>
            <td class="mono-num">${Number(sess.message_count ?? 0)}</td>
            <td class="mono-num">${escapeHtml(formatDateTime(sess.updated_at))}</td>
          </tr>
        `
      )
      .join("");

    dom.adminInspectContent.innerHTML = `
      <div class="table-scroll-wrap">
        <table class="data-table">
          <thead>
            <tr>
              <th>Tiêu đề phiên</th>
              <th>MSSV</th>
              <th>Số tin nhắn</th>
              <th>Cập nhật</th>
            </tr>
          </thead>
          <tbody>${bodyHtml}</tbody>
        </table>
      </div>
    `;
  }
}

async function openInspectModal(initialTab = "students") {
  openModal("modal-admin-inspect");
  dom.adminInspectSearch.value = "";
  setInspectTab(initialTab, false);
  dom.adminInspectContent.innerHTML = `
    <div style="display:flex; flex-direction:column; gap:10px; padding:12px 0;">
      <div class="skeleton-line" style="width:100%; height:24px;"></div>
      <div class="skeleton-line" style="width:88%; height:24px;"></div>
      <div class="skeleton-line" style="width:94%; height:24px;"></div>
    </div>
  `;

  try {
    const data = await api.getAdminOverviewDetails(50);
    if (!state.authenticated) return;
    state.overviewDetails = {
      students: Array.isArray(data?.students) ? data.students : [],
      sessions: Array.isArray(data?.sessions) ? data.sessions : [],
    };
    renderInspectTable();
    requestAnimationFrame(() => setInspectTab(state.inspectTab, true));
  } catch (err) {
    if (!handleAdminError(err, "Không tải được danh sách chi tiết.")) {
      dom.adminInspectContent.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err?.message || "Lỗi tải dữ liệu.")}</div>`;
    }
  }
}

/* ==========================================================================
   Main Tabs & Pill Sync
   ========================================================================== */

function syncAllPills(immediate = true) {
  const activeMainTab = dom.adminTabs?.querySelector(".admin-tab-btn.is-active");
  if (activeMainTab) {
    slidePill(dom.adminTabPill, activeMainTab, immediate);
  }
  const activeInspectTab = dom.adminInspectTabs?.querySelector(".admin-inspect-tab-btn.is-active");
  if (activeInspectTab && !document.getElementById("modal-admin-inspect")?.hidden) {
    slidePill(dom.adminInspectPill, activeInspectTab, immediate);
  }
}

function setActiveTab(tabName, animate = true) {
  const allowed = ["docs", "gpa", "traces", "approvals"];
  state.activeTab = allowed.includes(tabName) ? tabName : "docs";
  dom.adminTabs.querySelectorAll(".admin-tab-btn").forEach((btn) => {
    const active = btn.dataset.tab === state.activeTab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", active ? "true" : "false");
  });

  const targetBtn = dom.adminTabs.querySelector(`.admin-tab-btn[data-tab="${state.activeTab}"]`);
  if (targetBtn) {
    slidePill(dom.adminTabPill, targetBtn, !animate);
  }

  dom.panelDocs.hidden = state.activeTab !== "docs";
  dom.panelGpa.hidden = state.activeTab !== "gpa";
  if (dom.panelTraces) {
    dom.panelTraces.hidden = state.activeTab !== "traces";
  }
  if (dom.panelApprovals) {
    dom.panelApprovals.hidden = state.activeTab !== "approvals";
  }

  const activePanel =
    state.activeTab === "gpa"
      ? dom.panelGpa
      : state.activeTab === "traces"
        ? dom.panelTraces
        : state.activeTab === "approvals"
          ? dom.panelApprovals
          : dom.panelDocs;

  if (animate && activePanel) {
    staggerReveal(activePanel.querySelectorAll(".admin-panel, .admin-trace-kpi-card"));
  }
  if (state.activeTab === "gpa" && !state.gpaConfig) {
    loadGpaConfig();
  }
  if (state.activeTab === "traces" && !state.tracesLoaded) {
    loadTraces();
  }
  if (state.activeTab === "approvals" && !state.approvalsLoaded) {
    loadApprovals();
  }
}

/* ==========================================================================
   Tab 1 — Official Documents Repository
   ========================================================================== */

function setSelectedFile(file) {
  state.selectedFile = file || null;
  if (state.selectedFile) {
    dom.adminDropzone.classList.add("has-file");
    dom.adminSelectedFileName.textContent = state.selectedFile.name;
    dom.adminSelectedFile.hidden = false;
    dom.btnAdminUpload.disabled = state.isUploading;
  } else {
    dom.adminDropzone.classList.remove("has-file");
    dom.adminSelectedFileName.textContent = "";
    dom.adminSelectedFile.hidden = true;
    dom.btnAdminUpload.disabled = true;
  }
}

function setUploadBusy(busy, message = "") {
  state.isUploading = busy;
  dom.btnAdminUpload.disabled = busy || !state.selectedFile;
  dom.btnAdminOcr.disabled = busy;
  dom.btnAdminRestoreSeed.disabled = busy;
  dom.adminUploadStatusText.textContent = message;
  dom.adminUploadStatus.hidden = !message;
}

async function handleOfficialUpload(isCameraOcr = false, explicitFile = null) {
  const file = explicitFile || state.selectedFile;
  if (!file) {
    showToast("Vui lòng chọn hoặc kéo thả tệp quy chế trước khi tải lên.", "warning");
    return;
  }

  const title = dom.adminDocTitle.value.trim() || null;
  const category = dom.adminDocCategory.value || "rules";

  setUploadBusy(true, isCameraOcr ? "Đang chạy OCR nhận diện ảnh..." : "Đang trích xuất & lập chỉ mục vector...");
  try {
    const fn = isCameraOcr ? api.scanCameraDocument : api.uploadDocument;
    const res = await fn({
      file,
      title,
      scope: "official",
      category,
      admin: true,
    });
    setSelectedFile(null);
    dom.adminDocTitle.value = "";
    await Promise.all([loadOfficialDocs(), loadStats()]);
    showToast(
      `Đã nạp "${res?.extra_info?.title || res?.filename || file.name}" (${res?.total_chunks ?? 0} đoạn trích).`,
      "success",
      5000
    );
  } catch (err) {
    handleAdminError(err, "Tải lên văn bản quy chế thất bại.");
  } finally {
    setUploadBusy(false, "");
  }
}

async function handleRestoreSeed() {
  const ok = await askConfirm({
    title: "Khôi phục 3 quy chế gốc NTU?",
    message: "Hệ thống sẽ đọc lại 3 tệp quy chế gốc (Quy chế đào tạo, ĐATN, Thư viện số DLib) và đồng bộ lại chỉ mục vector.",
    confirmLabel: "Khôi phục ngay",
    danger: false,
  });
  if (!ok) return;

  setUploadBusy(true, "Đang khôi phục 3 văn bản quy chế gốc NTU...");
  try {
    const res = await api.restoreSeedDocuments();
    await Promise.all([loadOfficialDocs(), loadStats()]);
    showToast(res?.message || "Đã khôi phục 3 quy chế gốc NTU thành công.", "success", 5000);
  } catch (err) {
    handleAdminError(err, "Không thể khôi phục quy chế gốc NTU.");
  } finally {
    setUploadBusy(false, "");
  }
}

async function loadOfficialDocs() {
  dom.adminDocsTbody.innerHTML = `
    <tr>
      <td colspan="5">
        <div style="display:flex; flex-direction:column; gap:8px; padding:6px 0;">
          <div class="skeleton-line" style="width:92%;"></div>
          <div class="skeleton-line" style="width:76%;"></div>
        </div>
      </td>
    </tr>
  `;

  try {
    const list = await api.listDocuments({ scope: "official" });
    if (!state.authenticated) return;
    state.docs = Array.isArray(list) ? list : [];
    renderOfficialDocsTable();
  } catch (err) {
    if (!handleAdminError(err, "Không tải được danh mục quy chế.")) {
      dom.adminDocsTbody.innerHTML = `<tr><td colspan="5" class="admin-table-empty">${escapeHtml(err?.message || "Lỗi tải danh mục.")}</td></tr>`;
    }
  }
}

function renderOfficialDocsTable() {
  const q = (dom.adminDocSearch.value || "").trim().toLowerCase();
  const catFilter = dom.adminDocFilterCategory.value || "all";

  const filtered = state.docs.filter((doc) => {
    const cat = resolveDocCategory(doc);
    if (catFilter !== "all" && cat !== catFilter) return false;
    if (!q) return true;
    const hay = `${doc.title || ""} ${doc.filename || ""} ${doc.doc_id || ""}`.toLowerCase();
    return hay.includes(q);
  });

  dom.adminDocsCount.textContent = `${filtered.length} / ${state.docs.length} văn bản`;

  if (!filtered.length) {
    dom.adminDocsTbody.innerHTML = `
      <tr>
        <td colspan="5" class="admin-table-empty">Không tìm thấy văn bản quy chế nào phù hợp.</td>
      </tr>
    `;
    return;
  }

  dom.adminDocsTbody.innerHTML = "";
  for (const doc of filtered) {
    const catKey = resolveDocCategory(doc);
    const catMeta = CATEGORY_LABELS[catKey] || CATEGORY_LABELS.rules;
    const isProtected = Boolean(doc.is_protected_seed);
    const displayTitle = doc.title || doc.filename || doc.doc_id;

    const tr = document.createElement("tr");
    tr.dataset.docId = doc.doc_id;
    tr.dataset.docTitle = displayTitle;
    tr.dataset.protected = isProtected ? "1" : "0";

    const tdTitle = document.createElement("td");
    tdTitle.innerHTML = `
      <div class="admin-doc-title-cell">
        <span class="admin-doc-title-main">${escapeHtml(displayTitle)}</span>
        <span class="admin-doc-filename mono-num">${escapeHtml(doc.filename || doc.doc_id)}</span>
      </div>
    `;

    const tdCat = document.createElement("td");
    tdCat.innerHTML = `<span class="badge ${catMeta.badge}">${escapeHtml(catMeta.text)}</span>`;

    const tdChunks = document.createElement("td");
    tdChunks.innerHTML = `<span class="badge badge-neutral mono-num">${Number(doc.total_chunks ?? 0)} đoạn</span>`;

    const tdAuth = document.createElement("td");
    tdAuth.innerHTML = isProtected
      ? `<span class="badge badge-blue" title="Tài liệu hạt giống hệ thống được bảo vệ"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" width="12" height="12" aria-hidden="true"><rect x="3" y="11" width="18" height="11" rx="2" ry="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/></svg>Hệ thống</span>`
      : `<span class="badge badge-neutral">Bổ sung</span>`;

    const tdActions = document.createElement("td");
    const deleteTitleAttr = isProtected
      ? "Văn bản quy chế gốc hệ thống được bảo vệ, không thể xóa"
      : "Xóa văn bản quy chế này";
    tdActions.innerHTML = `
      <div class="admin-row-actions">
        <button type="button" class="btn btn-sm btn-secondary" data-doc-row-action="view">Xem</button>
        <button type="button" class="btn btn-sm btn-ghost" data-doc-row-action="rename">Đổi tên</button>
        <button
          type="button"
          class="btn btn-sm btn-danger-ghost"
          data-doc-row-action="delete"
          title="${escapeHtml(deleteTitleAttr)}"
          ${isProtected ? "disabled" : ""}
        >Xóa</button>
      </div>
    `;

    tr.append(tdTitle, tdCat, tdChunks, tdAuth, tdActions);
    dom.adminDocsTbody.appendChild(tr);
  }
}

async function handleDocsTableClick(event) {
  const btn = event.target.closest("[data-doc-row-action]");
  const row = event.target.closest("tr[data-doc-id]");
  if (!btn || !row) return;

  const docId = row.dataset.docId;
  const docTitle = row.dataset.docTitle || docId;
  const isProtected = row.dataset.protected === "1";
  const action = btn.dataset.docRowAction;

  if (action === "view") {
    dom.adminDetailTitle.textContent = docTitle;
    dom.adminDetailCategory.textContent = "Đang tải...";
    dom.adminDetailFilename.textContent = docId;
    dom.adminDetailChunks.textContent = "";
    dom.adminDetailContent.textContent = "Đang tải nội dung văn bản...";
    dom.adminDetailFileLink.hidden = true;
    openModal("modal-admin-doc-detail");

    try {
      const detail = await api.getDocumentDetail(docId, null, { admin: true });
      const catMeta = CATEGORY_LABELS[detail?.category] || CATEGORY_LABELS[SEED_DOC_CATEGORY_FALLBACK[docId]] || CATEGORY_LABELS.rules;
      dom.adminDetailTitle.textContent = detail?.title || docTitle;
      dom.adminDetailCategory.textContent = catMeta.text;
      dom.adminDetailCategory.className = `badge ${catMeta.badge}`;
      dom.adminDetailFilename.textContent = detail?.filename || docId;
      dom.adminDetailChunks.textContent = `${detail?.total_chunks ?? 0} đoạn trích`;
      dom.adminDetailContent.textContent = detail?.content || "(Chưa có văn bản trích xuất)";

      if (detail?.has_file) {
        dom.adminDetailFileLink.href = api.getDocumentFileUrl(docId);
        dom.adminDetailFileLink.hidden = false;
      }
    } catch (err) {
      closeModal("modal-admin-doc-detail");
      handleAdminError(err, "Không đọc được nội dung văn bản.");
    }
  } else if (action === "rename") {
    state.renameTargetDocId = docId;
    dom.adminRenameInput.value = docTitle;
    openModal("modal-admin-rename");
  } else if (action === "delete") {
    if (isProtected) {
      showToast("Văn bản hạt giống hệ thống được bảo vệ và không thể xóa.", "warning");
      return;
    }
    const ok = await askConfirm({
      title: "Xóa văn bản quy chế?",
      message: `Xóa vĩnh viễn "${docTitle}" và toàn bộ vector chunks liên quan khỏi hệ thống?`,
      confirmLabel: "Xóa văn bản",
      danger: true,
    });
    if (!ok) return;

    try {
      const res = await api.deleteDocument(docId, null, { admin: true });
      await Promise.all([loadOfficialDocs(), loadStats()]);
      showToast(res?.message || "Đã xóa văn bản quy chế.", "success");
    } catch (err) {
      handleAdminError(err, "Không thể xóa văn bản quy chế.");
    }
  }
}

async function handleRenameSubmit(event) {
  event.preventDefault();
  const docId = state.renameTargetDocId;
  const newTitle = dom.adminRenameInput.value.trim();
  if (!docId || !newTitle) {
    showToast("Tiêu đề mới không được để trống.", "warning");
    return;
  }

  dom.btnAdminRenameSubmit.disabled = true;
  dom.btnAdminRenameSubmit.textContent = "Đang lưu...";
  try {
    await api.updateDocumentTitle(docId, newTitle, null, { admin: true });
    closeModal("modal-admin-rename");
    state.renameTargetDocId = null;
    await loadOfficialDocs();
    showToast("Đã cập nhật tiêu đề văn bản.", "success");
  } catch (err) {
    handleAdminError(err, "Không thể đổi tên văn bản.");
  } finally {
    dom.btnAdminRenameSubmit.disabled = false;
    dom.btnAdminRenameSubmit.textContent = "Lưu tiêu đề";
  }
}

/* ==========================================================================
   Tab 2 — GPA & Scholarship Configuration
   ========================================================================== */

const GRADE_SCALE_FIELDS = [
  { field: "grade", idPrefix: "gpa-scale-grade", labelPrefix: "Điểm chữ" },
  { field: "min_score10", idPrefix: "gpa-scale-min", labelPrefix: "Điểm tối thiểu thang 10" },
  { field: "max_score10", idPrefix: "gpa-scale-max", labelPrefix: "Điểm tối đa thang 10" },
  { field: "gpa4", idPrefix: "gpa-scale-gpa4", labelPrefix: "Điểm thang 4" },
  { field: "label", idPrefix: "gpa-scale-label", labelPrefix: "Nhãn xếp loại" },
];

function reindexGradeScaleRows() {
  const rows = dom.adminGradeScaleTbody.querySelectorAll("tr");
  rows.forEach((tr, idx) => {
    const rowNum = idx + 1;
    for (const { field, idPrefix, labelPrefix } of GRADE_SCALE_FIELDS) {
      const input = tr.querySelector(`[data-field="${field}"]`);
      if (!input) continue;
      input.id = `${idPrefix}-${idx}`;
      input.name = `grade_scale[${idx}][${field}]`;
      input.setAttribute("aria-label", `${labelPrefix} dòng ${rowNum}`);
    }
    const rmBtn = tr.querySelector("[data-grade-remove]");
    if (rmBtn) {
      rmBtn.setAttribute("aria-label", `Xóa bậc điểm dòng ${rowNum}`);
    }
  });
}

function renderGradeScaleRows(scaleList) {
  dom.adminGradeScaleTbody.innerHTML = "";
  (scaleList || []).forEach((item, idx) => {
    appendGradeScaleRow(item, idx);
  });
}

function appendGradeScaleRow(
  item = { grade: "", min_score10: 0, max_score10: 10, gpa4: 0, label: "" },
  explicitIdx = null
) {
  const idx = Number.isInteger(explicitIdx)
    ? explicitIdx
    : dom.adminGradeScaleTbody.querySelectorAll("tr").length;
  const rowNum = idx + 1;
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input id="gpa-scale-grade-${idx}" name="grade_scale[${idx}][grade]" type="text" class="form-input admin-grade-input admin-grade-num" data-field="grade" maxlength="8" autocomplete="off" aria-label="Điểm chữ dòng ${rowNum}" value="${escapeHtml(item.grade)}" placeholder="A+" /></td>
    <td><input id="gpa-scale-min-${idx}" name="grade_scale[${idx}][min_score10]" type="number" class="form-input mono-num admin-grade-num" data-field="min_score10" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm tối thiểu thang 10 dòng ${rowNum}" value="${escapeHtml(item.min_score10)}" /></td>
    <td><input id="gpa-scale-max-${idx}" name="grade_scale[${idx}][max_score10]" type="number" class="form-input mono-num admin-grade-num" data-field="max_score10" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm tối đa thang 10 dòng ${rowNum}" value="${escapeHtml(item.max_score10)}" /></td>
    <td><input id="gpa-scale-gpa4-${idx}" name="grade_scale[${idx}][gpa4]" type="number" class="form-input mono-num admin-grade-num" data-field="gpa4" min="0" max="4" step="0.1" autocomplete="off" aria-label="Điểm thang 4 dòng ${rowNum}" value="${escapeHtml(item.gpa4)}" /></td>
    <td><input id="gpa-scale-label-${idx}" name="grade_scale[${idx}][label]" type="text" class="form-input admin-grade-input" data-field="label" maxlength="60" autocomplete="off" aria-label="Nhãn xếp loại dòng ${rowNum}" value="${escapeHtml(item.label)}" placeholder="Nhãn xếp loại" /></td>
    <td>
      <button type="button" class="icon-btn" data-grade-remove="1" title="Xóa bậc điểm" aria-label="Xóa bậc điểm dòng ${rowNum}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    </td>
  `;
  dom.adminGradeScaleTbody.appendChild(tr);
}

function populateGpaForm(cfg) {
  state.gpaConfig = cfg;
  dom.adminGpaUpdated.textContent = cfg?.updated_at
    ? `Cập nhật lần cuối: ${formatDateTime(cfg.updated_at)}`
    : "Cấu hình chuẩn Đại học Nguyễn Trãi";

  dom.gpaProcessWeight.value = Number(cfg?.process_weight ?? 40);
  dom.gpaFinalWeight.value = Number(cfg?.final_weight ?? 60);

  renderGradeScaleRows(cfg?.grade_scale || []);

  const rules = cfg?.scholarship_rules || {};
  dom.ruleMinCredits.value = Number(rules.min_credits ?? 15);
  dom.ruleTrungBinhGpa.value = Number(rules.trung_binh_gpa ?? 2.0);
  dom.ruleXsGpa.value = Number(rules.xuat_sac_gpa ?? 3.6);
  dom.ruleXsDrl.value = Number(rules.xuat_sac_drl ?? 90);
  dom.ruleXsReward.value = rules.xuat_sac_reward ?? "120% học phí";
  dom.ruleGioiGpa.value = Number(rules.gioi_gpa ?? 3.2);
  dom.ruleGioiDrl.value = Number(rules.gioi_drl ?? 80);
  dom.ruleGioiReward.value = rules.gioi_reward ?? "100% học phí";
  dom.ruleKhaGpa.value = Number(rules.kha_gpa ?? 2.5);
  dom.ruleKhaDrl.value = Number(rules.kha_drl ?? 80);
  dom.ruleKhaReward.value = rules.kha_reward ?? "80% học phí";
  dom.ruleWarnSem1.value = Number(rules.warning_gpa_sem1 ?? 0.8);
  dom.ruleWarnNext.value = Number(rules.warning_gpa_next ?? 1.0);
  dom.ruleWarnF.value = Number(rules.warning_max_f_credits ?? 24);
  if (dom.proactiveDatnDeadline) {
    dom.proactiveDatnDeadline.value = cfg?.datn_deadline || "";
  }
  if (dom.proactiveGpaWarning) {
    dom.proactiveGpaWarning.value = Number(cfg?.gpa_warning_threshold ?? 2.0);
  }

  validateWeightsRealTime();
}

function validateWeightsRealTime() {
  const pw = Number.parseInt(dom.gpaProcessWeight.value || "0", 10);
  const fw = Number.parseInt(dom.gpaFinalWeight.value || "0", 10);
  const validNums = Number.isFinite(pw) && Number.isFinite(fw) && pw >= 0 && fw >= 0;
  const sum = validNums ? pw + fw : 0;
  const is100 = validNums && sum === 100;

  dom.adminWeightSumBadge.textContent = `Tổng: ${sum}%`;
  dom.adminWeightSumBadge.className = is100 ? "badge badge-green mono-num" : "badge badge-red mono-num";
  dom.gpaProcessWeight.classList.toggle("is-error", !is100);
  dom.gpaFinalWeight.classList.toggle("is-error", !is100);

  if (!is100) {
    dom.adminWeightErrorText.textContent = `Tổng trọng số hiện tại là ${sum}%. Điểm quá trình và điểm thi phải cộng lại đúng bằng 100%.`;
    dom.adminWeightError.hidden = false;
  } else {
    dom.adminWeightError.hidden = true;
    dom.adminWeightErrorText.textContent = "";
  }

  dom.btnAdminGpaSave.disabled = !is100;
  return is100;
}

function collectGpaPayload() {
  const gradeRows = [];
  dom.adminGradeScaleTbody.querySelectorAll("tr").forEach((tr) => {
    const grade = (tr.querySelector('[data-field="grade"]')?.value || "").trim();
    const minScore = parseFloat(tr.querySelector('[data-field="min_score10"]')?.value || "0");
    const maxScore = parseFloat(tr.querySelector('[data-field="max_score10"]')?.value || "0");
    const gpa4 = parseFloat(tr.querySelector('[data-field="gpa4"]')?.value || "0");
    const label = (tr.querySelector('[data-field="label"]')?.value || "").trim();
    if (grade) {
      gradeRows.push({
        grade,
        min_score10: Number.isFinite(minScore) ? minScore : 0,
        max_score10: Number.isFinite(maxScore) ? maxScore : 0,
        gpa4: Number.isFinite(gpa4) ? gpa4 : 0,
        label: label || grade,
      });
    }
  });

  const rawDeadline = (dom.proactiveDatnDeadline?.value || "").trim();
  const parsedWarnGpa = parseFloat(dom.proactiveGpaWarning?.value || "");

  return {
    config_id: "ntu_gpa_config",
    process_weight: parseInt(dom.gpaProcessWeight.value, 10),
    final_weight: parseInt(dom.gpaFinalWeight.value, 10),
    grade_scale: gradeRows,
    datn_deadline: rawDeadline || null,
    datn_warn_days: Number(state.gpaConfig?.datn_warn_days ?? 30),
    gpa_warning_threshold: Number.isFinite(parsedWarnGpa) ? parsedWarnGpa : 2.0,
    gpa_datn_min: Number(state.gpaConfig?.gpa_datn_min ?? 2.0),
    scholarship_rules: {
      min_credits: parseInt(dom.ruleMinCredits.value || "15", 10),
      trung_binh_gpa: parseFloat(dom.ruleTrungBinhGpa.value || "2.0"),
      xuat_sac_gpa: parseFloat(dom.ruleXsGpa.value || "3.6"),
      xuat_sac_drl: parseInt(dom.ruleXsDrl.value || "90", 10),
      xuat_sac_reward: (dom.ruleXsReward.value || "120% học phí").trim(),
      gioi_gpa: parseFloat(dom.ruleGioiGpa.value || "3.2"),
      gioi_drl: parseInt(dom.ruleGioiDrl.value || "80", 10),
      gioi_reward: (dom.ruleGioiReward.value || "100% học phí").trim(),
      kha_gpa: parseFloat(dom.ruleKhaGpa.value || "2.5"),
      kha_drl: parseInt(dom.ruleKhaDrl.value || "80", 10),
      kha_reward: (dom.ruleKhaReward.value || "80% học phí").trim(),
      warning_gpa_sem1: parseFloat(dom.ruleWarnSem1.value || "0.8"),
      warning_gpa_next: parseFloat(dom.ruleWarnNext.value || "1.0"),
      warning_max_f_credits: parseInt(dom.ruleWarnF.value || "24", 10),
    },
  };
}

async function loadGpaConfig() {
  try {
    const cfg = await api.getGpaConfig();
    if (!state.authenticated) return;
    populateGpaForm(cfg);
  } catch (err) {
    handleAdminError(err, "Không tải được cấu hình GPA & Học bổng.");
  }
}

async function handleSaveGpaConfig() {
  if (!validateWeightsRealTime()) {
    showToast("Tổng trọng số điểm quá trình và điểm thi phải bằng 100%.", "warning");
    return;
  }

  const payload = collectGpaPayload();
  if (!payload.grade_scale.length) {
    showToast("Bảng quy đổi thang điểm không được để trống.", "warning");
    return;
  }

  dom.btnAdminGpaSave.disabled = true;
  dom.btnAdminGpaSave.textContent = "Đang lưu...";
  try {
    const saved = await api.updateGpaConfig(payload);
    populateGpaForm(saved);
    showToast("Đã lưu cấu hình GPA & Học bổng mới.", "success");
  } catch (err) {
    handleAdminError(err, "Không thể lưu cấu hình GPA.");
  } finally {
    dom.btnAdminGpaSave.textContent = "Lưu cấu hình";
    validateWeightsRealTime();
  }
}

async function handleResetGpaConfig() {
  const ok = await askConfirm({
    title: "Khôi phục công thức GPA mặc định?",
    message: "Toàn bộ trọng số (40/60), bảng quy đổi 8 bậc điểm và ngưỡng học bổng sẽ trở về chuẩn Quy chế NTU.",
    confirmLabel: "Khôi phục mặc định",
    danger: true,
  });
  if (!ok) return;

  dom.btnAdminGpaReset.disabled = true;
  try {
    const resetCfg = await api.resetGpaConfig();
    populateGpaForm(resetCfg);
    showToast("Đã khôi phục cấu hình GPA về chuẩn mặc định NTU.", "success");
  } catch (err) {
    handleAdminError(err, "Không thể khôi phục cấu hình GPA.");
  } finally {
    dom.btnAdminGpaReset.disabled = false;
  }
}

/* ==========================================================================
   Tab 3 — OpenTelemetry Traces & Observability Waterfall
   ========================================================================== */

function getStageBadgeClass(spanName, status) {
  if (status === "ERROR") return "is-error";
  const key = String(spanName || "").toLowerCase();
  if (key.includes("router")) return "is-router";
  if (key.includes("guardrail")) return "is-guardrail";
  if (key.includes("vector")) return "is-vector";
  if (key.includes("rerank")) return "is-rerank";
  if (key.includes("tool")) return "is-tool";
  if (key.includes("cache")) return "is-cache";
  if (key.includes("llm")) return "is-llm";
  if (key.includes("ocr")) return "is-ocr";
  return "is-root";
}

function computeSpanDepthMap(spans) {
  const byId = new Map();
  for (const sp of spans || []) {
    byId.set(sp.span_id, sp);
  }
  const depthMap = new Map();
  const resolveDepth = (sp, visited = new Set()) => {
    if (!sp || !sp.span_id) return 0;
    if (depthMap.has(sp.span_id)) return depthMap.get(sp.span_id);
    if (!sp.parent_span_id || !byId.has(sp.parent_span_id) || visited.has(sp.span_id)) {
      depthMap.set(sp.span_id, 0);
      return 0;
    }
    visited.add(sp.span_id);
    const parentDepth = resolveDepth(byId.get(sp.parent_span_id), visited);
    const d = Math.min(4, parentDepth + 1);
    depthMap.set(sp.span_id, d);
    return d;
  };
  for (const sp of spans || []) {
    resolveDepth(sp);
  }
  return depthMap;
}

function renderTracesSummary(summary) {
  if (!summary) return;
  const totalTraces = Number(summary.total_traces ?? 0);
  const totalTokens = Number(summary.total_tokens ?? 0);
  const inTok = Number(summary.total_input_tokens ?? 0);
  const outTok = Number(summary.total_output_tokens ?? 0);
  const cachedTok = Number(summary.total_cached_tokens ?? 0);
  const avgLatency = Number(summary.avg_latency_ms ?? 0);
  const totalCost = Number(summary.total_estimated_cost_usd ?? 0);
  const errCount = Number(summary.error_count ?? 0);

  animateCounter(dom.traceKpiCount, totalTraces);
  animateCounter(dom.traceKpiTokens, totalTokens);
  animateCounter(dom.traceKpiLatency, avgLatency, " ms", 1);
  animateCounter(dom.traceKpiCost, totalCost, " USD", 5);

  if (dom.traceKpiErrors) {
    dom.traceKpiErrors.textContent = `${errCount} lượt phát sinh lỗi`;
  }
  if (dom.traceKpiTokensSub) {
    const fmt = (n) => new Intl.NumberFormat("vi-VN").format(n);
    dom.traceKpiTokensSub.textContent = `In: ${fmt(inTok)} · Out: ${fmt(outTok)} · Cached: ${fmt(cachedTok)}`;
  }
  if (dom.adminTraceExporterBadge) {
    if (!summary.otel_enabled) {
      dom.adminTraceExporterBadge.textContent = "Telemetry đang tắt";
      dom.adminTraceExporterBadge.className = "badge badge-neutral";
    } else if (summary.otlp_configured) {
      dom.adminTraceExporterBadge.textContent = "Local JSONL + OTLP";
      dom.adminTraceExporterBadge.className = "badge badge-green";
    } else {
      dom.adminTraceExporterBadge.textContent = "Local JSONL (0 Cloud)";
      dom.adminTraceExporterBadge.className = "badge badge-blue";
    }
  }
}

function renderSpanAttributesPills(attrs) {
  if (!attrs || typeof attrs !== "object") return "";
  const skip = new Set(["request_id", "stage", "event"]);
  const entries = Object.entries(attrs).filter(([k, v]) => !skip.has(k) && v !== "" && v !== null && v !== undefined);
  if (!entries.length) return "";
  return entries
    .slice(0, 6)
    .map(([k, v]) => {
      const displayVal = Array.isArray(v) ? v.join(", ") : String(v);
      return `<span class="trace-attr-chip mono-num"><strong>${escapeHtml(k)}:</strong> ${escapeHtml(displayVal)}</span>`;
    })
    .join("");
}

function renderTraceWaterfall(trace) {
  const spans = Array.isArray(trace.spans) ? trace.spans : [];
  if (!spans.length) {
    return `<div class="admin-table-empty">Không có span chi tiết trong lượt trace này.</div>`;
  }

  let maxSpanEnd = Number(trace.duration_ms ?? 0);
  for (const sp of spans) {
    const spanEnd = Number(sp.offset_ms ?? 0) + Number(sp.duration_ms ?? 0);
    if (spanEnd > maxSpanEnd) maxSpanEnd = spanEnd;
  }
  const safeTotal = Math.max(maxSpanEnd, 0.1);
  const depthMap = computeSpanDepthMap(spans);

  const rowsHtml = spans
    .map((sp) => {
      const depth = depthMap.get(sp.span_id) || 0;
      const offsetMs = Math.max(0, Number(sp.offset_ms ?? 0));
      const durMs = Math.max(0, Number(sp.duration_ms ?? 0));
      const leftPct = Math.min(98, (offsetMs / safeTotal) * 100);
      const rawWidthPct = (durMs / safeTotal) * 100;
      const widthPct = Math.min(100 - leftPct, Math.max(rawWidthPct, 1.8));
      const stageCls = getStageBadgeClass(sp.name, sp.status);
      const eventHint = sp.attributes?.event && sp.attributes.event !== sp.name ? ` · ${sp.attributes.event}` : "";
      const attrHtml = renderSpanAttributesPills(sp.attributes);

      return `
        <div class="trace-wf-item">
          <div class="trace-wf-row">
            <div class="trace-wf-label" style="padding-left:${depth * 16}px;">
              <span class="trace-stage-dot ${stageCls}" aria-hidden="true"></span>
              <span class="trace-wf-name mono-num">${escapeHtml(sp.name)}</span>
              ${eventHint ? `<span class="trace-wf-event">${escapeHtml(eventHint)}</span>` : ""}
            </div>
            <div class="trace-wf-track" title="Bắt đầu +${offsetMs.toFixed(2)} ms · Thời lượng ${durMs.toFixed(2)} ms">
              <div class="trace-wf-bar ${stageCls}" style="left:${leftPct.toFixed(2)}%; width:${widthPct.toFixed(2)}%;"></div>
            </div>
            <div class="trace-wf-dur mono-num">
              <span>${durMs.toFixed(2)} ms</span>
              <span class="trace-wf-offset">+${offsetMs.toFixed(1)}</span>
            </div>
          </div>
          ${attrHtml ? `<div class="trace-wf-attrs" style="padding-left:${depth * 16 + 16}px;">${attrHtml}</div>` : ""}
        </div>
      `;
    })
    .join("");

  return `
    <div class="trace-waterfall">
      <div class="trace-wf-head">
        <span>Chặng pipeline (từ gốc tới span con)</span>
        <span>Timeline (tổng ${safeTotal.toFixed(2)} ms)</span>
        <span style="text-align:right;">Thời lượng / Offset</span>
      </div>
      <div class="trace-wf-rows">${rowsHtml}</div>
    </div>
  `;
}

function renderTracesList() {
  if (!dom.adminTracesList) return;
  const query = (dom.adminTraceSearch?.value || "").trim().toLowerCase();
  const filtered = (state.traces || []).filter((tr) => {
    if (!query) return true;
    const hay = `${tr.trace_id || ""} ${tr.request_id || ""} ${tr.session_id || ""} ${tr.student_id || ""} ${tr.route || ""} ${tr.name || ""} ${tr.model || ""}`.toLowerCase();
    return hay.includes(query);
  });

  if (!filtered.length) {
    dom.adminTracesList.innerHTML = state.traces.length
      ? `<div class="admin-table-empty">Không có lượt trace nào khớp điều kiện lọc.</div>`
      : `<div class="admin-table-empty">Chưa có trace nào được ghi vào <code>OTEL_TRACE_FILE</code>. Hãy thử gửi một câu hỏi chat rồi bấm Làm mới.</div>`;
    return;
  }

  const numFmt = new Intl.NumberFormat("vi-VN");
  dom.adminTracesList.innerHTML = filtered
    .map((tr) => {
      const isExpanded = state.expandedTraceIds.has(tr.trace_id);
      const isErr = tr.status === "ERROR";
      const statusBadge = isErr ? `<span class="badge badge-red">ERROR</span>` : `<span class="badge badge-green">OK</span>`;
      const routeBadge = tr.route ? `<span class="badge badge-blue">${escapeHtml(tr.route)}</span>` : "";
      const modelBadge = tr.model ? `<span class="badge badge-neutral mono-num">${escapeHtml(tr.model)}</span>` : "";
      const tokText = `${numFmt.format(Number(tr.total_tokens ?? 0))} tok`;
      const costText = `$${Number(tr.estimated_cost_usd ?? 0).toFixed(5)}`;
      const durText = `${Number(tr.duration_ms ?? 0).toFixed(1)} ms`;
      const qLenHint = Number.isInteger(tr.question_length) ? ` · ${tr.question_length} ký tự` : "";

      return `
        <article class="trace-card${isExpanded ? " is-open" : ""}" data-trace-id="${escapeHtml(tr.trace_id)}">
          <button
            type="button"
            class="trace-card-head"
            data-trace-toggle="${escapeHtml(tr.trace_id)}"
            aria-expanded="${isExpanded ? "true" : "false"}"
          >
            <div class="trace-head-left">
              <div class="trace-head-badges">
                ${statusBadge}
                <strong class="trace-head-name mono-num">${escapeHtml(tr.name || "trace")}</strong>
                ${routeBadge}
                ${modelBadge}
                <span class="badge badge-neutral mono-num">${Number(tr.span_count ?? 0)} spans</span>
              </div>
              <div class="trace-head-meta mono-num">
                <span>${escapeHtml(formatDateTime(tr.start_time_iso))}</span>
                <span>· req: ${escapeHtml((tr.request_id || "-").slice(0, 12))}</span>
                ${tr.student_id ? `<span>· SV: ${escapeHtml(tr.student_id)}</span>` : ""}
                ${tr.session_id ? `<span>· sess: ${escapeHtml(tr.session_id.slice(0, 12))}</span>` : ""}
                ${qLenHint ? `<span>${escapeHtml(qLenHint)}</span>` : ""}
              </div>
            </div>
            <div class="trace-head-right mono-num">
              <span class="trace-metric-pill">${escapeHtml(tokText)}</span>
              <span class="trace-metric-pill">${escapeHtml(costText)}</span>
              <span class="trace-dur-pill">${escapeHtml(durText)}</span>
              <svg class="trace-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <polyline points="6 9 12 15 18 9" />
              </svg>
            </div>
          </button>
          ${isExpanded ? `<div class="trace-card-body">${renderTraceWaterfall(tr)}</div>` : ""}
        </article>
      `;
    })
    .join("");
}

async function loadTraces(notifyOnRefresh = false) {
  if (!dom.adminTracesList) return;
  const limit = Number.parseInt(dom.adminTraceLimit?.value || "50", 10) || 50;
  const includeBackground = Boolean(dom.adminTraceIncludeBg?.checked);
  if (!state.tracesLoaded) {
    dom.adminTracesList.innerHTML = `
      <div style="display:flex; flex-direction:column; gap:10px; padding:10px 0;">
        <div class="skeleton-line" style="width:100%; height:44px;"></div>
        <div class="skeleton-line" style="width:94%; height:44px;"></div>
      </div>
    `;
  }

  try {
    const data = await api.getAdminTraces(limit, { includeBackground });
    if (!state.authenticated) return;
    state.tracesSummary = data?.summary || {};
    state.traces = Array.isArray(data?.traces) ? data.traces : [];
    state.tracesLoaded = true;
    renderTracesSummary(state.tracesSummary);
    renderTracesList();
    if (notifyOnRefresh) {
      showToast(`Đã làm mới ${state.traces.length} lượt trace.`, "success");
    }
  } catch (err) {
    if (!handleAdminError(err, "Không thể tải danh sách OpenTelemetry traces.")) {
      dom.adminTracesList.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err?.message || "Lỗi tải traces.")}</div>`;
    }
  }
}

/* ==========================================================================
   Tab 4 — Human-in-the-Loop (HITL) Approval Queue
   ========================================================================== */

const HITL_ACTION_LABELS = {
  phuc_khao: "Phúc khảo điểm",
  bao_luu: "Bảo lưu kết quả",
  cap_bang_diem: "Cấp bảng điểm",
  hoan_thi: "Hoãn thi",
  mien_hoc_phan: "Miễn học phần",
  xin_chuyen_nganh: "Chuyển ngành",
};

const HITL_STATUS_META = {
  pending_approval: { label: "Chờ Giáo vụ duyệt", badge: "badge-amber" },
  approved: { label: "Đã phê duyệt", badge: "badge-green" },
  rejected: { label: "Đã từ chối", badge: "badge-red" },
};

function renderApprovalsSummary() {
  const c = state.approvalsCounts || {};
  const total = Number(c.total ?? 0);
  const pending = Number(c.pending_count ?? 0);
  const approved = Number(c.approved_count ?? 0);
  const rejected = Number(c.rejected_count ?? 0);

  animateCounter(dom.hitlKpiTotal, total);
  animateCounter(dom.hitlKpiPending, pending);
  animateCounter(dom.hitlKpiApproved, approved);
  animateCounter(dom.hitlKpiRejected, rejected);

  if (dom.adminApprovalsBadge) {
    dom.adminApprovalsBadge.textContent = `${pending} chờ duyệt`;
    dom.adminApprovalsBadge.className = pending > 0 ? "badge badge-amber mono-num" : "badge badge-green mono-num";
  }
  if (dom.adminApprovalsTabBadge) {
    dom.adminApprovalsTabBadge.textContent = String(pending);
    dom.adminApprovalsTabBadge.hidden = pending <= 0;
  }
}

function renderApprovalsList() {
  if (!dom.adminApprovalsList) return;
  const query = (dom.adminApprovalSearch?.value || "").trim().toLowerCase();
  const statusFilter = dom.adminApprovalFilterStatus?.value || "all";

  const filtered = (state.approvals || []).filter((item) => {
    if (statusFilter !== "all" && item.status !== statusFilter) {
      return false;
    }
    if (!query) return true;
    const hay = `${item.request_id || ""} ${item.student_id || ""} ${item.action_type || ""} ${item.summary || ""} ${item.payload?.details || ""}`.toLowerCase();
    return hay.includes(query);
  });

  if (!filtered.length) {
    dom.adminApprovalsList.innerHTML = state.approvals.length
      ? `<div class="admin-table-empty">Không có yêu cầu HITL nào khớp bộ lọc.</div>`
      : `<div class="admin-table-empty">Chưa có yêu cầu học vụ nào từ sinh viên cần phê duyệt.</div>`;
    return;
  }

  dom.adminApprovalsList.innerHTML = filtered
    .map((item) => {
      const statusMeta = HITL_STATUS_META[item.status] || {
        label: item.status || "Không rõ",
        badge: "badge-neutral",
      };
      const actionLabel = HITL_ACTION_LABELS[item.action_type] || item.action_type || "Thủ tục học vụ";
      const detailsText = (item.payload && item.payload.details) ? String(item.payload.details).trim() : "";
      const isPending = item.status === "pending_approval";

      const footerHtml = isPending
        ? `
          <div class="hitl-decision-bar">
            <input
              type="text"
              class="form-input hitl-note-input"
              data-hitl-note="${escapeHtml(item.request_id)}"
              maxlength="500"
              placeholder="Ghi chú phê duyệt / lý do từ chối (tùy chọn)..."
              aria-label="Ghi chú quyết định cho ${escapeHtml(item.request_id)}"
            />
            <div class="hitl-decision-actions">
              <button type="button" class="btn btn-primary btn-sm" data-hitl-action="approved" data-hitl-id="${escapeHtml(item.request_id)}">
                Duyệt
              </button>
              <button type="button" class="btn btn-danger btn-sm" data-hitl-action="rejected" data-hitl-id="${escapeHtml(item.request_id)}">
                Từ chối
              </button>
            </div>
          </div>
        `
        : `
          <div class="hitl-reviewed-box">
            <span class="mono-num"><strong>Xử lý bởi:</strong> ${escapeHtml(item.reviewed_by || "ntu_admin")} · ${escapeHtml(formatDateTime(item.reviewed_at))}</span>
            ${item.review_note ? `<div class="hitl-review-note">Ghi chú: ${escapeHtml(item.review_note)}</div>` : ""}
          </div>
        `;

      return `
        <article class="hitl-card" data-hitl-card="${escapeHtml(item.request_id)}">
          <div class="hitl-card-head">
            <div class="hitl-card-badges">
              <span class="badge ${statusMeta.badge}">${escapeHtml(statusMeta.label)}</span>
              <span class="badge badge-blue">${escapeHtml(actionLabel)}</span>
              <strong class="mono-num hitl-request-id">${escapeHtml(item.request_id)}</strong>
            </div>
            <div class="hitl-card-meta mono-num">
              <span>MSSV: <strong>${escapeHtml(item.student_id)}</strong></span>
              <span>· ${escapeHtml(formatDateTime(item.created_at))}</span>
            </div>
          </div>
          <div class="hitl-card-body">
            <div class="hitl-summary">${escapeHtml(item.summary)}</div>
            ${detailsText ? `<div class="hitl-details">${escapeHtml(detailsText)}</div>` : ""}
          </div>
          ${footerHtml}
        </article>
      `;
    })
    .join("");
}

async function loadApprovals(notifyOnRefresh = false) {
  try {
    const data = await api.getAdminApprovals({ limit: 100 });
    if (!state.authenticated) return;
    state.approvals = Array.isArray(data?.items) ? data.items : [];
    state.approvalsCounts = {
      total: Number(data?.total ?? state.approvals.length),
      pending_count: Number(data?.pending_count ?? 0),
      approved_count: Number(data?.approved_count ?? 0),
      rejected_count: Number(data?.rejected_count ?? 0),
    };
    state.approvalsLoaded = true;
    renderApprovalsSummary();
    renderApprovalsList();
    if (notifyOnRefresh) {
      showToast(`Đã cập nhật ${state.approvals.length} yêu cầu HITL.`, "success");
    }
  } catch (err) {
    if (!handleAdminError(err, "Không thể tải danh sách yêu cầu phê duyệt HITL.")) {
      if (dom.adminApprovalsList) {
        dom.adminApprovalsList.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err?.message || "Lỗi tải danh sách HITL.")}</div>`;
      }
    }
  }
}

async function handleApprovalListClick(event) {
  const btn = event.target.closest("[data-hitl-action]");
  if (!btn) return;
  const requestId = btn.dataset.hitlId;
  const decision = btn.dataset.hitlAction;
  if (!requestId || (decision !== "approved" && decision !== "rejected")) return;

  const card = btn.closest(".hitl-card");
  const noteInput = card?.querySelector("[data-hitl-note]");
  const reviewNote = (noteInput?.value || "").trim();

  const verb = decision === "approved" ? "Phê duyệt" : "Từ chối";
  const ok = await askConfirm({
    title: `${verb} yêu cầu ${requestId}?`,
    message: `Sau khi ${verb.toLowerCase()}, trạng thái yêu cầu học vụ này sẽ được chốt và không thể hoàn tác.`,
    confirmLabel: verb,
    danger: decision === "rejected",
  });
  if (!ok) return;

  card?.querySelectorAll("[data-hitl-action]").forEach((el) => {
    el.disabled = true;
  });

  try {
    await api.decideAdminApproval(requestId, {
      decision,
      review_note: reviewNote,
    });
    showToast(`Đã ${verb.toLowerCase()} yêu cầu ${requestId}.`, "success");
    await loadApprovals(false);
  } catch (err) {
    handleAdminError(err, `Không thể ${verb.toLowerCase()} yêu cầu ${requestId}.`);
    card?.querySelectorAll("[data-hitl-action]").forEach((el) => {
      el.disabled = false;
    });
  }
}

/* ==========================================================================
   DOM Cache, Events & Init
   ========================================================================== */

function cacheDomElements() {
  dom.adminBoot = document.getElementById("admin-boot");
  dom.adminGate = document.getElementById("admin-gate");
  dom.adminGateError = document.getElementById("admin-gate-error");
  dom.adminGateErrorText = document.getElementById("admin-gate-error-text");
  dom.formAdminLogin = document.getElementById("form-admin-login");
  dom.adminPinInput = document.getElementById("admin-pin-input");
  dom.btnTogglePin = document.getElementById("btn-toggle-pin");
  dom.btnAdminLoginSubmit = document.getElementById("btn-admin-login-submit");

  dom.adminShell = document.getElementById("admin-shell");
  dom.adminHealthPill = document.getElementById("admin-health-pill");
  dom.adminHealthText = document.getElementById("admin-health-text");
  dom.btnAdminLogout = document.getElementById("btn-admin-logout");

  dom.kpiTotalDocs = document.getElementById("kpi-total-docs");
  dom.kpiTotalChunks = document.getElementById("kpi-total-chunks");
  dom.kpiTotalStudents = document.getElementById("kpi-total-students");
  dom.kpiTotalSessions = document.getElementById("kpi-total-sessions");
  dom.kpiCardStudents = document.getElementById("kpi-card-students");
  dom.kpiCardSessions = document.getElementById("kpi-card-sessions");

  dom.adminTabs = document.getElementById("admin-tabs");
  dom.adminTabPill = document.getElementById("admin-tab-pill");
  dom.panelDocs = document.getElementById("panel-admin-docs");
  dom.panelGpa = document.getElementById("panel-admin-gpa");
  dom.panelTraces = document.getElementById("panel-admin-traces");
  dom.panelApprovals = document.getElementById("panel-admin-approvals");
  dom.adminApprovalsTabBadge = document.getElementById("admin-approvals-tab-badge");

  dom.hitlKpiTotal = document.getElementById("hitl-kpi-total");
  dom.hitlKpiPending = document.getElementById("hitl-kpi-pending");
  dom.hitlKpiApproved = document.getElementById("hitl-kpi-approved");
  dom.hitlKpiRejected = document.getElementById("hitl-kpi-rejected");
  dom.adminApprovalsBadge = document.getElementById("admin-approvals-badge");
  dom.adminApprovalSearch = document.getElementById("admin-approval-search");
  dom.adminApprovalFilterStatus = document.getElementById("admin-approval-filter-status");
  dom.btnRefreshApprovals = document.getElementById("btn-refresh-approvals");
  dom.adminApprovalsList = document.getElementById("admin-approvals-list");

  dom.traceKpiCount = document.getElementById("trace-kpi-count");
  dom.traceKpiErrors = document.getElementById("trace-kpi-errors");
  dom.traceKpiTokens = document.getElementById("trace-kpi-tokens");
  dom.traceKpiTokensSub = document.getElementById("trace-kpi-tokens-sub");
  dom.traceKpiLatency = document.getElementById("trace-kpi-latency");
  dom.traceKpiCost = document.getElementById("trace-kpi-cost");
  dom.adminTraceExporterBadge = document.getElementById("admin-trace-exporter-badge");
  dom.adminTraceSearch = document.getElementById("admin-trace-search");
  dom.adminTraceLimit = document.getElementById("admin-trace-limit");
  dom.adminTraceIncludeBg = document.getElementById("admin-trace-include-bg");
  dom.btnRefreshTraces = document.getElementById("btn-refresh-traces");
  dom.adminTracesList = document.getElementById("admin-traces-list");

  dom.adminDropzone = document.getElementById("admin-dropzone");
  dom.adminFileInput = document.getElementById("admin-file-input");
  dom.adminOcrInput = document.getElementById("admin-ocr-input");
  dom.adminSelectedFile = document.getElementById("admin-selected-file");
  dom.adminSelectedFileName = document.getElementById("admin-selected-file-name");
  dom.btnClearSelectedFile = document.getElementById("btn-clear-selected-file");
  dom.adminDocTitle = document.getElementById("admin-doc-title");
  dom.adminDocCategory = document.getElementById("admin-doc-category");
  dom.adminUploadStatus = document.getElementById("admin-upload-status");
  dom.adminUploadStatusText = document.getElementById("admin-upload-status-text");
  dom.btnAdminUpload = document.getElementById("btn-admin-upload");
  dom.btnAdminOcr = document.getElementById("btn-admin-ocr");
  dom.btnAdminRestoreSeed = document.getElementById("btn-admin-restore-seed");

  dom.adminDocsCount = document.getElementById("admin-docs-count");
  dom.adminDocSearch = document.getElementById("admin-doc-search");
  dom.adminDocFilterCategory = document.getElementById("admin-doc-filter-category");
  dom.btnRefreshDocs = document.getElementById("btn-refresh-docs");
  dom.adminDocsTbody = document.getElementById("admin-docs-tbody");

  dom.adminGpaUpdated = document.getElementById("admin-gpa-updated");
  dom.btnAdminGpaReset = document.getElementById("btn-admin-gpa-reset");
  dom.btnAdminGpaSave = document.getElementById("btn-admin-gpa-save");
  dom.gpaProcessWeight = document.getElementById("gpa-process-weight");
  dom.gpaFinalWeight = document.getElementById("gpa-final-weight");
  dom.adminWeightSumBadge = document.getElementById("admin-weight-sum-badge");
  dom.adminWeightError = document.getElementById("admin-weight-error");
  dom.adminWeightErrorText = document.getElementById("admin-weight-error-text");
  dom.btnAddGradeRow = document.getElementById("btn-add-grade-row");
  dom.adminGradeScaleTbody = document.getElementById("admin-grade-scale-tbody");

  dom.ruleMinCredits = document.getElementById("rule-min-credits");
  dom.ruleTrungBinhGpa = document.getElementById("rule-trung-binh-gpa");
  dom.ruleXsGpa = document.getElementById("rule-xs-gpa");
  dom.ruleXsDrl = document.getElementById("rule-xs-drl");
  dom.ruleXsReward = document.getElementById("rule-xs-reward");
  dom.ruleGioiGpa = document.getElementById("rule-gioi-gpa");
  dom.ruleGioiDrl = document.getElementById("rule-gioi-drl");
  dom.ruleGioiReward = document.getElementById("rule-gioi-reward");
  dom.ruleKhaGpa = document.getElementById("rule-kha-gpa");
  dom.ruleKhaDrl = document.getElementById("rule-kha-drl");
  dom.ruleKhaReward = document.getElementById("rule-kha-reward");
  dom.ruleWarnSem1 = document.getElementById("rule-warn-sem1");
  dom.ruleWarnNext = document.getElementById("rule-warn-next");
  dom.ruleWarnF = document.getElementById("rule-warn-f");
  dom.proactiveDatnDeadline = document.getElementById("proactive-datn-deadline");
  dom.proactiveGpaWarning = document.getElementById("proactive-gpa-warning");

  dom.adminInspectTabs = document.getElementById("admin-inspect-tabs");
  dom.adminInspectPill = document.getElementById("admin-inspect-pill");
  dom.adminInspectSearch = document.getElementById("admin-inspect-search");
  dom.adminInspectContent = document.getElementById("admin-inspect-content");
  dom.adminInspectCount = document.getElementById("admin-inspect-count");

  dom.adminDetailTitle = document.getElementById("admin-detail-title");
  dom.adminDetailCategory = document.getElementById("admin-detail-category");
  dom.adminDetailFilename = document.getElementById("admin-detail-filename");
  dom.adminDetailChunks = document.getElementById("admin-detail-chunks");
  dom.adminDetailContent = document.getElementById("admin-detail-content");
  dom.adminDetailFileLink = document.getElementById("admin-detail-file-link");

  dom.formAdminRename = document.getElementById("form-admin-rename");
  dom.adminRenameInput = document.getElementById("admin-rename-input");
  dom.btnAdminRenameSubmit = document.getElementById("btn-admin-rename-submit");

  dom.confirmTitle = document.getElementById("admin-confirm-title");
  dom.confirmMessage = document.getElementById("admin-confirm-message");
  dom.btnConfirmOk = document.getElementById("btn-admin-confirm-ok");
  dom.toastContainer = document.getElementById("toast-container");
}

function bindEvents() {
  dom.formAdminLogin.addEventListener("submit", handleLoginSubmit);
  dom.btnTogglePin.addEventListener("click", () => {
    const isPwd = dom.adminPinInput.type === "password";
    dom.adminPinInput.type = isPwd ? "text" : "password";
    dom.adminPinInput.focus();
  });

  dom.btnAdminLogout.addEventListener("click", handleLogout);
  dom.adminHealthPill.addEventListener("click", () => loadHealth(true));

  dom.kpiCardStudents.addEventListener("click", () => openInspectModal("students"));
  dom.kpiCardSessions.addEventListener("click", () => openInspectModal("sessions"));

  dom.adminTabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".admin-tab-btn");
    if (!btn) return;
    setActiveTab(btn.dataset.tab, true);
  });

  // Drag & Drop + File selection
  dom.adminDropzone.addEventListener("click", (e) => {
    if (e.target.closest("#btn-clear-selected-file")) return;
    dom.adminFileInput.click();
  });

  dom.adminDropzone.addEventListener("keydown", (e) => {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      dom.adminFileInput.click();
    }
  });

  ["dragenter", "dragover"].forEach((evName) => {
    dom.adminDropzone.addEventListener(evName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dom.adminDropzone.classList.add("is-dragover");
    });
  });

  ["dragleave", "drop"].forEach((evName) => {
    dom.adminDropzone.addEventListener(evName, (e) => {
      e.preventDefault();
      e.stopPropagation();
      dom.adminDropzone.classList.remove("is-dragover");
    });
  });

  dom.adminDropzone.addEventListener("drop", (e) => {
    const file = e.dataTransfer?.files?.[0];
    if (file) setSelectedFile(file);
  });

  dom.adminFileInput.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) setSelectedFile(file);
  });

  dom.btnClearSelectedFile.addEventListener("click", (e) => {
    e.stopPropagation();
    setSelectedFile(null);
  });

  dom.btnAdminUpload.addEventListener("click", () => handleOfficialUpload(false));

  dom.btnAdminOcr.addEventListener("click", () => {
    const imgExts = [".png", ".jpg", ".jpeg", ".webp"];
    if (state.selectedFile && imgExts.some((ext) => state.selectedFile.name.toLowerCase().endsWith(ext))) {
      handleOfficialUpload(true);
      return;
    }
    dom.adminOcrInput.click();
  });

  dom.adminOcrInput.addEventListener("change", (e) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (file) {
      setSelectedFile(file);
      handleOfficialUpload(true, file);
    }
  });

  dom.btnAdminRestoreSeed.addEventListener("click", handleRestoreSeed);

  dom.adminDocSearch.addEventListener("input", renderOfficialDocsTable);
  dom.adminDocFilterCategory.addEventListener("change", renderOfficialDocsTable);
  dom.btnRefreshDocs.addEventListener("click", () => loadOfficialDocs());
  dom.adminDocsTbody.addEventListener("click", handleDocsTableClick);
  dom.formAdminRename.addEventListener("submit", handleRenameSubmit);

  // GPA Config events
  dom.gpaProcessWeight.addEventListener("input", validateWeightsRealTime);
  dom.gpaFinalWeight.addEventListener("input", validateWeightsRealTime);
  dom.btnAddGradeRow.addEventListener("click", () => appendGradeScaleRow());
  dom.adminGradeScaleTbody.addEventListener("click", (e) => {
    const rmBtn = e.target.closest("[data-grade-remove]");
    if (!rmBtn) return;
    if (dom.adminGradeScaleTbody.querySelectorAll("tr").length <= 1) {
      showToast("Bảng quy đổi phải giữ lại ít nhất 1 bậc điểm.", "warning");
      return;
    }
    rmBtn.closest("tr")?.remove();
    reindexGradeScaleRows();
  });
  dom.btnAdminGpaSave.addEventListener("click", handleSaveGpaConfig);
  dom.btnAdminGpaReset.addEventListener("click", handleResetGpaConfig);

  // Traces / Observability events
  dom.btnRefreshTraces?.addEventListener("click", () => loadTraces(true));
  dom.adminTraceLimit?.addEventListener("change", () => loadTraces(false));
  dom.adminTraceIncludeBg?.addEventListener("change", () => loadTraces(false));
  dom.adminTraceSearch?.addEventListener("input", renderTracesList);
  dom.adminTracesList?.addEventListener("click", (e) => {
    const toggleBtn = e.target.closest("[data-trace-toggle]");
    if (!toggleBtn) return;
    const tid = toggleBtn.dataset.traceToggle;
    if (!tid) return;
    if (state.expandedTraceIds.has(tid)) {
      state.expandedTraceIds.delete(tid);
    } else {
      state.expandedTraceIds.add(tid);
    }
    renderTracesList();
  });

  // HITL Approval Queue events
  dom.btnRefreshApprovals?.addEventListener("click", () => loadApprovals(true));
  dom.adminApprovalSearch?.addEventListener("input", renderApprovalsList);
  dom.adminApprovalFilterStatus?.addEventListener("change", renderApprovalsList);
  dom.adminApprovalsList?.addEventListener("click", handleApprovalListClick);

  // Inspect Modal
  dom.adminInspectTabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".admin-inspect-tab-btn");
    if (!btn) return;
    setInspectTab(btn.dataset.inspect, true);
  });
  dom.adminInspectSearch.addEventListener("input", renderInspectTable);

  // Modal Close & Confirm
  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal(backdrop.id);
    });
  });

  dom.btnConfirmOk.addEventListener("click", () => {
    const resolve = state.confirmResolve;
    state.confirmResolve = null;
    closeModal("modal-admin-confirm");
    if (typeof resolve === "function") resolve(true);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeAllModals();
  });

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => syncAllPills(true), 100);
  });
}

async function init() {
  cacheDomElements();
  bindEvents();

  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => {
      if (state.authenticated) syncAllPills(true);
    }).catch(() => {});
  }

  try {
    const me = await api.adminMe({ optional: true });
    if (me && me.authenticated) {
      await enterAuthenticatedDashboard();
    } else {
      api.clearAdminToken();
      showPinGate("");
    }
  } catch (err) {
    api.clearAdminToken();
    const initialErr = err && err.status !== 401 ? err.message : "";
    showPinGate(initialErr);
  }
}

document.addEventListener("DOMContentLoaded", init);
