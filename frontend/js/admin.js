(function (global) {
  "use strict";

  const A = global.NTUAdmin;
  const { api, state, dom } = A;
  const { slidePill, staggerReveal } = A.motion;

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
      A.loadGpaConfig();
    }
    if (state.activeTab === "traces" && !state.tracesLoaded) {
      A.loadTraces();
    }
    if (state.activeTab === "approvals" && !state.approvalsLoaded) {
      A.loadApprovals();
    }
  }

  async function enterAuthenticatedDashboard() {
    state.authenticated = true;
    state.sessionExpiredNotified = false;
    dom.adminBoot.hidden = true;
    dom.adminGate.hidden = true;
    dom.adminShell.hidden = false;

    setActiveTab(state.activeTab, false);
    requestAnimationFrame(() => A.syncAllPills(true));

    await Promise.all([
      A.loadHealth(),
      A.loadStats(),
      A.loadOfficialDocs(),
      A.loadGpaConfig(),
      A.loadApprovals(false),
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
      A.showToast("Đăng nhập Cổng Giáo vụ thành công.", "success");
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
      A.showPinGate();
      A.showToast("Đã đăng xuất phiên Giáo vụ.", "info");
    }
  }

  function bindCoreEvents() {
    dom.formAdminLogin.addEventListener("submit", handleLoginSubmit);
    dom.btnTogglePin.addEventListener("click", () => {
      const isPwd = dom.adminPinInput.type === "password";
      dom.adminPinInput.type = isPwd ? "text" : "password";
      dom.adminPinInput.focus();
    });

    dom.btnAdminLogout.addEventListener("click", handleLogout);
    dom.adminHealthPill.addEventListener("click", () => A.loadHealth(true));

    dom.kpiCardStudents.addEventListener("click", () => A.openInspectModal("students"));
    dom.kpiCardSessions.addEventListener("click", () => A.openInspectModal("sessions"));

    dom.adminTabs.addEventListener("click", (e) => {
      const btn = e.target.closest(".admin-tab-btn");
      if (!btn) return;
      setActiveTab(btn.dataset.tab, true);
    });

    dom.adminInspectTabs.addEventListener("click", (e) => {
      const btn = e.target.closest(".admin-inspect-tab-btn");
      if (!btn) return;
      A.setInspectTab(btn.dataset.inspect, true);
    });
    dom.adminInspectSearch.addEventListener("input", A.renderInspectTable);

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => A.closeModal(btn.dataset.closeModal));
    });

    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) A.closeModal(backdrop.id);
      });
    });

    dom.btnConfirmOk.addEventListener("click", () => {
      const resolve = state.confirmResolve;
      state.confirmResolve = null;
      A.closeModal("modal-admin-confirm");
      if (typeof resolve === "function") resolve(true);
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") A.closeAllModals();
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => A.syncAllPills(true), 100);
    });

    A.bindDocsEvents();
    A.bindGpaEvents();
    A.bindTracesEvents();
    A.bindHitlEvents();
  }

  async function init() {
    A.cacheDomElements();
    bindCoreEvents();

    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => {
        if (state.authenticated) A.syncAllPills(true);
      }).catch(() => {});
    }

    try {
      const me = await api.adminMe({ optional: true });
      if (me && me.authenticated) {
        await enterAuthenticatedDashboard();
      } else {
        api.clearAdminToken();
        A.showPinGate("");
      }
    } catch (err) {
      api.clearAdminToken();
      const initialErr = err && err.status !== 401 ? err.message : "";
      A.showPinGate(initialErr);
    }
  }

  document.addEventListener("DOMContentLoaded", init);
})(window);
