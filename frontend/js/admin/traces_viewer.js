(function (global) {
  "use strict";

  const A = (global.NTUAdmin = global.NTUAdmin || {});
  const { api, state, dom, motion } = A;
  const { animateCounter } = motion;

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
        return `<span class="trace-attr-chip mono-num"><strong>${A.escapeHtml(k)}:</strong> ${A.escapeHtml(displayVal)}</span>`;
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
                <span class="trace-wf-name mono-num">${A.escapeHtml(sp.name)}</span>
                ${eventHint ? `<span class="trace-wf-event">${A.escapeHtml(eventHint)}</span>` : ""}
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
        const routeBadge = tr.route ? `<span class="badge badge-blue">${A.escapeHtml(tr.route)}</span>` : "";
        const modelBadge = tr.model ? `<span class="badge badge-neutral mono-num">${A.escapeHtml(tr.model)}</span>` : "";
        const tokText = `${numFmt.format(Number(tr.total_tokens ?? 0))} tok`;
        const costText = `$${Number(tr.estimated_cost_usd ?? 0).toFixed(5)}`;
        const durText = `${Number(tr.duration_ms ?? 0).toFixed(1)} ms`;
        const qLenHint = Number.isInteger(tr.question_length) ? ` · ${tr.question_length} ký tự` : "";

        return `
          <article class="trace-card${isExpanded ? " is-open" : ""}" data-trace-id="${A.escapeHtml(tr.trace_id)}">
            <button
              type="button"
              class="trace-card-head"
              data-trace-toggle="${A.escapeHtml(tr.trace_id)}"
              aria-expanded="${isExpanded ? "true" : "false"}"
            >
              <div class="trace-head-left">
                <div class="trace-head-badges">
                  ${statusBadge}
                  <strong class="trace-head-name mono-num">${A.escapeHtml(tr.name || "trace")}</strong>
                  ${routeBadge}
                  ${modelBadge}
                  <span class="badge badge-neutral mono-num">${Number(tr.span_count ?? 0)} spans</span>
                </div>
                <div class="trace-head-meta mono-num">
                  <span>${A.escapeHtml(A.formatDateTime(tr.start_time_iso))}</span>
                  <span>· req: ${A.escapeHtml((tr.request_id || "-").slice(0, 12))}</span>
                  ${tr.student_id ? `<span>· SV: ${A.escapeHtml(tr.student_id)}</span>` : ""}
                  ${tr.session_id ? `<span>· sess: ${A.escapeHtml(tr.session_id.slice(0, 12))}</span>` : ""}
                  ${qLenHint ? `<span>${A.escapeHtml(qLenHint)}</span>` : ""}
                </div>
              </div>
              <div class="trace-head-right mono-num">
                <span class="trace-metric-pill">${A.escapeHtml(tokText)}</span>
                <span class="trace-metric-pill">${A.escapeHtml(costText)}</span>
                <span class="trace-dur-pill">${A.escapeHtml(durText)}</span>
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
        A.showToast(`Đã làm mới ${state.traces.length} lượt trace.`, "success");
      }
    } catch (err) {
      if (!A.handleAdminError(err, "Không thể tải danh sách OpenTelemetry traces.")) {
        dom.adminTracesList.innerHTML = `<div class="inline-notice is-error">${A.escapeHtml(err?.message || "Lỗi tải traces.")}</div>`;
      }
    }
  }

  function bindTracesEvents() {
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
  }

  Object.assign(A, {
    getStageBadgeClass,
    computeSpanDepthMap,
    renderTracesSummary,
    renderSpanAttributesPills,
    renderTraceWaterfall,
    renderTracesList,
    loadTraces,
    bindTracesEvents,
  });
})(window);
