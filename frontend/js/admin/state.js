(function (global) {
  "use strict";

  const A = (global.NTUAdmin = global.NTUAdmin || {});
  const api = global.NTUApi;
  const motion = global.NTUMotion;
  const { animateCounter, slidePill } = motion;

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

    if (dom.adminDocsTbody) dom.adminDocsTbody.innerHTML = "";
    if (dom.adminInspectContent) dom.adminInspectContent.innerHTML = "";
    if (dom.adminGradeScaleTbody) dom.adminGradeScaleTbody.innerHTML = "";
    if (dom.adminTracesList) dom.adminTracesList.innerHTML = "";
    if (dom.adminApprovalsList) dom.adminApprovalsList.innerHTML = "";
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

  Object.assign(A, {
    api,
    motion,
    CATEGORY_LABELS,
    SEED_DOC_CATEGORY_FALLBACK,
    state,
    dom,
    escapeHtml,
    formatDateTime,
    resolveDocCategory,
    showToast,
    openModal,
    closeModal,
    closeAllModals,
    askConfirm,
    clearDashboardSensitiveData,
    showPinGate,
    handleSessionExpired,
    handleAdminError,
    renderHealthPill,
    loadHealth,
    loadStats,
    setInspectTab,
    renderInspectTable,
    openInspectModal,
    syncAllPills,
    cacheDomElements,
  });
})(window);
