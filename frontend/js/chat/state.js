(function (global) {
  "use strict";

  const C = (global.NTUChat = global.NTUChat || {});
  const api = global.NTUApi;
  const motion = global.NTUMotion;
  const { slidePill, staggerReveal, swapTitle } = motion;

  const STORAGE_STUDENT_KEY = "ntu_student_profile";
  const NOTIFICATION_POLL_INTERVAL_MS = 45000;

  const SEED_FILENAME_TO_DOC_ID = {
    "quy_che_dao_tao_ntu.txt": "ntu_quy_che_2026",
    "quy_dinh_datn_hoc_thuat_ntu.txt": "ntu_datn_2026",
    "quy_dinh_dlib_ntu.txt": "ntu_dlib_guide_2026",
  };

  const MODE_CONFIG = {
    rules: {
      label: "Quy chế",
      greeting: "Tra cứu quy chế học vụ NTU",
      desc: "Hỏi đáp quy chế đào tạo tín chỉ, điều kiện học bổng, cảnh báo học vụ hoặc đối chiếu trực tiếp tài liệu bạn tải lên.",
      placeholder: "Nhập câu hỏi về quy chế đào tạo, tín chỉ, học bổng NTU...",
      suggestions: [
        {
          icon: "award",
          title: "Điều kiện xét học bổng KKHT",
          hint: "Mức GPA, điểm rèn luyện và số tín chỉ tối thiểu",
          prompt: "Điều kiện để được xét học bổng khuyến khích học tập tại NTU là gì?",
        },
        {
          icon: "scale",
          title: "Ngưỡng cảnh báo học vụ",
          hint: "Quy định học kỳ 1, các kỳ tiếp theo và tín chỉ F",
          prompt: "Sinh viên bị cảnh báo học vụ khi GPA hoặc số tín chỉ nợ như thế nào?",
        },
        {
          icon: "book",
          title: "Đăng ký học lại và cải thiện điểm",
          hint: "Quy định điểm F, điểm D và cách tính điểm lần cao nhất",
          prompt: "Quy định đăng ký học lại khi bị điểm F và học cải thiện điểm tại NTU?",
        },
        {
          icon: "folder",
          title: "Điều kiện xét tốt nghiệp đại học",
          hint: "Chuẩn đầu ra Ngoại ngữ, Tin học và ĐTB tích lũy",
          prompt: "Điều kiện công nhận tốt nghiệp trình độ đại học tại Đại học Nguyễn Trãi là gì?",
        },
      ],
    },
    datn: {
      label: "ĐATN",
      greeting: "Quy định Đồ án Tốt nghiệp & Liêm chính",
      desc: "Tra cứu điều kiện nhận ĐATN, quy cách trình bày báo cáo, tỷ lệ trùng lặp và quy trình bảo vệ.",
      placeholder: "Hỏi về điều kiện nhận ĐATN, quy chuẩn trình bày, chống đạo văn...",
      suggestions: [
        {
          icon: "book",
          title: "Điều kiện nhận Đồ án Tốt nghiệp",
          hint: "Tỷ lệ tín chỉ tích lũy và GPA tối thiểu",
          prompt: "Sinh viên cần đáp ứng điều kiện gì để được giao đề tài Đồ án Tốt nghiệp?",
        },
        {
          icon: "scale",
          title: "Tỷ lệ trùng lặp & liêm chính học thuật",
          hint: "Giới hạn kiểm tra đạo văn và quy định trích dẫn",
          prompt: "Tỷ lệ trùng lặp tối đa cho phép đối với Đồ án Tốt nghiệp tại NTU là bao nhiêu?",
        },
        {
          icon: "folder",
          title: "Quy chuẩn trình bày báo cáo ĐATN",
          hint: "Font chữ, khổ giấy, căn lề và giãn dòng chuẩn",
          prompt: "Quy chuẩn trình bày báo cáo Đồ án Tốt nghiệp (font chữ, lề, giãn dòng) là gì?",
        },
        {
          icon: "award",
          title: "Chấm điểm và bảo vệ trước hội đồng",
          hint: "Cơ cấu điểm hướng dẫn, phản biện và hội đồng",
          prompt: "Quy trình bảo vệ và cách tính điểm Đồ án Tốt nghiệp được quy định thế nào?",
        },
      ],
    },
    dlib: {
      label: "Thư viện số",
      greeting: "Khai thác Thư viện số DLib NTU",
      desc: "Hướng dẫn đăng nhập DLib, tìm kiếm giáo trình điện tử, khóa luận số và quy định bản quyền học liệu.",
      placeholder: "Hỏi cách đăng nhập, tìm giáo trình, mượn tài liệu trên DLib NTU...",
      suggestions: [
        {
          icon: "book",
          title: "Đăng nhập Thư viện số DLib",
          hint: "Tài khoản sinh viên và cổng truy cập trực tuyến",
          prompt: "Cách đăng nhập và sử dụng tài khoản trên hệ thống Thư viện số DLib NTU?",
        },
        {
          icon: "folder",
          title: "Tìm kiếm giáo trình & tài liệu số",
          hint: "Lọc theo khoa, từ khóa và tải tài liệu học tập",
          prompt: "Làm sao để tìm kiếm và đọc giáo trình điện tử theo môn học trên DLib?",
        },
        {
          icon: "scale",
          title: "Quy định bản quyền học liệu điện tử",
          hint: "Phạm vi sử dụng nội bộ và chia sẻ tài liệu",
          prompt: "Quy định về bản quyền và khai thác học liệu điện tử trên thư viện số NTU?",
        },
        {
          icon: "award",
          title: "Tra cứu khóa luận & đề tài tham khảo",
          hint: "Xem mẫu báo cáo và tài liệu lưu chiểu",
          prompt: "Sinh viên có thể tra cứu khóa luận, đồ án các khóa trước trên DLib như thế nào?",
        },
      ],
    },
    docs: {
      label: "Tài liệu",
      greeting: "Đối chiếu Tài liệu cá nhân (3 Trụ cột)",
      desc: "Tải lên bảng điểm, đề cương hoặc ảnh chụp tài liệu để EduBot đối chiếu trực tiếp với Quy chế & Công thức GPA NTU.",
      placeholder: "Đặt câu hỏi hoặc yêu cầu tóm tắt, đối chiếu tài liệu bạn đã tải lên...",
      suggestions: [
        {
          icon: "folder",
          title: "Tóm tắt nội dung tài liệu vừa nạp",
          hint: "Rút trích các mốc điểm, tín chỉ và nội dung chính",
          prompt: "Hãy tóm tắt những nội dung chính trong tài liệu tôi vừa tải lên.",
        },
        {
          icon: "scale",
          title: "Đối chiếu bảng điểm với Quy chế NTU",
          hint: "Lập bảng so sánh 3 trụ cột và đánh giá điều kiện",
          prompt: "Đối chiếu tài liệu tôi vừa tải lên với Quy chế NTU và bảng chuẩn GPA hiện hành.",
        },
        {
          icon: "award",
          title: "Kiểm tra điều kiện học bổng từ tài liệu",
          hint: "Xem có đạt mức Khá, Giỏi hay Xuất sắc không",
          prompt: "Dựa vào tài liệu của tôi, tôi có đủ điều kiện xét học bổng khuyến khích học tập không?",
        },
        {
          icon: "book",
          title: "Rà soát lỗi thể thức / quy định",
          hint: "Phát hiện điểm chưa khớp quy chuẩn đào tạo",
          prompt: "Kiểm tra giúp tôi xem tài liệu này có điểm nào chưa phù hợp với quy định của trường không?",
        },
      ],
    },
  };

  const SUGGESTION_ICONS = {
    award: `<svg class="suggestion-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="8" r="6"/><path d="M15.477 12.89L17 22l-5-3-5 3 1.523-9.11"/></svg>`,
    scale: `<svg class="suggestion-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3v18"/><path d="M5 7h14"/><path d="M3 14l3-7 3 7a3 3 0 0 1-6 0z"/><path d="M15 14l3-7 3 7a3 3 0 0 1-6 0z"/></svg>`,
    book: `<svg class="suggestion-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20"/><path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z"/></svg>`,
    folder: `<svg class="suggestion-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>`,
  };

  const state = {
    student: null,
    sessionId: "",
    sessionTitle: "Cuộc trò chuyện mới",
    sessionPersisted: false,
    searchMode: "rules",
    sidebarStatus: "active",
    sessions: [],
    activeDocs: [],
    isStreaming: false,
    streamAbortController: null,
    isUploading: false,
    gpaConfig: null,
    gpaRows: [],
    voiceConfig: null,
    isRecording: false,
    mediaRecorder: null,
    mediaStream: null,
    audioChunks: [],
    recordingSeconds: 0,
    recordingTimerId: null,
    speakingButtonEl: null,
    pendingPostLoginAction: null,
    confirmResolve: null,
    sourceDataMap: new WeakMap(),
    studentMemory: null,
    notifications: [],
    dismissedAlertIds: new Set(),
    notificationsCollapsed: false,
    notifPollTimerId: null,
  };

  const dom = {};

  C.api = api;
  C.motion = motion;
  C.STORAGE_STUDENT_KEY = STORAGE_STUDENT_KEY;
  C.NOTIFICATION_POLL_INTERVAL_MS = NOTIFICATION_POLL_INTERVAL_MS;
  C.SEED_FILENAME_TO_DOC_ID = SEED_FILENAME_TO_DOC_ID;
  C.MODE_CONFIG = MODE_CONFIG;
  C.SUGGESTION_ICONS = SUGGESTION_ICONS;
  C.state = state;
  C.dom = dom;

  /* ==========================================================================
     Utilities & Safe Rendering
     ========================================================================== */

  function createSessionId(isAuthenticated) {
    const prefix = isAuthenticated ? "sess" : "temp";
    if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
      return `${prefix}_${crypto.randomUUID().replace(/-/g, "").slice(0, 14)}`;
    }
    return `${prefix}_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 8)}`;
  }

  function escapeHtml(text) {
    return String(text ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatTimer(totalSeconds) {
    const mins = String(Math.floor(totalSeconds / 60)).padStart(2, "0");
    const secs = String(totalSeconds % 60).padStart(2, "0");
    return `${mins}:${secs}`;
  }

  function getInitials(name, fallback = "SV") {
    const clean = (name || "").trim();
    if (!clean) return fallback;
    const parts = clean.split(/\s+/);
    if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
    return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
  }

  function isNearBottom(el, threshold = 90) {
    if (!el) return true;
    return el.scrollHeight - el.scrollTop - el.clientHeight <= threshold;
  }

  function scrollToBottom(smooth = false) {
    if (!dom.chatViewport) return;
    dom.chatViewport.scrollTo({
      top: dom.chatViewport.scrollHeight,
      behavior: smooth ? "smooth" : "auto",
    });
  }

  function renderMarkdownSafe(markdownText) {
    const raw = String(markdownText ?? "");
    if (!raw.trim()) return "";

    let sanitizedHtml = "";
    if (typeof window.marked !== "undefined" && typeof window.DOMPurify !== "undefined") {
      if (!renderMarkdownSafe._configured && typeof window.marked.setOptions === "function") {
        window.marked.setOptions({ gfm: true, breaks: true });
        renderMarkdownSafe._configured = true;
      }
      const parsed = window.marked.parse(raw);
      sanitizedHtml = window.DOMPurify.sanitize(parsed, {
        USE_PROFILES: { html: true },
      });
    } else {
      sanitizedHtml = `<p>${escapeHtml(raw).replace(/\n/g, "<br />")}</p>`;
    }

    const container = document.createElement("div");
    container.innerHTML = sanitizedHtml;

    container.querySelectorAll("a").forEach((anchor) => {
      anchor.setAttribute("target", "_blank");
      anchor.setAttribute("rel", "noopener noreferrer");
    });

    container.querySelectorAll("table").forEach((table) => {
      if (table.parentElement && table.parentElement.classList.contains("table-scroll-wrap")) return;
      const wrapper = document.createElement("div");
      wrapper.className = "table-scroll-wrap";
      table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
    });

    return container.innerHTML;
  }

  function normalizeTextForSpeech(markdownText) {
    return String(markdownText ?? "")
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/`([^`]+)`/g, "$1")
      .replace(/!\[[^\]]*\]\([^\)]+\)/g, " ")
      .replace(/\[([^\]]+)\]\([^\)]+\)/g, "$1")
      .replace(/\|(?:\s*[-:]+\s*\|)+/g, "\n")
      .replace(/\|/g, ", ")
      .replace(/^#{1,6}\s*/gm, "")
      .replace(/^>\s*/gm, "")
      .replace(/\*\*([^*]+)\*\*/g, "$1")
      .replace(/\*([^*]+)\*/g, "$1")
      .replace(/_{1,2}([^_]+)_{1,2}/g, "$1")
      .replace(/≥/g, " lớn hơn hoặc bằng ")
      .replace(/≤/g, " nhỏ hơn hoặc bằng ")
      .replace(/%/g, " phần trăm ")
      .replace(/\bGPA\b/g, "điểm trung bình G P A")
      .replace(/\bĐRL\b/g, "điểm rèn luyện")
      .replace(/\bĐATN\b/g, "đồ án tốt nghiệp")
      .replace(/\bNTU\b/g, "Đại học Nguyễn Trãi")
      .replace(/\s*\n+\s*/g, ". ")
      .replace(/\s{2,}/g, " ")
      .trim();
  }

  function extractDocIdFromSource(source) {
    if (!source || typeof source !== "object") return null;
    if (source.doc_id && String(source.doc_id).trim()) {
      return String(source.doc_id).trim();
    }
    const chunkId = String(source.chunk_id || "").trim();
    if (chunkId) {
      const match = chunkId.match(/^(.+)_chunk_\d+$/);
      if (match && match[1]) return match[1];
    }
    const filename = String(source.filename || "").trim().toLowerCase();
    if (filename && SEED_FILENAME_TO_DOC_ID[filename]) {
      return SEED_FILENAME_TO_DOC_ID[filename];
    }
    return null;
  }

  /* ==========================================================================
     Toast & Modal Managers
     ========================================================================== */

  function showToast(message, type = "info", durationMs = 4000) {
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
    const focusTarget = modal.querySelector("input:not([hidden]):not([disabled]), select, textarea, button.btn-primary");
    if (focusTarget) {
      requestAnimationFrame(() => focusTarget.focus());
    }
  }

  function closeModal(modalId) {
    const modal = document.getElementById(modalId);
    if (!modal) return;
    modal.hidden = true;
    if (modalId === "modal-confirm" && typeof state.confirmResolve === "function") {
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
      openModal("modal-confirm");
    });
  }

  /* ==========================================================================
     Sidebar & Responsive Navigation
     ========================================================================== */

  function isMobileViewport() {
    return window.innerWidth <= 960;
  }

  function syncNavPills(immediate = true) {
    const activeModeBtn = dom.modeTabs?.querySelector(".mode-tab-btn.is-active");
    if (activeModeBtn) {
      slidePill(dom.modeTabPill, activeModeBtn, immediate);
    }
    const activeSidebarBtn = dom.sidebarTabs?.querySelector(".sidebar-tab-btn.is-active");
    if (activeSidebarBtn) {
      slidePill(dom.sidebarTabPill, activeSidebarBtn, immediate);
    }
  }

  function openMobileSidebar() {
    dom.appShell.classList.add("sidebar-open");
    requestAnimationFrame(() => syncNavPills(true));
  }

  function closeMobileSidebar() {
    dom.appShell.classList.remove("sidebar-open");
  }

  function toggleSidebar() {
    if (isMobileViewport()) {
      if (dom.appShell.classList.contains("sidebar-open")) {
        closeMobileSidebar();
      } else {
        openMobileSidebar();
      }
      return;
    }
    dom.appShell.classList.toggle("sidebar-collapsed");
    setTimeout(() => syncNavPills(true), 260);
  }

  /* ==========================================================================
     Student Identity & Profile UI
     ========================================================================== */

  function loadSavedStudent() {
    try {
      const raw = localStorage.getItem(STORAGE_STUDENT_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed.student_id === "string" && parsed.student_id.trim()) {
        return {
          student_id: parsed.student_id.trim(),
          full_name: (parsed.full_name || "").trim(),
          faculty: (parsed.faculty || "Công nghệ Thông tin").trim(),
        };
      }
    } catch {
      // Ignore malformed local storage
    }
    return null;
  }

  function saveStudentLocal(profile) {
    state.student = profile;
    try {
      if (profile) {
        localStorage.setItem(STORAGE_STUDENT_KEY, JSON.stringify(profile));
      } else {
        localStorage.removeItem(STORAGE_STUDENT_KEY);
      }
    } catch {
      // Ignore storage quota errors
    }
    renderStudentProfile();
  }

  function renderStudentProfile() {
    const s = state.student;
    if (s && s.student_id) {
      const displayName = s.full_name || `Sinh viên ${s.student_id}`;
      dom.profileAvatar.textContent = getInitials(displayName, "SV");
      dom.profileAvatar.classList.remove("is-guest");
      dom.profileName.textContent = displayName;
      dom.profileSub.textContent = `${s.student_id} · ${s.faculty || "NTU"}`;
      dom.profileSub.classList.add("mono-num");
      dom.btnStudentLogout.hidden = false;
    } else {
      dom.profileAvatar.textContent = "KV";
      dom.profileAvatar.classList.add("is-guest");
      dom.profileName.textContent = "Khách vãng lai";
      dom.profileSub.textContent = "Chế độ khách · không lưu lịch sử";
      dom.profileSub.classList.remove("mono-num");
      dom.btnStudentLogout.hidden = true;
    }
  }

  function openStudentLoginModal(noticeText = "", pendingAction = null) {
    state.pendingPostLoginAction = pendingAction;
    if (noticeText) {
      dom.loginContextText.textContent = noticeText;
      dom.loginContextNotice.hidden = false;
    } else {
      dom.loginContextNotice.hidden = true;
      dom.loginContextText.textContent = "";
    }

    if (dom.studentLoginError) {
      dom.studentLoginError.hidden = true;
    }
    if (dom.studentLoginErrorText) {
      dom.studentLoginErrorText.textContent = "";
    }

    if (state.student) {
      dom.inputStudentId.value = state.student.student_id || "";
      dom.inputStudentName.value = state.student.full_name || "";
      dom.inputStudentFaculty.value = state.student.faculty || "Công nghệ Thông tin";
    } else {
      dom.inputStudentId.value = "";
      dom.inputStudentName.value = "";
      dom.inputStudentFaculty.value = "Công nghệ Thông tin";
    }

    if (dom.inputStudentPin) {
      dom.inputStudentPin.value = "";
      dom.inputStudentPin.type = "password";
    }

    openModal("modal-login");
    if (!state.student) {
      requestAnimationFrame(() => dom.inputStudentId?.focus());
    } else {
      requestAnimationFrame(() => dom.inputStudentPin?.focus());
    }
  }

  async function handleStudentLoginSubmit(event) {
    event.preventDefault();
    const studentId = dom.inputStudentId.value.trim();
    const pin = (dom.inputStudentPin?.value || "").trim();
    const fullName = dom.inputStudentName.value.trim();
    const faculty = dom.inputStudentFaculty.value;

    if (dom.studentLoginError) {
      dom.studentLoginError.hidden = true;
    }

    if (!studentId) {
      const msg = "Vui lòng nhập Mã số sinh viên (MSSV).";
      if (dom.studentLoginError && dom.studentLoginErrorText) {
        dom.studentLoginErrorText.textContent = msg;
        dom.studentLoginError.hidden = false;
      } else {
        showToast(msg, "warning");
      }
      dom.inputStudentId.focus();
      return;
    }

    if (!pin) {
      const msg = "Vui lòng nhập Mã PIN sinh viên (mặc định demo: 123456).";
      if (dom.studentLoginError && dom.studentLoginErrorText) {
        dom.studentLoginErrorText.textContent = msg;
        dom.studentLoginError.hidden = false;
      } else {
        showToast(msg, "warning");
      }
      dom.inputStudentPin?.focus();
      return;
    }

    dom.btnSubmitLogin.disabled = true;
    dom.btnSubmitLogin.textContent = "Đang xác thực...";
    try {
      const res = await api.studentAuthLogin({
        student_id: studentId,
        pin,
        full_name: fullName || null,
        faculty: faculty || null,
      });
      const stu = res?.student || {
        student_id: studentId,
        full_name: fullName || `Sinh viên ${studentId}`,
        faculty: faculty || "Công nghệ Thông tin",
      };
      saveStudentLocal({
        student_id: stu.student_id,
        full_name: stu.full_name,
        faculty: stu.faculty,
      });

      if (dom.inputStudentPin) {
        dom.inputStudentPin.value = "";
        dom.inputStudentPin.type = "password";
      }

      if (state.sessionId.startsWith("temp_")) {
        state.sessionId = createSessionId(true);
        state.sessionPersisted = false;
      }

      const pendingAction = state.pendingPostLoginAction;
      state.pendingPostLoginAction = null;
      closeModal("modal-login");

      state.dismissedAlertIds.clear();
      state.notificationsCollapsed = false;
      await Promise.all([
        C.loadSidebarSessions(),
        C.refreshStudentMemoryBadge(),
        C.loadProactiveNotifications({ silent: true }),
      ]);
      C.startNotificationPolling();

      if (pendingAction === "upload") {
        showToast(`Đã đăng nhập ${stu.student_id}. Bạn hãy chọn lại tệp để đính kèm.`, "success");
      } else if (pendingAction === "camera") {
        showToast(`Đã đăng nhập ${stu.student_id}. Bạn hãy chọn lại ảnh để quét OCR.`, "success");
      } else if (pendingAction === "export-json") {
        showToast(`Đã đăng nhập ${stu.student_id}. Đang xuất sao lưu JSON...`, "success");
        await C.handleExportJson();
      } else if (pendingAction === "memory") {
        await C.openMemoryModal();
      } else {
        showToast(`Xin chào ${stu.full_name || stu.student_id}! Phiên đăng nhập an toàn đã sẵn sàng.`, "success");
      }
    } catch (err) {
      const errMsg = err?.message || "Đăng nhập sinh viên thất bại.";
      if (dom.studentLoginError && dom.studentLoginErrorText) {
        dom.studentLoginErrorText.textContent = errMsg;
        dom.studentLoginError.hidden = false;
      } else {
        showToast(errMsg, "error");
      }
      dom.inputStudentPin?.focus();
    } finally {
      dom.btnSubmitLogin.disabled = false;
      dom.btnSubmitLogin.textContent = "Đăng nhập Sinh viên";
    }
  }

  async function handleStudentLogout() {
    C.stopNotificationPolling();
    try {
      await api.studentAuthLogout();
    } catch {
      api.clearStudentToken();
    }
    saveStudentLocal(null);
    state.sessions = [];
    state.activeDocs = [];
    state.studentMemory = null;
    state.notifications = [];
    state.dismissedAlertIds.clear();
    C.updateMemoryBadgeUI(false);
    C.renderProactiveAlerts();
    C.renderActiveDocsBar();
    C.startNewSession({ silent: true });
    C.renderSessionList();
    showToast("Đã đăng xuất và chuyển sang chế độ khách.", "info");
  }

  function handleStudentAuthExpired(err, fallbackMsg = "") {
    if (err && err.status === 401 && state.student) {
      C.stopNotificationPolling();
      api.clearStudentToken();
      saveStudentLocal(null);
      state.sessions = [];
      state.studentMemory = null;
      state.notifications = [];
      C.updateMemoryBadgeUI(false);
      C.renderProactiveAlerts();
      C.renderSessionList();
      openStudentLoginModal("Phiên đăng nhập sinh viên đã hết hạn. Vui lòng đăng nhập lại bằng MSSV và PIN.");
      return true;
    }
    if (fallbackMsg) {
      showToast(err?.message || fallbackMsg, "error");
    }
    return false;
  }

  /* ==========================================================================
     Search Mode & Empty State
     ========================================================================== */

  function renderEmptyState() {
    const cfg = MODE_CONFIG[state.searchMode] || MODE_CONFIG.rules;
    dom.emptyGreeting.textContent = cfg.greeting;
    dom.emptyModeDesc.textContent = cfg.desc;
    dom.chatInput.placeholder = cfg.placeholder;

    dom.suggestionGrid.innerHTML = "";
    const cards = [];

    for (const item of cfg.suggestions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "suggestion-card";
      btn.dataset.prompt = item.prompt;
      btn.innerHTML = `
        ${SUGGESTION_ICONS[item.icon] || SUGGESTION_ICONS.book}
        <span class="suggestion-text-wrap">
          <span class="suggestion-title">${escapeHtml(item.title)}</span>
          <span class="suggestion-hint">${escapeHtml(item.hint)}</span>
        </span>
      `;
      dom.suggestionGrid.appendChild(btn);
      cards.push(btn);
    }

    if (!dom.emptyState.hidden) {
      staggerReveal(cards);
    }
  }

  function setSearchMode(nextMode, animate = true) {
    if (!MODE_CONFIG[nextMode]) return;
    state.searchMode = nextMode;

    dom.modeTabs.querySelectorAll(".mode-tab-btn").forEach((btn) => {
      const active = btn.dataset.mode === nextMode;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-selected", active ? "true" : "false");
    });

    const targetBtn = dom.modeTabs.querySelector(`.mode-tab-btn[data-mode="${nextMode}"]`);
    if (targetBtn) {
      slidePill(dom.modeTabPill, targetBtn, !animate);
    }

    renderEmptyState();
  }

  function updateSessionTitle(nextTitle) {
    const clean = (nextTitle || "Cuộc trò chuyện mới").trim();
    state.sessionTitle = clean;
    swapTitle(dom.chatSessionTitle, clean);
  }

  /* ==========================================================================
     DOM Reference Cache
     ========================================================================== */

  function cacheDomElements() {
    dom.appShell = document.getElementById("app-shell");
    dom.sidebarBackdrop = document.getElementById("sidebar-backdrop");
    dom.sidebar = document.getElementById("sidebar");
    dom.btnSidebarToggle = document.getElementById("btn-sidebar-toggle");
    dom.btnSidebarClose = document.getElementById("btn-sidebar-close");
    dom.btnNewSession = document.getElementById("btn-new-session");
    dom.sidebarTabs = document.getElementById("sidebar-tabs");
    dom.sidebarTabPill = document.getElementById("sidebar-tab-pill");
    dom.trashActionsBar = document.getElementById("trash-actions-bar");
    dom.btnEmptyTrash = document.getElementById("btn-empty-trash");
    dom.sessionList = document.getElementById("session-list");

    dom.btnOpenGpa = document.getElementById("btn-open-gpa");
    dom.btnOpenMyDocs = document.getElementById("btn-open-my-docs");
    dom.btnExportJson = document.getElementById("btn-export-json");
    dom.btnImportJson = document.getElementById("btn-import-json");
    dom.importJsonInput = document.getElementById("import-json-input");

    dom.btnOpenLogin = document.getElementById("btn-open-login");
    dom.profileAvatar = document.getElementById("profile-avatar");
    dom.profileName = document.getElementById("profile-name");
    dom.profileSub = document.getElementById("profile-sub");
    dom.btnStudentLogout = document.getElementById("btn-student-logout");

    dom.chatSessionTitle = document.getElementById("chat-session-title");
    dom.modeTabs = document.getElementById("mode-tabs");
    dom.modeTabPill = document.getElementById("mode-tab-pill");
    dom.btnToggleNotifications = document.getElementById("btn-toggle-notifications");
    dom.notifBellBadge = document.getElementById("notif-bell-badge");
    dom.btnOpenMemory = document.getElementById("btn-open-memory");
    dom.memoryChipDot = document.getElementById("memory-chip-dot");
    dom.btnExportWord = document.getElementById("btn-export-word");
    dom.proactiveAlertsBar = document.getElementById("proactive-alerts-bar");
    dom.proactiveAlertsInner = document.getElementById("proactive-alerts-inner");

    dom.chatViewport = document.getElementById("chat-viewport");
    dom.emptyState = document.getElementById("empty-state");
    dom.emptyGreeting = document.getElementById("empty-greeting");
    dom.emptyModeDesc = document.getElementById("empty-mode-desc");
    dom.suggestionGrid = document.getElementById("suggestion-grid");
    dom.messagesList = document.getElementById("messages-list");

    dom.activeDocsBar = document.getElementById("active-docs-bar");
    dom.chatInput = document.getElementById("chat-input");
    dom.btnAttachFile = document.getElementById("btn-attach-file");
    dom.fileUploadInput = document.getElementById("file-upload-input");
    dom.btnScanOcr = document.getElementById("btn-scan-ocr");
    dom.cameraOcrInput = document.getElementById("camera-ocr-input");
    dom.btnVoiceRecord = document.getElementById("btn-voice-record");
    dom.voiceBtnLabel = document.getElementById("voice-btn-label");
    dom.voiceTimer = document.getElementById("voice-timer");
    dom.composerStatus = document.getElementById("composer-status");
    dom.btnSendOrStop = document.getElementById("btn-send-or-stop");
    dom.iconSend = document.getElementById("icon-send");
    dom.iconStop = document.getElementById("icon-stop");

    dom.formStudentLogin = document.getElementById("form-student-login");
    dom.studentLoginError = document.getElementById("student-login-error");
    dom.studentLoginErrorText = document.getElementById("student-login-error-text");
    dom.loginContextNotice = document.getElementById("login-context-notice");
    dom.loginContextText = document.getElementById("login-context-text");
    dom.inputStudentId = document.getElementById("input-student-id");
    dom.inputStudentPin = document.getElementById("input-student-pin");
    dom.btnToggleStudentPin = document.getElementById("btn-toggle-student-pin");
    dom.inputStudentName = document.getElementById("input-student-name");
    dom.inputStudentFaculty = document.getElementById("input-student-faculty");
    dom.btnSubmitLogin = document.getElementById("btn-submit-login");

    dom.gpaFormulaBadge = document.getElementById("gpa-formula-badge");
    dom.btnGpaSample = document.getElementById("btn-gpa-sample");
    dom.btnGpaAddRow = document.getElementById("btn-gpa-add-row");
    dom.gpaVal4 = document.getElementById("gpa-val-4");
    dom.gpaVal10 = document.getElementById("gpa-val-10");
    dom.gpaValCredits = document.getElementById("gpa-val-credits");
    dom.gpaValRank = document.getElementById("gpa-val-rank");
    dom.gpaStandingBox = document.getElementById("gpa-standing-box");
    dom.gpaDrlInput = document.getElementById("gpa-drl-input");
    dom.gpaSem1Check = document.getElementById("gpa-sem1-check");
    dom.gpaRows = document.getElementById("gpa-rows");
    dom.gpaScaleBody = document.getElementById("gpa-scale-body");

    dom.docDetailTitle = document.getElementById("modal-doc-detail-title");
    dom.docDetailScopeBadge = document.getElementById("doc-detail-scope-badge");
    dom.docDetailFilename = document.getElementById("doc-detail-filename");
    dom.docDetailChunks = document.getElementById("doc-detail-chunks");
    dom.docDetailExcerptBox = document.getElementById("doc-detail-excerpt-box");
    dom.docDetailExcerptText = document.getElementById("doc-detail-excerpt-text");
    dom.docDetailContent = document.getElementById("doc-detail-content");
    dom.docDetailFileLink = document.getElementById("doc-detail-file-link");

    dom.myDocsList = document.getElementById("my-docs-list");

    dom.memoryProfileContent = document.getElementById("memory-profile-content");
    dom.memoryUpdatedMeta = document.getElementById("memory-updated-meta");
    dom.btnClearMemory = document.getElementById("btn-clear-memory");

    dom.confirmTitle = document.getElementById("confirm-title");
    dom.confirmMessage = document.getElementById("confirm-message");
    dom.btnConfirmOk = document.getElementById("btn-confirm-ok");
    dom.toastContainer = document.getElementById("toast-container");
  }

  Object.assign(C, {
    createSessionId,
    escapeHtml,
    formatTimer,
    getInitials,
    isNearBottom,
    scrollToBottom,
    renderMarkdownSafe,
    normalizeTextForSpeech,
    extractDocIdFromSource,
    showToast,
    openModal,
    closeModal,
    closeAllModals,
    askConfirm,
    isMobileViewport,
    syncNavPills,
    openMobileSidebar,
    closeMobileSidebar,
    toggleSidebar,
    loadSavedStudent,
    saveStudentLocal,
    renderStudentProfile,
    openStudentLoginModal,
    handleStudentLoginSubmit,
    handleStudentLogout,
    handleStudentAuthExpired,
    renderEmptyState,
    setSearchMode,
    updateSessionTitle,
    cacheDomElements,
  });
})(window);
