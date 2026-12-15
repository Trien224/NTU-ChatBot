(function (global) {
  "use strict";

  const A = (global.NTUAdmin = global.NTUAdmin || {});
  const { api, state, dom, CATEGORY_LABELS, SEED_DOC_CATEGORY_FALLBACK } = A;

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
      A.showToast("Vui lòng chọn hoặc kéo thả tệp quy chế trước khi tải lên.", "warning");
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
      await Promise.all([loadOfficialDocs(), A.loadStats()]);
      A.showToast(
        `Đã nạp "${res?.extra_info?.title || res?.filename || file.name}" (${res?.total_chunks ?? 0} đoạn trích).`,
        "success",
        5000
      );
    } catch (err) {
      A.handleAdminError(err, "Tải lên văn bản quy chế thất bại.");
    } finally {
      setUploadBusy(false, "");
    }
  }

  async function handleRestoreSeed() {
    const ok = await A.askConfirm({
      title: "Khôi phục 3 quy chế gốc NTU?",
      message: "Hệ thống sẽ đọc lại 3 tệp quy chế gốc (Quy chế đào tạo, ĐATN, Thư viện số DLib) và đồng bộ lại chỉ mục vector.",
      confirmLabel: "Khôi phục ngay",
      danger: false,
    });
    if (!ok) return;

    setUploadBusy(true, "Đang khôi phục 3 văn bản quy chế gốc NTU...");
    try {
      const res = await api.restoreSeedDocuments();
      await Promise.all([loadOfficialDocs(), A.loadStats()]);
      A.showToast(res?.message || "Đã khôi phục 3 quy chế gốc NTU thành công.", "success", 5000);
    } catch (err) {
      A.handleAdminError(err, "Không thể khôi phục quy chế gốc NTU.");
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
      if (!A.handleAdminError(err, "Không tải được danh mục quy chế.")) {
        dom.adminDocsTbody.innerHTML = `<tr><td colspan="5" class="admin-table-empty">${A.escapeHtml(err?.message || "Lỗi tải danh mục.")}</td></tr>`;
      }
    }
  }

  function renderOfficialDocsTable() {
    const q = (dom.adminDocSearch.value || "").trim().toLowerCase();
    const catFilter = dom.adminDocFilterCategory.value || "all";

    const filtered = state.docs.filter((doc) => {
      const cat = A.resolveDocCategory(doc);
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
      const catKey = A.resolveDocCategory(doc);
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
          <span class="admin-doc-title-main">${A.escapeHtml(displayTitle)}</span>
          <span class="admin-doc-filename mono-num">${A.escapeHtml(doc.filename || doc.doc_id)}</span>
        </div>
      `;

      const tdCat = document.createElement("td");
      tdCat.innerHTML = `<span class="badge ${catMeta.badge}">${A.escapeHtml(catMeta.text)}</span>`;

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
            title="${A.escapeHtml(deleteTitleAttr)}"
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
      A.openModal("modal-admin-doc-detail");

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
        A.closeModal("modal-admin-doc-detail");
        A.handleAdminError(err, "Không đọc được nội dung văn bản.");
      }
    } else if (action === "rename") {
      state.renameTargetDocId = docId;
      dom.adminRenameInput.value = docTitle;
      A.openModal("modal-admin-rename");
    } else if (action === "delete") {
      if (isProtected) {
        A.showToast("Văn bản hạt giống hệ thống được bảo vệ và không thể xóa.", "warning");
        return;
      }
      const ok = await A.askConfirm({
        title: "Xóa văn bản quy chế?",
        message: `Xóa vĩnh viễn "${docTitle}" và toàn bộ vector chunks liên quan khỏi hệ thống?`,
        confirmLabel: "Xóa văn bản",
        danger: true,
      });
      if (!ok) return;

      try {
        const res = await api.deleteDocument(docId, null, { admin: true });
        await Promise.all([loadOfficialDocs(), A.loadStats()]);
        A.showToast(res?.message || "Đã xóa văn bản quy chế.", "success");
      } catch (err) {
        A.handleAdminError(err, "Không thể xóa văn bản quy chế.");
      }
    }
  }

  async function handleRenameSubmit(event) {
    event.preventDefault();
    const docId = state.renameTargetDocId;
    const newTitle = dom.adminRenameInput.value.trim();
    if (!docId || !newTitle) {
      A.showToast("Tiêu đề mới không được để trống.", "warning");
      return;
    }

    dom.btnAdminRenameSubmit.disabled = true;
    dom.btnAdminRenameSubmit.textContent = "Đang lưu...";
    try {
      await api.updateDocumentTitle(docId, newTitle, null, { admin: true });
      A.closeModal("modal-admin-rename");
      state.renameTargetDocId = null;
      await loadOfficialDocs();
      A.showToast("Đã cập nhật tiêu đề văn bản.", "success");
    } catch (err) {
      A.handleAdminError(err, "Không thể đổi tên văn bản.");
    } finally {
      dom.btnAdminRenameSubmit.disabled = false;
      dom.btnAdminRenameSubmit.textContent = "Lưu tiêu đề";
    }
  }

  function bindDocsEvents() {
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
  }

  Object.assign(A, {
    setSelectedFile,
    setUploadBusy,
    handleOfficialUpload,
    handleRestoreSeed,
    loadOfficialDocs,
    renderOfficialDocsTable,
    handleDocsTableClick,
    handleRenameSubmit,
    bindDocsEvents,
  });
})(window);
