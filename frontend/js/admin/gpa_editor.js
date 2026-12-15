(function (global) {
  "use strict";

  const A = (global.NTUAdmin = global.NTUAdmin || {});
  const { api, state, dom } = A;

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
      <td><input id="gpa-scale-grade-${idx}" name="grade_scale[${idx}][grade]" type="text" class="form-input admin-grade-input admin-grade-num" data-field="grade" maxlength="8" autocomplete="off" aria-label="Điểm chữ dòng ${rowNum}" value="${A.escapeHtml(item.grade)}" placeholder="A+" /></td>
      <td><input id="gpa-scale-min-${idx}" name="grade_scale[${idx}][min_score10]" type="number" class="form-input mono-num admin-grade-num" data-field="min_score10" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm tối thiểu thang 10 dòng ${rowNum}" value="${A.escapeHtml(item.min_score10)}" /></td>
      <td><input id="gpa-scale-max-${idx}" name="grade_scale[${idx}][max_score10]" type="number" class="form-input mono-num admin-grade-num" data-field="max_score10" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm tối đa thang 10 dòng ${rowNum}" value="${A.escapeHtml(item.max_score10)}" /></td>
      <td><input id="gpa-scale-gpa4-${idx}" name="grade_scale[${idx}][gpa4]" type="number" class="form-input mono-num admin-grade-num" data-field="gpa4" min="0" max="4" step="0.1" autocomplete="off" aria-label="Điểm thang 4 dòng ${rowNum}" value="${A.escapeHtml(item.gpa4)}" /></td>
      <td><input id="gpa-scale-label-${idx}" name="grade_scale[${idx}][label]" type="text" class="form-input admin-grade-input" data-field="label" maxlength="60" autocomplete="off" aria-label="Nhãn xếp loại dòng ${rowNum}" value="${A.escapeHtml(item.label)}" placeholder="Nhãn xếp loại" /></td>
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
      ? `Cập nhật lần cuối: ${A.formatDateTime(cfg.updated_at)}`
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
      A.handleAdminError(err, "Không tải được cấu hình GPA & Học bổng.");
    }
  }

  async function handleSaveGpaConfig() {
    if (!validateWeightsRealTime()) {
      A.showToast("Tổng trọng số điểm quá trình và điểm thi phải bằng 100%.", "warning");
      return;
    }

    const payload = collectGpaPayload();
    if (!payload.grade_scale.length) {
      A.showToast("Bảng quy đổi thang điểm không được để trống.", "warning");
      return;
    }

    dom.btnAdminGpaSave.disabled = true;
    dom.btnAdminGpaSave.textContent = "Đang lưu...";
    try {
      const saved = await api.updateGpaConfig(payload);
      populateGpaForm(saved);
      A.showToast("Đã lưu cấu hình GPA & Học bổng mới.", "success");
    } catch (err) {
      A.handleAdminError(err, "Không thể lưu cấu hình GPA.");
    } finally {
      dom.btnAdminGpaSave.textContent = "Lưu cấu hình";
      validateWeightsRealTime();
    }
  }

  async function handleResetGpaConfig() {
    const ok = await A.askConfirm({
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
      A.showToast("Đã khôi phục cấu hình GPA về chuẩn mặc định NTU.", "success");
    } catch (err) {
      A.handleAdminError(err, "Không thể khôi phục cấu hình GPA.");
    } finally {
      dom.btnAdminGpaReset.disabled = false;
    }
  }

  function bindGpaEvents() {
    dom.gpaProcessWeight.addEventListener("input", validateWeightsRealTime);
    dom.gpaFinalWeight.addEventListener("input", validateWeightsRealTime);
    dom.btnAddGradeRow.addEventListener("click", () => appendGradeScaleRow());
    dom.adminGradeScaleTbody.addEventListener("click", (e) => {
      const rmBtn = e.target.closest("[data-grade-remove]");
      if (!rmBtn) return;
      if (dom.adminGradeScaleTbody.querySelectorAll("tr").length <= 1) {
        A.showToast("Bảng quy đổi phải giữ lại ít nhất 1 bậc điểm.", "warning");
        return;
      }
      rmBtn.closest("tr")?.remove();
      reindexGradeScaleRows();
    });
    dom.btnAdminGpaSave.addEventListener("click", handleSaveGpaConfig);
    dom.btnAdminGpaReset.addEventListener("click", handleResetGpaConfig);
  }

  Object.assign(A, {
    reindexGradeScaleRows,
    renderGradeScaleRows,
    appendGradeScaleRow,
    populateGpaForm,
    validateWeightsRealTime,
    collectGpaPayload,
    loadGpaConfig,
    handleSaveGpaConfig,
    handleResetGpaConfig,
    bindGpaEvents,
  });
})(window);
