(function (global) {
  "use strict";

  const C = (global.NTUChat = global.NTUChat || {});
  const { api, state, dom } = C;
  const { animateCounter, staggerReveal } = C.motion;

  /* ==========================================================================
     Message Stream Rendering, Sources, Copy & Web Speech TTS
     ========================================================================== */

  function appendUserMessage(text) {
    const row = document.createElement("div");
    row.className = "msg-row-user";

    const bubble = document.createElement("div");
    bubble.className = "msg-user-bubble";
    bubble.textContent = text;

    row.appendChild(bubble);
    dom.messagesList.appendChild(row);
    return row;
  }

  function appendAssistantMessageShell({ animateRow = true, streaming = true } = {}) {
    const wrap = document.createElement("article");
    wrap.className = "msg-assistant";

    const byline = document.createElement("div");
    byline.className = "assistant-byline";
    byline.innerHTML = `
      <svg viewBox="0 0 32 32" fill="none" aria-hidden="true">
        <rect width="32" height="32" rx="8" fill="#005BAA"/>
        <path d="M8.5 22.5V9.5h3.1l5.7 7.6V9.5h3.2v13h-3l-5.8-7.7v7.7H8.5z" fill="#FFFFFF"/>
      </svg>
      <span>NTU EduBot</span>
    `;

    const indicator = document.createElement("span");
    indicator.className = "stream-indicator";
    indicator.hidden = !streaming;
    indicator.innerHTML = `<svg class="stream-spinner" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-6.219-8.56"/></svg><span>Đang tra cứu...</span>`;
    byline.appendChild(indicator);

    const sourcesEl = document.createElement("div");
    sourcesEl.className = "sources-strip";
    sourcesEl.hidden = true;

    const bodyEl = document.createElement("div");
    bodyEl.className = "markdown-body";

    const escalationEl = document.createElement("div");
    escalationEl.className = "escalation-banner";
    escalationEl.hidden = true;
    escalationEl.setAttribute("role", "status");

    const actionsEl = document.createElement("div");
    actionsEl.className = "msg-actions";
    actionsEl.hidden = true;
    actionsEl.innerHTML = `
      <button type="button" class="msg-action-btn" data-msg-action="copy" title="Sao chép nội dung">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>
        <span>Sao chép</span>
      </button>
      <button type="button" class="msg-action-btn" data-msg-action="tts" title="Đọc to câu trả lời">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
        <span>Đọc to</span>
      </button>
    `;

    wrap.append(byline, sourcesEl, bodyEl, escalationEl, actionsEl);
    dom.messagesList.appendChild(wrap);

    if (animateRow) {
      staggerReveal([wrap]);
    }

    const stateObj = {
      wrap,
      indicator,
      sourcesEl,
      bodyEl,
      escalationEl,
      actionsEl,
      rawText: "",
    };
    wrap._msgState = stateObj;
    return stateObj;
  }

  function renderEscalationBanner(escalationEl, { reason = "", confidence = null, question = "" } = {}) {
    if (!escalationEl) return;
    const cleanReason =
      String(reason || "").trim() ||
      "Trường hợp ngoại lệ hoặc chưa đủ căn cứ quy chế chi tiết, cần Phòng Giáo vụ xác nhận trực tiếp.";
    const confText =
      typeof confidence === "number" && Number.isFinite(confidence)
        ? `<span class="escalation-confidence-badge">Độ tin cậy ${Math.round(confidence * 100)}%</span>`
        : "";

    escalationEl.innerHTML = `
      <div class="escalation-banner-head">
        <span class="escalation-banner-title">Ca này cần Phòng Giáo vụ hỗ trợ trực tiếp</span>
        ${confText}
      </div>
      <p class="escalation-banner-reason">${C.escapeHtml(cleanReason)}</p>
      <div class="escalation-banner-actions">
        <button
          type="button"
          class="escalation-hitl-btn"
          data-escalation-action="prepare-hitl"
          data-question="${C.escapeHtml(String(question || "").slice(0, 300))}"
          data-reason="${C.escapeHtml(cleanReason.slice(0, 300))}"
        >Gửi yêu cầu Giáo vụ</button>
        <a class="escalation-hotline-link" href="tel:0981924302">Hotline NTU: 0981.924.302</a>
      </div>
    `;
    escalationEl.hidden = false;
  }

  function renderSourcesStrip(sourcesEl, sources, { animate = true } = {}) {
    sourcesEl.innerHTML = "";
    if (!Array.isArray(sources) || sources.length === 0) {
      sourcesEl.hidden = true;
      return;
    }

    const pills = [];
    sources.forEach((src, index) => {
      const pill = document.createElement("button");
      pill.type = "button";
      pill.className = "source-pill";
      if (src.source_type === "student" || src.source_type === "student_upload") {
        pill.classList.add("is-student");
      }

      const articlePart = [src.article, src.clause].filter(Boolean).join(" · ");
      const titlePart = src.doc_title || src.title || src.filename || "Quy chế NTU";
      const label = articlePart ? `${articlePart} — ${titlePart}` : titlePart;

      const idxSpan = document.createElement("span");
      idxSpan.className = "source-pill-idx";
      idxSpan.textContent = `[${index + 1}]`;

      const labelSpan = document.createElement("span");
      labelSpan.className = "source-pill-label";
      labelSpan.textContent = label;
      labelSpan.title = label;

      pill.append(idxSpan, labelSpan);

      if (typeof src.score === "number" && src.score > 0) {
        const scoreSpan = document.createElement("span");
        scoreSpan.className = "source-pill-score";
        scoreSpan.textContent = `${Math.round(src.score * 100)}%`;
        pill.appendChild(scoreSpan);
      }

      state.sourceDataMap.set(pill, src);
      sourcesEl.appendChild(pill);
      pills.push(pill);
    });

    sourcesEl.hidden = false;
    if (animate) {
      staggerReveal(pills);
    }
  }

  async function handleSourcePillClick(pillEl) {
    const src = state.sourceDataMap.get(pillEl);
    if (!src) return;

    const docId = C.extractDocIdFromSource(src);
    const titleText = src.doc_title || src.title || src.filename || "Tài liệu trích dẫn";
    const isStudentSource = src.source_type === "student" || src.source_type === "student_upload";

    dom.docDetailTitle.textContent = titleText;
    dom.docDetailScopeBadge.textContent = isStudentSource ? "Tài liệu cá nhân" : "Quy chế chính thức NTU";
    dom.docDetailScopeBadge.className = isStudentSource ? "badge badge-amber" : "badge badge-blue";
    dom.docDetailFilename.textContent = src.filename || (docId || "Văn bản");
    dom.docDetailChunks.textContent = src.article ? [src.article, src.clause].filter(Boolean).join(" · ") : "Trích dẫn";

    if (src.content && String(src.content).trim()) {
      dom.docDetailExcerptText.textContent = src.content;
      dom.docDetailExcerptBox.hidden = false;
    } else {
      dom.docDetailExcerptBox.hidden = true;
    }

    dom.docDetailFileLink.hidden = true;
    dom.docDetailContent.textContent = "Đang tải toàn văn tài liệu...";
    C.openModal("modal-doc-detail");

    if (!docId) {
      dom.docDetailContent.textContent = src.content || "Không có mã tài liệu để tải toàn văn.";
      return;
    }

    try {
      const detail = await api.getDocumentDetail(docId, state.student?.student_id || null);
      dom.docDetailTitle.textContent = detail.title || titleText;
      dom.docDetailFilename.textContent = detail.filename || src.filename || docId;
      dom.docDetailChunks.textContent = `${detail.total_chunks || 0} đoạn trích`;
      dom.docDetailContent.textContent = detail.content || src.content || "(Tài liệu trống)";

      if (detail.has_file) {
        dom.docDetailFileLink.href = api.getDocumentFileUrl(docId, state.student?.student_id || null);
        dom.docDetailFileLink.hidden = false;
      }
    } catch (err) {
      dom.docDetailContent.textContent = src.content || `Không tải được toàn văn: ${err.message}`;
    }
  }

  function stopSpeechPlayback() {
    if (typeof window.speechSynthesis !== "undefined") {
      window.speechSynthesis.cancel();
    }
    if (state.speakingButtonEl) {
      state.speakingButtonEl.classList.remove("is-speaking");
      const label = state.speakingButtonEl.querySelector("span");
      if (label) label.textContent = "Đọc to";
      state.speakingButtonEl = null;
    }
  }

  async function handleMessageActionClick(event) {
    const pill = event.target.closest(".source-pill");
    if (pill) {
      await handleSourcePillClick(pill);
      return;
    }

    const escalationBtn = event.target.closest('[data-escalation-action="prepare-hitl"]');
    if (escalationBtn) {
      if (!state.student) {
        C.openStudentLoginModal("Vui lòng đăng nhập MSSV để gửi phiếu yêu cầu lên Phòng Giáo vụ.");
        return;
      }
      const q = escalationBtn.dataset.question || "";
      const reason = escalationBtn.dataset.reason || "";
      const qPart = q ? ` cho câu hỏi: "${q}"` : "";
      const rPart = reason ? ` (Lý do: ${reason})` : "";
      dom.chatInput.value = `Hãy gửi yêu cầu lên Phòng Giáo vụ hỗ trợ trực tiếp${qPart}${rPart}.`;
      autoResizeComposer();
      dom.chatInput.focus();
      C.showToast("Đã soạn sẵn yêu cầu gửi Phòng Giáo vụ — bấm Gửi để lập phiếu chờ duyệt.", "info");
      return;
    }

    const actionBtn = event.target.closest("[data-msg-action]");
    if (!actionBtn) return;

    const article = actionBtn.closest(".msg-assistant");
    const msgState = article?._msgState;
    const rawText = msgState?.rawText || article?.querySelector(".markdown-body")?.textContent || "";
    const action = actionBtn.dataset.msgAction;

    if (action === "copy") {
      try {
        await navigator.clipboard.writeText(rawText);
        C.showToast("Đã sao chép nội dung trả lời.", "success");
      } catch {
        C.showToast("Trình duyệt không cho phép sao chép tự động.", "warning");
      }
    } else if (action === "tts") {
      if (typeof window.speechSynthesis === "undefined") {
        C.showToast("Trình duyệt hiện tại không hỗ trợ đọc giọng nói (Web Speech API).", "warning");
        return;
      }

      if (state.speakingButtonEl === actionBtn) {
        stopSpeechPlayback();
        return;
      }

      stopSpeechPlayback();

      const spokenText = C.normalizeTextForSpeech(rawText);
      if (!spokenText) {
        C.showToast("Không có nội dung văn bản để đọc.", "info");
        return;
      }

      if (!state.voiceConfig) {
        try {
          state.voiceConfig = await api.getVoiceConfig();
        } catch {
          state.voiceConfig = { lang: "vi-VN", rate: 1.0, pitch: 1.0 };
        }
      }

      const utterance = new SpeechSynthesisUtterance(spokenText);
      utterance.lang = state.voiceConfig.lang || "vi-VN";
      utterance.rate = Number(state.voiceConfig.rate || 1.0);
      utterance.pitch = Number(state.voiceConfig.pitch || 1.0);

      const voices = window.speechSynthesis.getVoices();
      const viVoice = voices.find((v) => v.lang && v.lang.toLowerCase().startsWith("vi"));
      if (viVoice) {
        utterance.voice = viVoice;
      }

      state.speakingButtonEl = actionBtn;
      actionBtn.classList.add("is-speaking");
      const labelSpan = actionBtn.querySelector("span");
      if (labelSpan) labelSpan.textContent = "Dừng đọc";

      const cleanup = () => {
        if (state.speakingButtonEl === actionBtn) {
          actionBtn.classList.remove("is-speaking");
          if (labelSpan) labelSpan.textContent = "Đọc to";
          state.speakingButtonEl = null;
        }
      };
      utterance.onend = cleanup;
      utterance.onerror = cleanup;

      window.speechSynthesis.speak(utterance);
    }
  }

  /* ==========================================================================
     Sending Chat Messages & SSE Streaming
     ========================================================================== */

  function updateSendButtonUI() {
    const streaming = state.isStreaming;
    const hasText = Boolean(dom.chatInput && dom.chatInput.value.trim().length > 0);
    dom.btnSendOrStop.disabled = !streaming && !hasText;
    dom.btnSendOrStop.classList.toggle("is-streaming", streaming);
    dom.btnSendOrStop.classList.toggle("is-ready", !streaming && hasText);
    dom.iconSend.hidden = streaming;
    dom.iconStop.hidden = !streaming;
    dom.btnSendOrStop.title = streaming ? "Dừng trả lời" : "Gửi câu hỏi (Enter)";
    dom.btnSendOrStop.setAttribute("aria-label", streaming ? "Dừng trả lời" : "Gửi câu hỏi");
  }

  function autoResizeComposer() {
    const el = dom.chatInput;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 180)}px`;
    updateSendButtonUI();
  }

  async function handleSendOrStop() {
    if (state.isStreaming && state.streamAbortController) {
      state.streamAbortController.abort();
      return;
    }

    const question = dom.chatInput.value.trim();
    if (!question) return;
    if (state.isUploading) {
      C.showToast("Vui lòng đợi tài liệu đang xử lý hoàn tất.", "info");
      return;
    }

    dom.chatInput.value = "";
    autoResizeComposer();

    dom.emptyState.hidden = true;
    dom.messagesList.hidden = false;

    appendUserMessage(question);
    const assistantUI = appendAssistantMessageShell({ animateRow: true, streaming: true });
    C.scrollToBottom(true);

    const abortController = new AbortController();
    state.isStreaming = true;
    state.streamAbortController = abortController;
    updateSendButtonUI();

    let rafScheduled = false;
    const flushMarkdown = () => {
      rafScheduled = false;
      const stickBottom = C.isNearBottom(dom.chatViewport, 110);
      assistantUI.bodyEl.innerHTML = C.renderMarkdownSafe(assistantUI.rawText);
      if (stickBottom) {
        C.scrollToBottom(false);
      }
    };

    try {
      const result = await api.streamChat(
        {
          session_id: state.sessionId,
          question,
          top_k: 5,
          student_id: state.student?.student_id || null,
          active_doc_ids: state.activeDocs.map((d) => d.doc_id),
          search_mode: state.searchMode,
        },
        {
          signal: abortController.signal,
          onSources(sources) {
            renderSourcesStrip(assistantUI.sourcesEl, sources, { animate: true });
            const pulseLabel = assistantUI.indicator.querySelector("span:last-child");
            if (pulseLabel) pulseLabel.textContent = "Đang soạn câu trả lời...";
          },
          onMessage(token) {
            assistantUI.rawText += token;
            if (!rafScheduled) {
              rafScheduled = true;
              requestAnimationFrame(flushMarkdown);
            }
          },
          onDone(donePayload) {
            assistantUI.bodyEl.innerHTML = C.renderMarkdownSafe(assistantUI.rawText);
            assistantUI.indicator.hidden = true;
            if (donePayload && donePayload.can_nguoi_xu_ly === true) {
              renderEscalationBanner(assistantUI.escalationEl, {
                reason: donePayload.ly_do_chuyen_giao_vu || "",
                confidence: typeof donePayload.do_tin_cay === "number" ? donePayload.do_tin_cay : null,
                question,
              });
            }
            assistantUI.actionsEl.hidden = !assistantUI.rawText.trim();
            C.scrollToBottom(false);
          },
          onError(err) {
            assistantUI.indicator.hidden = true;
            if (!assistantUI.rawText.trim()) {
              assistantUI.bodyEl.innerHTML = `<div class="inline-notice is-error">${C.escapeHtml(err.message)}</div>`;
            }
            C.showToast(err.message || "Lỗi khi tạo câu trả lời.", "error");
          },
        }
      );

      if (result?.aborted) {
        assistantUI.indicator.hidden = true;
        if (assistantUI.rawText.trim()) {
          assistantUI.bodyEl.innerHTML = C.renderMarkdownSafe(assistantUI.rawText);
          assistantUI.actionsEl.hidden = false;
        } else {
          assistantUI.bodyEl.innerHTML = `<p style="color:var(--text-muted); font-style:italic;">Đã dừng tạo phản hồi.</p>`;
        }
        C.showToast("Đã dừng luồng phản hồi.", "info");
      } else if (state.student) {
        state.sessionPersisted = true;
        await C.loadSidebarSessions();
        const updatedSession = state.sessions.find((s) => s.session_id === state.sessionId);
        if (updatedSession && updatedSession.title) {
          C.updateSessionTitle(updatedSession.title);
        }
        setTimeout(() => {
          if (state.student) {
            C.refreshStudentMemoryBadge();
            C.loadProactiveNotifications({ silent: true });
          }
        }, 350);
      }
    } catch (err) {
      assistantUI.indicator.hidden = true;
      const msg = err?.message || "Không thể kết nối máy chủ NTU EduBot.";
      assistantUI.bodyEl.innerHTML = `<div class="inline-notice is-error">${C.escapeHtml(msg)}</div>`;
      C.showToast(msg, "error");
    } finally {
      state.isStreaming = false;
      state.streamAbortController = null;
      updateSendButtonUI();
      dom.chatInput.focus();
    }
  }

  /* ==========================================================================
     Quick GPA Calculator Modal (/api/v1/chat/gpa-config)
     ========================================================================== */

  function getFallbackGpaConfig() {
    return {
      process_weight: 40,
      final_weight: 60,
      grade_scale: [
        { grade: "A", min_score10: 8.5, max_score10: 10.0, gpa4: 4.0, label: "Giỏi / Xuất sắc" },
        { grade: "B+", min_score10: 8.0, max_score10: 8.4, gpa4: 3.5, label: "Khá giỏi" },
        { grade: "B", min_score10: 7.0, max_score10: 7.9, gpa4: 3.0, label: "Khá" },
        { grade: "C+", min_score10: 6.5, max_score10: 6.9, gpa4: 2.5, label: "Trung bình khá" },
        { grade: "C", min_score10: 5.5, max_score10: 6.4, gpa4: 2.0, label: "Trung bình" },
        { grade: "D+", min_score10: 5.0, max_score10: 5.4, gpa4: 1.5, label: "Trung bình yếu" },
        { grade: "D", min_score10: 4.0, max_score10: 4.9, gpa4: 1.0, label: "Yếu (Đạt)" },
        { grade: "F", min_score10: 0.0, max_score10: 3.9, gpa4: 0.0, label: "Kém (Học lại)" },
      ],
      scholarship_rules: {
        min_credits: 15,
        xuat_sac_gpa: 3.6,
        xuat_sac_drl: 90,
        xuat_sac_reward: "120% học phí",
        gioi_gpa: 3.2,
        gioi_drl: 80,
        gioi_reward: "100% học phí",
        kha_gpa: 2.5,
        kha_drl: 80,
        kha_reward: "80% học phí",
        trung_binh_gpa: 2.0,
        warning_gpa_sem1: 0.8,
        warning_gpa_next: 1.0,
        warning_max_f_credits: 24,
      },
    };
  }

  function mapScore10ToGrade(score10, gradeScale) {
    const rounded = Math.round(Math.min(10, Math.max(0, score10)) * 10) / 10;
    const sorted = [...gradeScale].sort((a, b) => b.min_score10 - a.min_score10);
    for (const item of sorted) {
      if (rounded >= Number(item.min_score10)) {
        return { rounded, item };
      }
    }
    const last = sorted[sorted.length - 1] || { grade: "F", gpa4: 0.0, label: "Kém" };
    return { rounded, item: last };
  }

  function renderGpaConfigMeta() {
    const cfg = state.gpaConfig || getFallbackGpaConfig();
    dom.gpaFormulaBadge.textContent = `Trọng số: ${cfg.process_weight}% QT · ${cfg.final_weight}% Thi`;

    dom.gpaScaleBody.innerHTML = "";
    for (const g of cfg.grade_scale || []) {
      const tr = document.createElement("tr");
      tr.innerHTML = `
        <td><strong>${C.escapeHtml(g.grade)}</strong></td>
        <td class="mono-num">${Number(g.min_score10).toFixed(1)} – ${Number(g.max_score10).toFixed(1)}</td>
        <td class="mono-num">${Number(g.gpa4).toFixed(1)}</td>
        <td>${C.escapeHtml(g.label)}</td>
      `;
      dom.gpaScaleBody.appendChild(tr);
    }
  }

  const GPA_ROW_FIELDS = [
    { selector: ".gpa-row-name", field: "name", label: "Tên học phần" },
    { selector: ".gpa-row-credits", field: "credits", label: "Số tín chỉ" },
    { selector: ".gpa-row-qt", field: "qt", label: "Điểm quá trình" },
    { selector: ".gpa-row-thi", field: "thi", label: "Điểm cuối kỳ" },
  ];

  function reindexGpaRows() {
    dom.gpaRows.querySelectorAll(".gpa-row-grid").forEach((row, idx) => {
      const rowNum = idx + 1;
      for (const { selector, field, label } of GPA_ROW_FIELDS) {
        const input = row.querySelector(selector);
        if (!input) continue;
        input.id = `gpa-row-${idx}-${field}`;
        input.name = `gpa_rows[${idx}][${field}]`;
        input.setAttribute("aria-label", `${label} dòng ${rowNum}`);
      }
      const rmBtn = row.querySelector("[data-gpa-remove]");
      if (rmBtn) {
        rmBtn.setAttribute("aria-label", `Xóa học phần dòng ${rowNum}`);
      }
    });
  }

  function addGpaRow(preset = { name: "", credits: 3, qt: "", thi: "" }, explicitIdx = null) {
    const idx = Number.isInteger(explicitIdx)
      ? explicitIdx
      : dom.gpaRows.querySelectorAll(".gpa-row-grid").length;
    const rowNum = idx + 1;
    const row = document.createElement("div");
    row.className = "gpa-row-grid";
    row.innerHTML = `
      <input id="gpa-row-${idx}-name" name="gpa_rows[${idx}][name]" type="text" class="form-input gpa-row-name" autocomplete="off" aria-label="Tên học phần dòng ${rowNum}" placeholder="Tên học phần" value="${C.escapeHtml(preset.name)}" />
      <input id="gpa-row-${idx}-credits" name="gpa_rows[${idx}][credits]" type="number" class="form-input mono-num gpa-row-credits" min="1" max="15" step="1" autocomplete="off" aria-label="Số tín chỉ dòng ${rowNum}" placeholder="TC" value="${C.escapeHtml(preset.credits)}" />
      <input id="gpa-row-${idx}-qt" name="gpa_rows[${idx}][qt]" type="number" class="form-input mono-num gpa-row-qt" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm quá trình dòng ${rowNum}" placeholder="Đ.QT" value="${C.escapeHtml(preset.qt)}" />
      <input id="gpa-row-${idx}-thi" name="gpa_rows[${idx}][thi]" type="number" class="form-input mono-num gpa-row-thi" min="0" max="10" step="0.1" autocomplete="off" aria-label="Điểm cuối kỳ dòng ${rowNum}" placeholder="Đ.Thi" value="${C.escapeHtml(preset.thi)}" />
      <span class="badge badge-neutral mono-num gpa-row-result">-</span>
      <button type="button" class="icon-btn" data-gpa-remove="1" title="Xóa học phần" aria-label="Xóa học phần dòng ${rowNum}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    `;
    dom.gpaRows.appendChild(row);
  }

  function recalculateGpa() {
    const cfg = state.gpaConfig || getFallbackGpaConfig();
    const wQt = Number(cfg.process_weight ?? 40) / 100;
    const wThi = Number(cfg.final_weight ?? 60) / 100;
    const rules = cfg.scholarship_rules || getFallbackGpaConfig().scholarship_rules;

    let totalCredits = 0;
    let weighted10 = 0;
    let weighted4 = 0;
    let fCredits = 0;
    let hasBelowC = false;

    dom.gpaRows.querySelectorAll(".gpa-row-grid").forEach((row) => {
      const credits = parseFloat(row.querySelector(".gpa-row-credits")?.value || "");
      const qt = parseFloat(row.querySelector(".gpa-row-qt")?.value || "");
      const thi = parseFloat(row.querySelector(".gpa-row-thi")?.value || "");
      const badge = row.querySelector(".gpa-row-result");

      if (!Number.isFinite(credits) || credits <= 0 || !Number.isFinite(qt) || !Number.isFinite(thi)) {
        if (badge) {
          badge.textContent = "-";
          badge.className = "badge badge-neutral mono-num gpa-row-result";
        }
        return;
      }

      const safeQt = Math.min(10, Math.max(0, qt));
      const safeThi = Math.min(10, Math.max(0, thi));
      const score10 = safeQt * wQt + safeThi * wThi;
      const { rounded, item } = mapScore10ToGrade(score10, cfg.grade_scale || []);

      totalCredits += credits;
      weighted10 += rounded * credits;
      weighted4 += Number(item.gpa4) * credits;

      if (Number(item.gpa4) < 2.0) {
        hasBelowC = true;
      }
      if (String(item.grade).toUpperCase() === "F") {
        fCredits += credits;
      }

      if (badge) {
        badge.textContent = `${item.grade} (${rounded.toFixed(1)})`;
        if (item.grade === "F") {
          badge.className = "badge badge-red mono-num gpa-row-result";
        } else if (Number(item.gpa4) >= 3.0) {
          badge.className = "badge badge-blue mono-num gpa-row-result";
        } else {
          badge.className = "badge badge-neutral mono-num gpa-row-result";
        }
      }
    });

    const gpa4 = totalCredits > 0 ? weighted4 / totalCredits : 0;
    const gpa10 = totalCredits > 0 ? weighted10 / totalCredits : 0;

    animateCounter(dom.gpaVal4, Number(gpa4.toFixed(2)), "", 2);
    animateCounter(dom.gpaVal10, Number(gpa10.toFixed(2)), "", 2);
    animateCounter(dom.gpaValCredits, totalCredits, "", 0);

    let rankText = "Chưa có dữ liệu";
    if (totalCredits > 0) {
      if (gpa4 >= rules.xuat_sac_gpa) rankText = "Xuất sắc";
      else if (gpa4 >= rules.gioi_gpa) rankText = "Giỏi";
      else if (gpa4 >= rules.kha_gpa) rankText = "Khá";
      else if (gpa4 >= rules.trung_binh_gpa) rankText = "Trung bình";
      else rankText = "Yếu / Kém";
    }
    dom.gpaValRank.textContent = rankText;

    const drl = parseFloat(dom.gpaDrlInput.value || "0");
    const isSem1 = Boolean(dom.gpaSem1Check.checked);
    const warnThreshold = isSem1 ? Number(rules.warning_gpa_sem1) : Number(rules.warning_gpa_next);

    dom.gpaStandingBox.className = "gpa-standing-box";
    if (totalCredits === 0) {
      dom.gpaStandingBox.textContent = "Nhập điểm quá trình, điểm cuối kỳ và số tín chỉ để tính GPA và xét học bổng KKHT.";
      return;
    }

    if (gpa4 < warnThreshold || fCredits > Number(rules.warning_max_f_credits)) {
      dom.gpaStandingBox.classList.add("is-warning");
      dom.gpaStandingBox.textContent = `Cảnh báo học vụ: GPA ${gpa4.toFixed(2)} thấp hơn ngưỡng ${warnThreshold.toFixed(2)} (hoặc tổng tín chỉ F vượt ${rules.warning_max_f_credits} TC).`;
      return;
    }

    if (totalCredits < Number(rules.min_credits)) {
      dom.gpaStandingBox.textContent = `Chưa đủ ${rules.min_credits} tín chỉ trong kỳ để xét học bổng KKHT (hiện có ${totalCredits} TC).`;
      return;
    }

    if (hasBelowC) {
      dom.gpaStandingBox.textContent = "Chưa đủ điều kiện xét học bổng KKHT do có học phần dưới điểm C (D+, D hoặc F).";
      return;
    }

    if (gpa4 >= Number(rules.xuat_sac_gpa) && drl >= Number(rules.xuat_sac_drl)) {
      dom.gpaStandingBox.classList.add("is-success");
      dom.gpaStandingBox.textContent = `Đủ điều kiện Học bổng Xuất sắc (${rules.xuat_sac_reward}) — GPA ≥ ${rules.xuat_sac_gpa} và ĐRL ≥ ${rules.xuat_sac_drl}.`;
    } else if (gpa4 >= Number(rules.gioi_gpa) && drl >= Number(rules.gioi_drl)) {
      dom.gpaStandingBox.classList.add("is-success");
      dom.gpaStandingBox.textContent = `Đủ điều kiện Học bổng Giỏi (${rules.gioi_reward}) — GPA ≥ ${rules.gioi_gpa} và ĐRL ≥ ${rules.gioi_drl}.`;
    } else if (gpa4 >= Number(rules.kha_gpa) && drl >= Number(rules.kha_drl)) {
      dom.gpaStandingBox.classList.add("is-success");
      dom.gpaStandingBox.textContent = `Đủ điều kiện Học bổng Khá (${rules.kha_reward}) — GPA ≥ ${rules.kha_gpa} và ĐRL ≥ ${rules.kha_drl}.`;
    } else {
      dom.gpaStandingBox.textContent = `Không thuộc diện cảnh báo học vụ. Cần GPA ≥ ${rules.kha_gpa} và ĐRL ≥ ${rules.kha_drl} để xét học bổng Khá.`;
    }
  }

  async function openGpaModal() {
    C.openModal("modal-gpa");

    if (!state.gpaConfig) {
      try {
        state.gpaConfig = await api.getGpaConfig();
      } catch {
        state.gpaConfig = getFallbackGpaConfig();
        C.showToast("Đang dùng công thức GPA chuẩn NTU mặc định.", "warning");
      }
    }
    renderGpaConfigMeta();

    if (dom.gpaRows.children.length === 0) {
      addGpaRow({ name: "Lập trình Python", credits: 3, qt: 8.5, thi: 8.8 });
      addGpaRow({ name: "Cơ sở dữ liệu", credits: 4, qt: 8.0, thi: 8.2 });
      addGpaRow({ name: "Mạng máy tính", credits: 3, qt: 7.5, thi: 8.0 });
    }
    recalculateGpa();
  }

  function fillSampleGpaRows() {
    dom.gpaRows.innerHTML = "";
    const samples = [
      { name: "Trí tuệ Nhân tạo", credits: 4, qt: 9.0, thi: 9.2 },
      { name: "Phát triển Ứng dụng Web", credits: 4, qt: 8.5, thi: 8.7 },
      { name: "Cấu trúc Dữ liệu & Giải thuật", credits: 4, qt: 8.2, thi: 8.5 },
      { name: "Tiếng Anh Chuyên ngành", credits: 3, qt: 8.0, thi: 8.6 },
    ];
    samples.forEach((s) => addGpaRow(s));
    dom.gpaDrlInput.value = "92";
    dom.gpaSem1Check.checked = false;
    recalculateGpa();
  }

  /* ==========================================================================
     Event Binding & Boot Initialization
     ========================================================================== */

  function bindEvents() {
    dom.btnSidebarToggle.addEventListener("click", C.toggleSidebar);
    dom.btnSidebarClose.addEventListener("click", C.toggleSidebar);
    dom.sidebarBackdrop.addEventListener("click", C.closeMobileSidebar);

    dom.btnNewSession.addEventListener("click", () => C.startNewSession());

    dom.sidebarTabs.addEventListener("click", (e) => {
      const btn = e.target.closest(".sidebar-tab-btn");
      if (!btn) return;
      C.setSidebarTab(btn.dataset.status, true);
    });

    dom.btnEmptyTrash.addEventListener("click", C.handleEmptyTrash);
    dom.sessionList.addEventListener("click", C.handleSessionListClick);
    dom.sessionList.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.target.classList.contains("session-item")) {
        C.handleSessionListClick(e);
      }
    });

    dom.modeTabs.addEventListener("click", (e) => {
      const btn = e.target.closest(".mode-tab-btn");
      if (!btn) return;
      C.setSearchMode(btn.dataset.mode, true);
    });

    dom.btnExportWord.addEventListener("click", C.handleExportWord);
    dom.btnOpenMemory?.addEventListener("click", C.openMemoryModal);
    dom.btnClearMemory?.addEventListener("click", C.handleClearMemory);
    dom.btnToggleNotifications?.addEventListener("click", () => {
      state.notificationsCollapsed = !state.notificationsCollapsed;
      if (!state.notificationsCollapsed) {
        state.dismissedAlertIds.clear();
        C.loadProactiveNotifications({ silent: false });
      } else {
        C.renderProactiveAlerts();
      }
    });
    dom.proactiveAlertsInner?.addEventListener("click", C.handleProactiveAlertClick);

    document.addEventListener("visibilitychange", () => {
      if (!state.student) {
        C.stopNotificationPolling();
        return;
      }
      if (document.visibilityState === "visible") {
        C.loadProactiveNotifications({ silent: true });
        C.startNotificationPolling();
      } else {
        C.stopNotificationPolling();
      }
    });
    dom.btnOpenGpa.addEventListener("click", openGpaModal);
    dom.btnOpenMyDocs.addEventListener("click", C.openMyDocsModal);
    dom.btnExportJson.addEventListener("click", C.handleExportJson);
    dom.btnImportJson.addEventListener("click", () => dom.importJsonInput.click());
    dom.importJsonInput.addEventListener("change", C.handleImportJsonFile);

    dom.btnOpenLogin.addEventListener("click", () => C.openStudentLoginModal());
    dom.btnStudentLogout.addEventListener("click", C.handleStudentLogout);
    dom.formStudentLogin.addEventListener("submit", C.handleStudentLoginSubmit);
    dom.btnToggleStudentPin?.addEventListener("click", () => {
      if (!dom.inputStudentPin) return;
      const isPwd = dom.inputStudentPin.type === "password";
      dom.inputStudentPin.type = isPwd ? "text" : "password";
      dom.inputStudentPin.focus();
    });

    dom.suggestionGrid.addEventListener("click", (e) => {
      const card = e.target.closest(".suggestion-card");
      if (!card || !card.dataset.prompt) return;
      dom.chatInput.value = card.dataset.prompt;
      autoResizeComposer();
      handleSendOrStop();
    });

    dom.messagesList.addEventListener("click", handleMessageActionClick);
    dom.activeDocsBar.addEventListener("click", C.handleActiveDocsClick);

    dom.chatInput.addEventListener("input", autoResizeComposer);
    dom.chatInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        handleSendOrStop();
      }
    });

    dom.btnSendOrStop.addEventListener("click", handleSendOrStop);

    dom.btnAttachFile.addEventListener("click", () => {
      if (!state.student) {
        C.openStudentLoginModal(
          "Vui lòng nhập MSSV để gắn quyền sở hữu và lưu trữ tài liệu tải lên của riêng bạn.",
          "upload"
        );
        return;
      }
      dom.fileUploadInput.click();
    });

    dom.fileUploadInput.addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (file) C.handleFileUpload(file, false);
    });

    dom.btnScanOcr.addEventListener("click", () => {
      if (!state.student) {
        C.openStudentLoginModal(
          "Vui lòng nhập MSSV trước khi quét ảnh OCR vào kho tài liệu cá nhân.",
          "camera"
        );
        return;
      }
      dom.cameraOcrInput.click();
    });

    dom.cameraOcrInput.addEventListener("change", (e) => {
      const file = e.target.files?.[0];
      e.target.value = "";
      if (file) C.handleFileUpload(file, true);
    });

    dom.btnVoiceRecord.addEventListener("click", C.handleVoiceToggle);

    dom.btnGpaAddRow.addEventListener("click", () => {
      addGpaRow();
      recalculateGpa();
    });
    dom.btnGpaSample.addEventListener("click", fillSampleGpaRows);
    dom.gpaDrlInput.addEventListener("input", recalculateGpa);
    dom.gpaSem1Check.addEventListener("change", recalculateGpa);
    dom.gpaRows.addEventListener("input", recalculateGpa);
    dom.gpaRows.addEventListener("click", (e) => {
      const rmBtn = e.target.closest("[data-gpa-remove]");
      if (!rmBtn) return;
      rmBtn.closest(".gpa-row-grid")?.remove();
      reindexGpaRows();
      recalculateGpa();
    });

    dom.myDocsList.addEventListener("click", C.handleMyDocsClick);

    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => C.closeModal(btn.dataset.closeModal));
    });

    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) C.closeModal(backdrop.id);
      });
    });

    dom.btnConfirmOk.addEventListener("click", () => {
      const resolve = state.confirmResolve;
      state.confirmResolve = null;
      C.closeModal("modal-confirm");
      if (typeof resolve === "function") resolve(true);
    });

    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") C.closeAllModals();
    });

    let resizeTimer = null;
    window.addEventListener("resize", () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (!C.isMobileViewport()) {
          C.closeMobileSidebar();
        }
        C.syncNavPills(true);
      }, 100);
    });
  }

  async function init() {
    C.cacheDomElements();
    state.student = null;
    state.sessionId = C.createSessionId(false);

    bindEvents();
    C.renderStudentProfile();
    C.setSearchMode("rules", false);
    C.setSidebarTab("active", false);
    updateSendButtonUI();
    autoResizeComposer();

    requestAnimationFrame(() => C.syncNavPills(true));
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => C.syncNavPills(true)).catch(() => {});
    }

    try {
      const me = await api.studentAuthMe({ optional: true });
      if (me && me.authenticated && me.student_id) {
        const stu = me.student || { student_id: me.student_id };
        C.saveStudentLocal({
          student_id: stu.student_id || me.student_id,
          full_name: stu.full_name || `Sinh viên ${me.student_id}`,
          faculty: stu.faculty || "Công nghệ Thông tin",
        });
        state.sessionId = C.createSessionId(true);
        await Promise.all([
          C.loadSidebarSessions(),
          C.refreshStudentMemoryBadge(),
          C.loadProactiveNotifications({ silent: true }),
        ]);
        C.startNotificationPolling();
      } else {
        api.clearStudentToken();
        C.saveStudentLocal(null);
        C.updateMemoryBadgeUI(false);
        C.renderProactiveAlerts();
      }
    } catch {
      api.clearStudentToken();
      C.saveStudentLocal(null);
      C.updateMemoryBadgeUI(false);
      C.renderProactiveAlerts();
    }
  }

  Object.assign(C, {
    appendUserMessage,
    appendAssistantMessageShell,
    renderEscalationBanner,
    renderSourcesStrip,
    handleSourcePillClick,
    stopSpeechPlayback,
    handleMessageActionClick,
    updateSendButtonUI,
    autoResizeComposer,
    handleSendOrStop,
    getFallbackGpaConfig,
    mapScore10ToGrade,
    renderGpaConfigMeta,
    addGpaRow,
    recalculateGpa,
    openGpaModal,
    fillSampleGpaRows,
    bindEvents,
    init,
  });

  document.addEventListener("DOMContentLoaded", init);
})(window);
