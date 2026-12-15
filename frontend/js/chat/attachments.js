(function (global) {
  "use strict";

  const C = (global.NTUChat = global.NTUChat || {});
  const { api, state, dom } = C;

  /* ==========================================================================
     Active Attached Docs, File Upload, Camera OCR & My Docs Modal
     ========================================================================== */

  function addActiveDoc(doc) {
    if (!doc || !doc.doc_id) return;
    if (!state.activeDocs.some((d) => d.doc_id === doc.doc_id)) {
      state.activeDocs.push({
        doc_id: doc.doc_id,
        title: doc.title || doc.filename || doc.doc_id,
        filename: doc.filename || "",
      });
      renderActiveDocsBar();
    }
  }

  function removeActiveDocContext(docId) {
    state.activeDocs = state.activeDocs.filter((d) => d.doc_id !== docId);
    renderActiveDocsBar();
  }

  function renderActiveDocsBar() {
    dom.activeDocsBar.innerHTML = "";
    if (state.activeDocs.length === 0) {
      dom.activeDocsBar.hidden = true;
      return;
    }

    dom.activeDocsBar.hidden = false;
    for (const doc of state.activeDocs) {
      const chip = document.createElement("div");
      chip.className = "doc-chip";
      chip.dataset.docId = doc.doc_id;

      const openBtn = document.createElement("button");
      openBtn.type = "button";
      openBtn.className = "doc-chip-open";
      openBtn.dataset.docAction = "view";
      openBtn.title = `Xem nội dung: ${doc.title}`;
      openBtn.innerHTML = `
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>
          <polyline points="14 2 14 8 20 8"/>
        </svg>
        <span class="doc-chip-title">${C.escapeHtml(doc.title)}</span>
      `;

      const detachBtn = document.createElement("button");
      detachBtn.type = "button";
      detachBtn.className = "doc-chip-btn";
      detachBtn.dataset.docAction = "detach";
      detachBtn.title = "Gỡ khỏi ngữ cảnh chat";
      detachBtn.setAttribute("aria-label", `Gỡ ${doc.title} khỏi ngữ cảnh`);
      detachBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>`;

      const deleteBtn = document.createElement("button");
      deleteBtn.type = "button";
      deleteBtn.className = "doc-chip-btn is-delete";
      deleteBtn.dataset.docAction = "delete";
      deleteBtn.title = "Xóa vĩnh viễn tài liệu khỏi kho";
      deleteBtn.setAttribute("aria-label", `Xóa tài liệu ${doc.title}`);
      deleteBtn.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/></svg>`;

      chip.append(openBtn, detachBtn, deleteBtn);
      dom.activeDocsBar.appendChild(chip);
    }
  }

  async function openDocReaderModal(docId) {
    dom.docDetailTitle.textContent = "Chi tiết tài liệu";
    dom.docDetailScopeBadge.textContent = "Đang tải...";
    dom.docDetailScopeBadge.className = "badge badge-neutral";
    dom.docDetailFilename.textContent = docId;
    dom.docDetailChunks.textContent = "";
    dom.docDetailExcerptBox.hidden = true;
    dom.docDetailFileLink.hidden = true;
    dom.docDetailContent.textContent = "Đang tải nội dung tài liệu...";
    C.openModal("modal-doc-detail");

    try {
      const detail = await api.getDocumentDetail(docId, state.student?.student_id || null);
      const isStu = detail.scope === "student";
      dom.docDetailTitle.textContent = detail.title || detail.filename || docId;
      dom.docDetailScopeBadge.textContent = isStu ? "Tài liệu cá nhân" : "Quy chế chính thức NTU";
      dom.docDetailScopeBadge.className = isStu ? "badge badge-amber" : "badge badge-blue";
      dom.docDetailFilename.textContent = detail.filename || docId;
      dom.docDetailChunks.textContent = `${detail.total_chunks || 0} đoạn trích`;
      dom.docDetailContent.textContent = detail.content || "(Chưa có văn bản trích xuất)";
      if (detail.has_file) {
        dom.docDetailFileLink.href = api.getDocumentFileUrl(docId, state.student?.student_id || null);
        dom.docDetailFileLink.hidden = false;
      }
    } catch (err) {
      dom.docDetailContent.textContent = `Không thể đọc tài liệu: ${err.message}`;
    }
  }

  async function handleActiveDocsClick(event) {
    const actionEl = event.target.closest("[data-doc-action]");
    const chipEl = event.target.closest(".doc-chip");
    if (!actionEl || !chipEl) return;

    const docId = chipEl.dataset.docId;
    const action = actionEl.dataset.docAction;
    const docObj = state.activeDocs.find((d) => d.doc_id === docId);

    if (action === "view") {
      await openDocReaderModal(docId);
    } else if (action === "detach") {
      removeActiveDocContext(docId);
      C.showToast("Đã gỡ tài liệu khỏi ngữ cảnh câu hỏi.", "info");
    } else if (action === "delete") {
      if (!state.student) {
        C.openStudentLoginModal("Vui lòng đăng nhập MSSV để xóa tài liệu cá nhân.");
        return;
      }
      const ok = await C.askConfirm({
        title: "Xóa tài liệu cá nhân?",
        message: `Xóa vĩnh viễn "${docObj?.title || docId}" khỏi kho dữ liệu của bạn?`,
        confirmLabel: "Xóa tài liệu",
        danger: true,
      });
      if (!ok) return;

      try {
        await api.deleteDocument(docId, state.student.student_id);
        removeActiveDocContext(docId);
        C.showToast("Đã xóa tài liệu cá nhân.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể xóa tài liệu.", "error");
      }
    }
  }

  function setUploadingStatus(busy, text = "") {
    state.isUploading = busy;
    dom.btnAttachFile.disabled = busy;
    dom.btnScanOcr.disabled = busy;
    dom.composerStatus.textContent = text;
    dom.composerStatus.hidden = !text;
  }

  async function handleFileUpload(file, isCameraOcr = false) {
    if (!file) return;
    if (!state.student) {
      C.openStudentLoginModal(
        "Vui lòng đăng nhập MSSV trước khi tải tài liệu hoặc ảnh OCR vào kho cá nhân.",
        isCameraOcr ? "camera" : "upload"
      );
      return;
    }

    setUploadingStatus(true, isCameraOcr ? "Đang nhận diện OCR..." : "Đang xử lý tệp...");
    try {
      const fn = isCameraOcr ? api.scanCameraDocument : api.uploadDocument;
      const res = await fn({
        file,
        student_id: state.student.student_id,
        scope: "student",
      });

      addActiveDoc({
        doc_id: res.doc_id,
        title: res.extra_info?.title || res.filename || file.name,
        filename: res.filename || file.name,
      });
      C.showToast(
        `Đã nạp "${res.extra_info?.title || res.filename}" (${res.total_chunks} đoạn trích). Bạn có thể hỏi hoặc đối chiếu ngay.`,
        "success",
        5000
      );
    } catch (err) {
      C.showToast(err.message || "Tải lên và xử lý tài liệu thất bại.", "error");
    } finally {
      setUploadingStatus(false, "");
    }
  }

  async function openMyDocsModal() {
    if (!state.student) {
      C.openStudentLoginModal("Vui lòng đăng nhập MSSV để xem danh sách tài liệu cá nhân đã tải lên.");
      return;
    }
    dom.myDocsList.innerHTML = `<div class="skeleton-line" style="width:100%; height:44px;"></div>`;
    C.openModal("modal-my-docs");

    try {
      const docs = await api.listStudentDocuments(state.student.student_id);
      renderMyDocsList(Array.isArray(docs) ? docs : []);
    } catch (err) {
      if (err?.status === 401) {
        C.closeModal("modal-my-docs");
        C.handleStudentAuthExpired(err);
        return;
      }
      dom.myDocsList.innerHTML = `<div class="inline-notice is-error">${C.escapeHtml(err.message)}</div>`;
    }
  }

  function renderMyDocsList(docs) {
    dom.myDocsList.innerHTML = "";
    if (!docs.length) {
      dom.myDocsList.innerHTML = `<p style="margin:8px 0; color:var(--text-muted); text-align:center;">Bạn chưa tải lên tài liệu cá nhân nào.</p>`;
      return;
    }

    for (const doc of docs) {
      const isAttached = state.activeDocs.some((d) => d.doc_id === doc.doc_id);
      const row = document.createElement("div");
      row.className = "my-doc-row";
      row.dataset.docId = doc.doc_id;
      row.dataset.title = doc.title || doc.filename || doc.doc_id;
      row.dataset.filename = doc.filename || "";

      const info = document.createElement("div");
      info.className = "my-doc-info";
      info.innerHTML = `
        <div class="my-doc-title" title="${C.escapeHtml(doc.title || doc.filename)}">${C.escapeHtml(doc.title || doc.filename)}</div>
        <div class="my-doc-sub">${C.escapeHtml(doc.filename || "")} · <span class="mono-num">${doc.total_chunks || 0}</span> đoạn</div>
      `;

      const actions = document.createElement("div");
      actions.className = "my-doc-actions";
      actions.innerHTML = `
        <button type="button" class="btn btn-sm ${isAttached ? "btn-primary" : "btn-secondary"}" data-mydoc-action="toggle">
          ${isAttached ? "Đang gắn" : "Gắn vào chat"}
        </button>
        <button type="button" class="btn btn-sm btn-ghost" data-mydoc-action="view">Xem</button>
        <button type="button" class="btn btn-sm btn-danger-ghost" data-mydoc-action="delete">Xóa</button>
      `;

      row.append(info, actions);
      dom.myDocsList.appendChild(row);
    }
  }

  async function handleMyDocsClick(event) {
    const btn = event.target.closest("[data-mydoc-action]");
    const row = event.target.closest(".my-doc-row");
    if (!btn || !row) return;

    const docId = row.dataset.docId;
    const title = row.dataset.title;
    const filename = row.dataset.filename;
    const action = btn.dataset.mydocAction;

    if (action === "toggle") {
      const exists = state.activeDocs.some((d) => d.doc_id === docId);
      if (exists) {
        removeActiveDocContext(docId);
        btn.className = "btn btn-sm btn-secondary";
        btn.textContent = "Gắn vào chat";
      } else {
        addActiveDoc({ doc_id: docId, title, filename });
        btn.className = "btn btn-sm btn-primary";
        btn.textContent = "Đang gắn";
      }
    } else if (action === "view") {
      await openDocReaderModal(docId);
    } else if (action === "delete") {
      const ok = await C.askConfirm({
        title: "Xóa tài liệu cá nhân?",
        message: `Xóa vĩnh viễn "${title}"?`,
        confirmLabel: "Xóa tài liệu",
        danger: true,
      });
      if (!ok) return;
      try {
        await api.deleteDocument(docId, state.student.student_id);
        removeActiveDocContext(docId);
        row.remove();
        if (!dom.myDocsList.children.length) {
          renderMyDocsList([]);
        }
        C.showToast("Đã xóa tài liệu cá nhân.", "success");
      } catch (err) {
        C.showToast(err.message || "Không thể xóa tài liệu.", "error");
      }
    }
  }

  /* ==========================================================================
     Voice STT Recording (MediaRecorder -> /api/v1/voice/transcribe)
     ========================================================================== */

  function stopRecordingStreams() {
    if (state.recordingTimerId) {
      clearInterval(state.recordingTimerId);
      state.recordingTimerId = null;
    }
    if (state.mediaStream) {
      state.mediaStream.getTracks().forEach((track) => track.stop());
      state.mediaStream = null;
    }
    state.isRecording = false;
    dom.btnVoiceRecord.classList.remove("is-recording");
    dom.voiceBtnLabel.textContent = "Ghi âm";
    dom.voiceTimer.hidden = true;
    dom.voiceTimer.textContent = "00:00";
  }

  async function handleVoiceToggle() {
    if (state.isRecording && state.mediaRecorder) {
      try {
        state.mediaRecorder.stop();
      } catch {
        stopRecordingStreams();
      }
      return;
    }

    if (!state.student) {
      C.openStudentLoginModal(
        "Vui lòng đăng nhập MSSV để sử dụng tính năng chuyển giọng nói thành văn bản."
      );
      return;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
      C.showToast("Trình duyệt không hỗ trợ ghi âm microphone.", "warning");
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      state.mediaStream = stream;
      state.audioChunks = [];

      const candidates = ["audio/webm;codecs=opus", "audio/webm", "audio/mp4"];
      const chosenMime = candidates.find((m) => MediaRecorder.isTypeSupported(m)) || "";
      const recorder = chosenMime ? new MediaRecorder(stream, { mimeType: chosenMime }) : new MediaRecorder(stream);
      state.mediaRecorder = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) {
          state.audioChunks.push(ev.data);
        }
      };

      recorder.onstop = async () => {
        const mimeType = recorder.mimeType || chosenMime || "audio/webm";
        const chunks = state.audioChunks.slice();
        stopRecordingStreams();

        if (!chunks.length) {
          C.showToast("Không thu được dữ liệu âm thanh.", "warning");
          return;
        }

        const blob = new Blob(chunks, { type: mimeType });
        const ext = mimeType.includes("mp4") ? "mp4" : "webm";

        setUploadingStatus(true, "Đang chuyển giọng nói...");
        try {
          const res = await api.transcribeAudio(blob, `voice_query.${ext}`);
          const text = (res?.text || "").trim();
          if (text) {
            const cur = dom.chatInput.value.trim();
            dom.chatInput.value = cur ? `${cur} ${text}` : text;
            C.autoResizeComposer();
            dom.chatInput.focus();
            C.showToast("Đã nhận diện giọng nói.", "success");
          } else {
            C.showToast("Không nhận diện được lời nói trong đoạn ghi âm.", "warning");
          }
        } catch (err) {
          if (!C.handleStudentAuthExpired(err)) {
            C.showToast(err.message || "Lỗi chuyển giọng nói thành văn bản.", "error");
          }
        } finally {
          setUploadingStatus(false, "");
        }
      };

      recorder.start();
      state.isRecording = true;
      state.recordingSeconds = 0;
      dom.btnVoiceRecord.classList.add("is-recording");
      dom.voiceBtnLabel.textContent = "Dừng";
      dom.voiceTimer.textContent = "00:00";
      dom.voiceTimer.hidden = false;

      state.recordingTimerId = setInterval(() => {
        state.recordingSeconds += 1;
        dom.voiceTimer.textContent = C.formatTimer(state.recordingSeconds);
        if (state.recordingSeconds >= 90 && state.mediaRecorder && state.isRecording) {
          state.mediaRecorder.stop();
        }
      }, 1000);
    } catch {
      stopRecordingStreams();
      C.showToast("Không thể truy cập microphone. Hãy kiểm tra quyền trình duyệt.", "error");
    }
  }

  Object.assign(C, {
    addActiveDoc,
    removeActiveDocContext,
    renderActiveDocsBar,
    openDocReaderModal,
    handleActiveDocsClick,
    setUploadingStatus,
    handleFileUpload,
    openMyDocsModal,
    renderMyDocsList,
    handleMyDocsClick,
    stopRecordingStreams,
    handleVoiceToggle,
  });
})(window);
