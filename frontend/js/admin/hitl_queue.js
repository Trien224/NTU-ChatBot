(function (global) {
  "use strict";

  const A = (global.NTUAdmin = global.NTUAdmin || {});
  const { api, state, dom, motion } = A;
  const { animateCounter } = motion;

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
                data-hitl-note="${A.escapeHtml(item.request_id)}"
                maxlength="500"
                placeholder="Ghi chú phê duyệt / lý do từ chối (tùy chọn)..."
                aria-label="Ghi chú quyết định cho ${A.escapeHtml(item.request_id)}"
              />
              <div class="hitl-decision-actions">
                <button type="button" class="btn btn-primary btn-sm" data-hitl-action="approved" data-hitl-id="${A.escapeHtml(item.request_id)}">
                  Duyệt
                </button>
                <button type="button" class="btn btn-danger btn-sm" data-hitl-action="rejected" data-hitl-id="${A.escapeHtml(item.request_id)}">
                  Từ chối
                </button>
              </div>
            </div>
          `
          : `
            <div class="hitl-reviewed-box">
              <span class="mono-num"><strong>Xử lý bởi:</strong> ${A.escapeHtml(item.reviewed_by || "ntu_admin")} · ${A.escapeHtml(A.formatDateTime(item.reviewed_at))}</span>
              ${item.review_note ? `<div class="hitl-review-note">Ghi chú: ${A.escapeHtml(item.review_note)}</div>` : ""}
            </div>
          `;

        return `
          <article class="hitl-card" data-hitl-card="${A.escapeHtml(item.request_id)}">
            <div class="hitl-card-head">
              <div class="hitl-card-badges">
                <span class="badge ${statusMeta.badge}">${A.escapeHtml(statusMeta.label)}</span>
                <span class="badge badge-blue">${A.escapeHtml(actionLabel)}</span>
                <strong class="mono-num hitl-request-id">${A.escapeHtml(item.request_id)}</strong>
              </div>
              <div class="hitl-card-meta mono-num">
                <span>MSSV: <strong>${A.escapeHtml(item.student_id)}</strong></span>
                <span>· ${A.escapeHtml(A.formatDateTime(item.created_at))}</span>
              </div>
            </div>
            <div class="hitl-card-body">
              <div class="hitl-summary">${A.escapeHtml(item.summary)}</div>
              ${detailsText ? `<div class="hitl-details">${A.escapeHtml(detailsText)}</div>` : ""}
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
        A.showToast(`Đã cập nhật ${state.approvals.length} yêu cầu HITL.`, "success");
      }
    } catch (err) {
      if (!A.handleAdminError(err, "Không thể tải danh sách yêu cầu phê duyệt HITL.")) {
        if (dom.adminApprovalsList) {
          dom.adminApprovalsList.innerHTML = `<div class="inline-notice is-error">${A.escapeHtml(err?.message || "Lỗi tải danh sách HITL.")}</div>`;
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
    const ok = await A.askConfirm({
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
      A.showToast(`Đã ${verb.toLowerCase()} yêu cầu ${requestId}.`, "success");
      await loadApprovals(false);
    } catch (err) {
      A.handleAdminError(err, `Không thể ${verb.toLowerCase()} yêu cầu ${requestId}.`);
      card?.querySelectorAll("[data-hitl-action]").forEach((el) => {
        el.disabled = false;
      });
    }
  }

  function bindHitlEvents() {
    dom.btnRefreshApprovals?.addEventListener("click", () => loadApprovals(true));
    dom.adminApprovalSearch?.addEventListener("input", renderApprovalsList);
    dom.adminApprovalFilterStatus?.addEventListener("change", renderApprovalsList);
    dom.adminApprovalsList?.addEventListener("click", handleApprovalListClick);
  }

  Object.assign(A, {
    HITL_ACTION_LABELS,
    HITL_STATUS_META,
    renderApprovalsSummary,
    renderApprovalsList,
    loadApprovals,
    handleApprovalListClick,
    bindHitlEvents,
  });
})(window);
