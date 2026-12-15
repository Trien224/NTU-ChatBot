(function (global) {
  "use strict";

  const C = (global.NTUChat = global.NTUChat || {});
  const { api, state, dom } = C;
  const { slidePill } = C.motion;

  /* ==========================================================================
     Sidebar Sessions CRUD (Active / Trash)
     ========================================================================== */

  function setSidebarTab(nextStatus, animate = true) {
    state.sidebarStatus = nextStatus === "trash" ? "trash" : "active";
    dom.sidebarTabs.querySelectorAll(".sidebar-tab-btn").forEach((btn) => {
      const active = btn.dataset.status === state.sidebarStatus;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    const targetBtn = dom.sidebarTabs.querySelector(`.sidebar-tab-btn[data-status="${state.sidebarStatus}"]`);
    if (targetBtn) {
      slidePill(dom.sidebarTabPill, targetBtn, !animate);
    }

    dom.trashActionsBar.hidden = state.sidebarStatus !== "trash";
    loadSidebarSessions();
  }

  async function loadSidebarSessions() {
    if (!state.student) {
      state.sessions = [];
      renderSessionList();
      return;
    }

    dom.sessionList.innerHTML = `
      <div style="padding:10px 8px; display:flex; flex-direction:column; gap:8px;">
        <div class="skeleton-line" style="width:82%;"></div>
        <div class="skeleton-line" style="width:68%;"></div>
        <div class="skeleton-line" style="width:74%;"></div>
      </div>
    `;

    try {
      const data = await api.listSessions({
        student_id: state.student.student_id,
        status: state.sidebarStatus,
        limit: 50,
      });
      state.sessions = Array.isArray(data?.sessions) ? data.sessions : [];
      renderSessionList();
    } catch (err) {
      state.sessions = [];
      if (!C.handleStudentAuthExpired(err)) {
        dom.sessionList.innerHTML = `<div class="session-empty">Không tải được lịch sử: ${C.escapeHtml(err.message)}</div>`;
      }
    }
  }

  function renderSessionList() {
    dom.sessionList.innerHTML = "";

    if (!state.student) {
      const msg =
        state.sidebarStatus === "trash"
          ? "Chế độ khách không lưu thùng rác."
          : "Đăng nhập MSSV ở góc dưới để lưu và xem lại lịch sử tư vấn.";
      dom.sessionList.innerHTML = `<div class="session-empty">${C.escapeHtml(msg)}</div>`;
      return;
    }

    if (!state.sessions.length) {
      const msg =
        state.sidebarStatus === "trash"
          ? "Thùng rác đang trống."
          : "Chưa có phiên hội thoại nào. Hãy đặt câu hỏi đầu tiên!";
      dom.sessionList.innerHTML = `<div class="session-empty">${C.escapeHtml(msg)}</div>`;
      return;
    }

    for (const sess of state.sessions) {
      const row = document.createElement("div");
      row.className = "session-item";
      if (sess.session_id === state.sessionId && state.sidebarStatus === "active") {
        row.classList.add("is-active");
      }
      row.dataset.sessionId = sess.session_id;
      row.dataset.pinned = sess.is_pinned ? "1" : "0";
      row.tabIndex = 0;

      const main = document.createElement("div");
      main.className = "session-item-main";

      if (sess.is_pinned && state.sidebarStatus === "active") {
        const pinSvg = document.createElement("span");
        pinSvg.className = "session-pin-icon";
        pinSvg.setAttribute("aria-hidden", "true");
        pinSvg.innerHTML = `<svg viewBox="0 0 24 24" fill="currentColor" width="12" height="12"><path d="M16 3l5 5-2 2-2-1-4 4v5l-2 2-3-3-4 4-1-1 4-4-3-3 2-2h5l4-4-1-2 2-2z"/></svg>`;
        main.appendChild(pinSvg);
      }

      const titleSpan = document.createElement("span");
      titleSpan.className = "session-title-text";
      titleSpan.textContent = sess.title || "Cuộc trò chuyện mới";
      titleSpan.title = sess.title || "Cuộc trò chuyện mới";
      main.appendChild(titleSpan);

      if (state.sidebarStatus === "trash" && typeof sess.days_remaining === "number") {
        const days = document.createElement("span");
        days.className = "session-days-badge";
        days.textContent = `${sess.days_remaining}d`;
        days.title = `Còn ${sess.days_remaining} ngày trước khi xóa vĩnh viễn`;
        main.appendChild(days);
      }

      const actions = document.createElement("div");
      actions.className = "session-actions";

      if (state.sidebarStatus === "active") {
        actions.innerHTML = `
          <button type="button" class="session-action-btn ${sess.is_pinned ? "is-pinned" : ""}" data-action="pin" title="${sess.is_pinned ? "Bỏ ghim" : "Ghim phiên"}" aria-label="${sess.is_pinned ? "Bỏ ghim" : "Ghim phiên"}">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 17v5"/><path d="M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z"/></svg>
          </button>
          <button type="button" class="session-action-btn" data-action="rename" title="Đổi tên phiên" aria-label="Đổi tên phiên">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>
          </button>
          <button type="button" class="session-action-btn is-danger" data-action="soft-delete" title="Chuyển vào thùng rác" aria-label="Chuyển vào thùng rác">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6M14 11v6"/></svg>
          </button>
        `;
      } else {
        actions.innerHTML = `
          <button type="button" class="session-action-btn" data-action="restore" title="Khôi phục phiên" aria-label="Khôi phục phiên">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="1 4 1 10 7 10"/><path d="M3.51 15a9 9 0 1 0 2.13-9.36L1 10"/></svg>
          </button>
          <button type="button" class="session-action-btn is-danger" data-action="perm-delete" title="Xóa vĩnh viễn" aria-label="Xóa vĩnh viễn">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
          </button>
        `;
      }

      row.append(main, actions);
      dom.sessionList.appendChild(row);
    }
  }

  function beginInlineRename(rowEl, sessionId, currentTitle) {
    const mainEl = rowEl.querySelector(".session-item-main");
    const titleSpan = rowEl.querySelector(".session-title-text");
    if (!mainEl || !titleSpan) return;

    const input = document.createElement("input");
    input.type = "text";
    input.className = "session-rename-input";
    input.value = currentTitle;
    input.maxLength = 120;

    titleSpan.hidden = true;
    mainEl.appendChild(input);
    input.focus();
    input.select();

    let finished = false;
    const finish = async (save) => {
      if (finished) return;
      finished = true;
      const nextTitle = input.value.trim();
      input.remove();
      titleSpan.hidden = false;

      if (!save || !nextTitle || nextTitle === currentTitle) return;
      try {
        await api.updateSession(sessionId, { title: nextTitle }, state.student?.student_id);
        if (state.sessionId === sessionId) {
          C.updateSessionTitle(nextTitle);
        }
        await loadSidebarSessions();
        C.showToast("Đã đổi tên phiên hội thoại.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể đổi tên phiên.", "error");
      }
    };

    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        finish(true);
      } else if (e.key === "Escape") {
        e.preventDefault();
        finish(false);
      }
    });
    input.addEventListener("blur", () => finish(true));
    input.addEventListener("click", (e) => e.stopPropagation());
  }

  async function openSessionById(sessionId, titleHint = "Cuộc trò chuyện mới") {
    if (!state.student) return;
    if (state.isStreaming && state.streamAbortController) {
      state.streamAbortController.abort();
    }

    try {
      const history = await api.getChatHistory(sessionId, state.student.student_id);
      state.sessionId = sessionId;
      state.sessionPersisted = true;
      C.updateSessionTitle(titleHint);
      renderSessionList();

      const msgs = Array.isArray(history?.messages) ? history.messages : [];
      dom.messagesList.innerHTML = "";
      if (msgs.length === 0) {
        dom.emptyState.hidden = false;
        dom.messagesList.hidden = true;
        C.renderEmptyState();
      } else {
        dom.emptyState.hidden = true;
        dom.messagesList.hidden = false;
        for (const msg of msgs) {
          if (msg.role === "user") {
            C.appendUserMessage(msg.content);
          } else {
            const ui = C.appendAssistantMessageShell({ animateRow: false, streaming: false });
            C.renderSourcesStrip(ui.sourcesEl, msg.sources || [], { animate: false });
            ui.rawText = msg.content || "";
            ui.bodyEl.innerHTML = C.renderMarkdownSafe(ui.rawText);
            if (msg.needs_human_review === true) {
              C.renderEscalationBanner(ui.escalationEl, {
                reason: msg.escalation_reason || "",
                confidence: typeof msg.do_tin_cay === "number" ? msg.do_tin_cay : null,
                question: "",
              });
            }
            ui.actionsEl.hidden = false;
          }
        }
        C.scrollToBottom(false);
      }

      if (C.isMobileViewport()) {
        C.closeMobileSidebar();
      }
    } catch (err) {
      C.showToast(err.message || "Không thể tải nội dung phiên.", "error");
    }
  }

  async function handleSessionListClick(event) {
    const actionBtn = event.target.closest("[data-action]");
    const rowEl = event.target.closest(".session-item");
    if (!rowEl) return;

    const sessionId = rowEl.dataset.sessionId;
    if (!sessionId) return;

    if (!actionBtn) {
      if (state.sidebarStatus === "trash") {
        C.showToast("Phiên đang ở Thùng rác. Bấm Khôi phục để mở lại.", "info");
        return;
      }
      const found = state.sessions.find((s) => s.session_id === sessionId);
      await openSessionById(sessionId, found?.title || "Cuộc trò chuyện mới");
      return;
    }

    event.stopPropagation();
    const action = actionBtn.dataset.action;
    const studentId = state.student?.student_id || null;

    if (action === "pin") {
      const isPinned = rowEl.dataset.pinned === "1";
      try {
        await api.updateSession(sessionId, { is_pinned: !isPinned }, studentId);
        await loadSidebarSessions();
        C.showToast(!isPinned ? "Đã ghim phiên lên đầu danh sách." : "Đã bỏ ghim phiên.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể cập nhật ghim.", "error");
      }
    } else if (action === "rename") {
      const found = state.sessions.find((s) => s.session_id === sessionId);
      beginInlineRename(rowEl, sessionId, found?.title || "Cuộc trò chuyện mới");
    } else if (action === "soft-delete") {
      try {
        await api.softDeleteSession(sessionId, studentId);
        if (state.sessionId === sessionId) {
          startNewSession({ silent: true });
        }
        await loadSidebarSessions();
        C.showToast("Đã chuyển phiên vào Thùng rác.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể xóa phiên.", "error");
      }
    } else if (action === "restore") {
      try {
        await api.restoreSession(sessionId, studentId);
        await loadSidebarSessions();
        C.showToast("Đã khôi phục phiên hội thoại.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể khôi phục phiên.", "error");
      }
    } else if (action === "perm-delete") {
      const ok = await C.askConfirm({
        title: "Xóa vĩnh viễn phiên?",
        message: "Toàn bộ tin nhắn trong phiên này sẽ bị xóa hoàn toàn khỏi cơ sở dữ liệu và không thể khôi phục.",
        confirmLabel: "Xóa vĩnh viễn",
        danger: true,
      });
      if (!ok) return;
      try {
        await api.permanentDeleteSession(sessionId, studentId);
        await loadSidebarSessions();
        C.showToast("Đã xóa vĩnh viễn phiên hội thoại.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể xóa vĩnh viễn.", "error");
      }
    }
  }

  async function handleEmptyTrash() {
    if (!state.student) {
      C.openStudentLoginModal("Vui lòng đăng nhập MSSV để quản lý Thùng rác.");
      return;
    }
    if (!state.sessions.length) {
      C.showToast("Thùng rác hiện đang trống.", "info");
      return;
    }
    const ok = await C.askConfirm({
      title: "Dọn sạch Thùng rác?",
      message: `Xóa vĩnh viễn toàn bộ ${state.sessions.length} phiên trong thùng rác? Hành động này không thể hoàn tác.`,
      confirmLabel: "Dọn thùng rác",
      danger: true,
    });
    if (!ok) return;

    try {
      const res = await api.emptyTrash(state.student.student_id);
      await loadSidebarSessions();
      C.showToast(res?.message || "Đã dọn sạch thùng rác.", "success");
    } catch (err) {
      C.showToast(err.message || "Không thể dọn thùng rác.", "error");
    }
  }

  function startNewSession({ silent = false } = {}) {
    if (state.isStreaming && state.streamAbortController) {
      state.streamAbortController.abort();
    }
    state.sessionId = C.createSessionId(Boolean(state.student));
    state.sessionPersisted = false;
    C.updateSessionTitle("Cuộc trò chuyện mới");
    dom.messagesList.innerHTML = "";
    dom.messagesList.hidden = true;
    dom.emptyState.hidden = false;
    C.renderEmptyState();
    renderSessionList();
    if (C.isMobileViewport()) {
      C.closeMobileSidebar();
    }
    if (!silent) {
      dom.chatInput.focus();
    }
  }

  /* ==========================================================================
     JSON Backup & Word Export
     ========================================================================== */

  async function handleExportJson() {
    if (!state.student) {
      C.openStudentLoginModal("Vui lòng đăng nhập MSSV để xuất sao lưu JSON dữ liệu cá nhân.", "export-json");
      return;
    }
    try {
      const { blob, filename } = await api.exportSessionsJson(state.student.student_id);
      api.triggerBlobDownload(blob, filename);
      C.showToast(`Đã tải xuống tệp sao lưu ${filename}.`, "success");
    } catch (err) {
      C.showToast(err.message || "Xuất JSON sao lưu thất bại.", "error");
    }
  }

  async function handleImportJsonFile(event) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;

    if (!state.student) {
      C.openStudentLoginModal("Vui lòng đăng nhập MSSV trước khi nhập dữ liệu sao lưu JSON.");
      return;
    }

    try {
      const res = await api.importSessionsJson(file, state.student.student_id);
      await loadSidebarSessions();
      C.showToast(res?.message || "Đã khôi phục dữ liệu từ file JSON.", "success");
    } catch (err) {
      C.showToast(err.message || "Không thể nhập tệp JSON sao lưu.", "error");
    }
  }

  async function handleExportWord() {
    if (!state.student) {
      C.openStudentLoginModal("Chế độ khách không lưu phiên trên máy chủ. Đăng nhập MSSV để lưu và xuất biên bản Word.");
      return;
    }
    if (!state.sessionPersisted) {
      C.showToast("Hãy gửi ít nhất một câu hỏi trong phiên này trước khi xuất Word.", "info");
      return;
    }
    dom.btnExportWord.disabled = true;
    try {
      const { blob, filename } = await api.exportSessionWord(state.sessionId, state.student.student_id);
      api.triggerBlobDownload(blob, filename);
      C.showToast(`Đã xuất biên bản Word (${filename}).`, "success");
    } catch (err) {
      C.showToast(err.message || "Không thể xuất file Word cho phiên này.", "error");
    } finally {
      dom.btnExportWord.disabled = false;
    }
  }

  Object.assign(C, {
    setSidebarTab,
    loadSidebarSessions,
    renderSessionList,
    beginInlineRename,
    openSessionById,
    handleSessionListClick,
    handleEmptyTrash,
    startNewSession,
    handleExportJson,
    handleImportJsonFile,
    handleExportWord,
  });
})(window);
