(function (global) {
  "use strict";

  const C = (global.NTUChat = global.NTUChat || {});
  const { api, state, dom, NOTIFICATION_POLL_INTERVAL_MS } = C;

  /* ==========================================================================
     Long-Term Memory & Proactive Notifications
     ========================================================================== */

  function updateMemoryBadgeUI(hasMemory) {
    if (dom.memoryChipDot) {
      dom.memoryChipDot.hidden = !hasMemory;
    }
  }

  async function refreshStudentMemoryBadge() {
    if (!state.student) {
      state.studentMemory = null;
      updateMemoryBadgeUI(false);
      return null;
    }
    try {
      const data = await api.getStudentMemory();
      state.studentMemory = data;
      updateMemoryBadgeUI(Boolean(data?.has_memory));
      return data;
    } catch (err) {
      if (err?.status === 401) {
        C.handleStudentAuthExpired(err);
      }
      return null;
    }
  }

  function renderMemoryModalContent(data) {
    if (!dom.memoryProfileContent) return;
    const profile = data?.memory_profile || {};
    const hasMemory = Boolean(data?.has_memory);
    if (dom.btnClearMemory) {
      dom.btnClearMemory.disabled = !hasMemory;
    }
    if (dom.memoryUpdatedMeta) {
      if (hasMemory && profile.updated_at) {
        try {
          const dt = new Date(profile.updated_at);
          dom.memoryUpdatedMeta.textContent = `Cập nhật gần nhất: ${dt.toLocaleString("vi-VN")}`;
          dom.memoryUpdatedMeta.hidden = false;
        } catch {
          dom.memoryUpdatedMeta.hidden = true;
        }
      } else {
        dom.memoryUpdatedMeta.hidden = true;
      }
    }

    if (!hasMemory) {
      dom.memoryProfileContent.innerHTML = `
        <div class="memory-empty-state">
          Chưa có thông tin học vụ nào được ghi nhớ. Khi bạn chia sẻ khóa học, chuyên ngành, GPA hoặc môn đang nợ khi trò chuyện, EduBot sẽ tự động lưu vào đây.
        </div>
      `;
      return;
    }

    const cards = [];
    if (profile.cohort) {
      cards.push(`
        <div class="memory-field-card">
          <div class="memory-field-label">Khóa học</div>
          <div class="memory-field-value mono-num">${C.escapeHtml(profile.cohort)}</div>
        </div>
      `);
    }
    if (profile.major) {
      cards.push(`
        <div class="memory-field-card">
          <div class="memory-field-label">Chuyên ngành / Khoa</div>
          <div class="memory-field-value">${C.escapeHtml(profile.major)}</div>
        </div>
      `);
    }
    if (profile.current_gpa !== null && profile.current_gpa !== undefined) {
      cards.push(`
        <div class="memory-field-card">
          <div class="memory-field-label">GPA hiện tại (thang 4.0)</div>
          <div class="memory-field-value mono-num">${Number(profile.current_gpa).toFixed(2)}</div>
        </div>
      `);
    }
    if (profile.owed_credits !== null && profile.owed_credits !== undefined) {
      cards.push(`
        <div class="memory-field-card">
          <div class="memory-field-label">Tín chỉ đang nợ</div>
          <div class="memory-field-value mono-num">${Number(profile.owed_credits)} TC</div>
        </div>
      `);
    }
    if (Array.isArray(profile.owed_courses) && profile.owed_courses.length > 0) {
      cards.push(`
        <div class="memory-field-card is-full">
          <div class="memory-field-label">Môn đang nợ / học lại</div>
          <div class="memory-field-value">${C.escapeHtml(profile.owed_courses.join(", "))}</div>
        </div>
      `);
    }
    if (Array.isArray(profile.academic_notes) && profile.academic_notes.length > 0) {
      cards.push(`
        <div class="memory-field-card is-full">
          <div class="memory-field-label">Ghi chú học vụ</div>
          <div class="memory-field-value">${C.escapeHtml(profile.academic_notes.join("; "))}</div>
        </div>
      `);
    }

    dom.memoryProfileContent.innerHTML = `<div class="memory-profile-grid">${cards.join("")}</div>`;
  }

  async function openMemoryModal() {
    if (!state.student) {
      C.openStudentLoginModal(
        "Vui lòng đăng nhập MSSV để xem và quản lý hồ sơ ghi nhớ dài hạn của bạn.",
        "memory"
      );
      return;
    }

    if (dom.memoryProfileContent) {
      dom.memoryProfileContent.innerHTML = `<div class="skeleton-line" style="width:100%; height:44px;"></div>`;
    }
    if (dom.btnClearMemory) dom.btnClearMemory.disabled = true;
    if (dom.memoryUpdatedMeta) dom.memoryUpdatedMeta.hidden = true;
    C.openModal("modal-memory");

    try {
      const data = await api.getStudentMemory();
      state.studentMemory = data;
      updateMemoryBadgeUI(Boolean(data?.has_memory));
      renderMemoryModalContent(data);
    } catch (err) {
      if (C.handleStudentAuthExpired(err)) {
        C.closeModal("modal-memory");
        return;
      }
      if (dom.memoryProfileContent) {
        dom.memoryProfileContent.innerHTML = `<div class="inline-notice is-error">${C.escapeHtml(err?.message || "Không tải được hồ sơ ghi nhớ.")}</div>`;
      }
    }
  }

  async function handleClearMemory() {
    if (!state.student) return;
    const ok = await C.askConfirm({
      title: "Xóa hồ sơ ghi nhớ dài hạn?",
      message: "EduBot sẽ quên các thông tin khóa học, chuyên ngành, GPA và môn nợ đã tự động lưu trước đó.",
      confirmLabel: "Xóa bộ nhớ",
      danger: true,
    });
    if (!ok) return;

    if (dom.btnClearMemory) dom.btnClearMemory.disabled = true;
    try {
      await api.clearStudentMemory();
      const emptyData = {
        student_id: state.student.student_id,
        memory_profile: {},
        serialized_context: "",
        has_memory: false,
      };
      state.studentMemory = emptyData;
      updateMemoryBadgeUI(false);
      renderMemoryModalContent(emptyData);
      await loadProactiveNotifications({ silent: true });
      C.showToast("Đã xóa hồ sơ ghi nhớ dài hạn.", "success");
    } catch (err) {
      if (!C.handleStudentAuthExpired(err)) {
        C.showToast(err?.message || "Không thể xóa hồ sơ ghi nhớ.", "error");
      }
    }
  }

  function renderProactiveAlerts() {
    if (!dom.proactiveAlertsBar || !dom.proactiveAlertsInner) return;

    if (!state.student) {
      if (dom.btnToggleNotifications) dom.btnToggleNotifications.hidden = true;
      if (dom.notifBellBadge) dom.notifBellBadge.hidden = true;
      dom.proactiveAlertsInner.innerHTML = "";
      dom.proactiveAlertsBar.hidden = true;
      return;
    }

    const visibleAlerts = (state.notifications || []).filter(
      (item) => item && (item.ackable || !state.dismissedAlertIds.has(item.id))
    );
    const totalCount = visibleAlerts.length;

    if (dom.btnToggleNotifications) {
      dom.btnToggleNotifications.hidden = false;
    }
    if (dom.notifBellBadge) {
      dom.notifBellBadge.textContent = String(totalCount);
      dom.notifBellBadge.hidden = totalCount <= 0;
    }

    if (!totalCount || state.notificationsCollapsed) {
      dom.proactiveAlertsInner.innerHTML = "";
      dom.proactiveAlertsBar.hidden = true;
      return;
    }

    dom.proactiveAlertsInner.innerHTML = visibleAlerts
      .map((alert) => {
        const sevClass =
          alert.severity === "success"
            ? "is-success"
            : alert.severity === "error"
              ? "is-error"
              : alert.severity === "warning"
                ? "is-warning"
                : "is-info";
        const actionBtnHtml = alert.ackable && alert.request_id
          ? `<button type="button" class="btn btn-sm btn-secondary" data-ack-request-id="${C.escapeHtml(alert.request_id)}">Đã xem</button>`
          : `<button type="button" class="btn btn-sm btn-ghost" data-dismiss-alert-id="${C.escapeHtml(alert.id)}" aria-label="Ẩn thông báo">Ẩn</button>`;

        return `
          <div class="proactive-alert-item ${sevClass}" role="status">
            <div class="proactive-alert-body">
              <div class="proactive-alert-title">${C.escapeHtml(alert.title)}</div>
              <div class="proactive-alert-msg">${C.escapeHtml(alert.message)}</div>
            </div>
            <div class="proactive-alert-actions">
              ${actionBtnHtml}
            </div>
          </div>
        `;
      })
      .join("");

    dom.proactiveAlertsBar.hidden = false;
  }

  async function loadProactiveNotifications({ silent = true } = {}) {
    if (!state.student) {
      state.notifications = [];
      renderProactiveAlerts();
      return;
    }
    try {
      const data = await api.getProactiveNotifications();
      state.notifications = Array.isArray(data?.alerts) ? data.alerts : [];
      renderProactiveAlerts();
    } catch (err) {
      if (err?.status === 401) {
        C.handleStudentAuthExpired(err);
        return;
      }
      if (!silent) {
        C.showToast(err?.message || "Không tải được thông báo học vụ.", "error");
      }
    }
  }

  async function handleProactiveAlertClick(event) {
    const ackBtn = event.target.closest("[data-ack-request-id]");
    if (ackBtn) {
      const reqId = ackBtn.dataset.ackRequestId;
      if (!reqId) return;
      ackBtn.disabled = true;
      try {
        await api.ackNotifications([reqId]);
        state.notifications = state.notifications.filter((a) => a.request_id !== reqId);
        renderProactiveAlerts();
        C.showToast("Đã xác nhận xem thông báo duyệt đơn.", "success");
      } catch (err) {
        ackBtn.disabled = false;
        if (!C.handleStudentAuthExpired(err)) {
          C.showToast(err?.message || "Không thể xác nhận thông báo.", "error");
        }
      }
      return;
    }

    const dismissBtn = event.target.closest("[data-dismiss-alert-id]");
    if (dismissBtn) {
      const alertId = dismissBtn.dataset.dismissAlertId;
      if (alertId) {
        state.dismissedAlertIds.add(alertId);
        renderProactiveAlerts();
      }
    }
  }

  function stopNotificationPolling() {
    if (state.notifPollTimerId) {
      clearInterval(state.notifPollTimerId);
      state.notifPollTimerId = null;
    }
  }

  function startNotificationPolling() {
    stopNotificationPolling();
    if (!state.student || document.visibilityState !== "visible") {
      return;
    }
    state.notifPollTimerId = setInterval(() => {
      if (!state.student || document.visibilityState !== "visible") {
        if (document.visibilityState !== "visible") {
          stopNotificationPolling();
        }
        return;
      }
      loadProactiveNotifications({ silent: true });
    }, NOTIFICATION_POLL_INTERVAL_MS);
  }

  Object.assign(C, {
    updateMemoryBadgeUI,
    refreshStudentMemoryBadge,
    renderMemoryModalContent,
    openMemoryModal,
    handleClearMemory,
    renderProactiveAlerts,
    loadProactiveNotifications,
    handleProactiveAlertClick,
    stopNotificationPolling,
    startNotificationPolling,
  });
})(window);
