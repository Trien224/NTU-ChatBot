import * as api from "./api.js";
import { animateCounter, slidePill, staggerReveal, swapTitle } from "./motion.js";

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
      loadSidebarSessions(),
      refreshStudentMemoryBadge(),
      loadProactiveNotifications({ silent: true }),
    ]);
    startNotificationPolling();

    if (pendingAction === "upload") {
      showToast(`Đã đăng nhập ${stu.student_id}. Bạn hãy chọn lại tệp để đính kèm.`, "success");
    } else if (pendingAction === "camera") {
      showToast(`Đã đăng nhập ${stu.student_id}. Bạn hãy chọn lại ảnh để quét OCR.`, "success");
    } else if (pendingAction === "export-json") {
      showToast(`Đã đăng nhập ${stu.student_id}. Đang xuất sao lưu JSON...`, "success");
      await handleExportJson();
    } else if (pendingAction === "memory") {
      await openMemoryModal();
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
  stopNotificationPolling();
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
  updateMemoryBadgeUI(false);
  renderProactiveAlerts();
  renderActiveDocsBar();
  startNewSession({ silent: true });
  renderSessionList();
  showToast("Đã đăng xuất và chuyển sang chế độ khách.", "info");
}

function handleStudentAuthExpired(err, fallbackMsg = "") {
  if (err && err.status === 401 && state.student) {
    stopNotificationPolling();
    api.clearStudentToken();
    saveStudentLocal(null);
    state.sessions = [];
    state.studentMemory = null;
    state.notifications = [];
    updateMemoryBadgeUI(false);
    renderProactiveAlerts();
    renderSessionList();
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
    if (!handleStudentAuthExpired(err)) {
      dom.sessionList.innerHTML = `<div class="session-empty">Không tải được lịch sử: ${escapeHtml(err.message)}</div>`;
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
    dom.sessionList.innerHTML = `<div class="session-empty">${escapeHtml(msg)}</div>`;
    return;
  }

  if (!state.sessions.length) {
    const msg =
      state.sidebarStatus === "trash"
        ? "Thùng rác đang trống."
        : "Chưa có phiên hội thoại nào. Hãy đặt câu hỏi đầu tiên!";
    dom.sessionList.innerHTML = `<div class="session-empty">${escapeHtml(msg)}</div>`;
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
        updateSessionTitle(nextTitle);
      }
      await loadSidebarSessions();
      showToast("Đã đổi tên phiên hội thoại.", "success");
    } catch (err) {
      showToast(err.message || "Không thể đổi tên phiên.", "error");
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
    updateSessionTitle(titleHint);
    renderSessionList();

    const msgs = Array.isArray(history?.messages) ? history.messages : [];
    dom.messagesList.innerHTML = "";
    if (msgs.length === 0) {
      dom.emptyState.hidden = false;
      dom.messagesList.hidden = true;
      renderEmptyState();
    } else {
      dom.emptyState.hidden = true;
      dom.messagesList.hidden = false;
      for (const msg of msgs) {
        if (msg.role === "user") {
          appendUserMessage(msg.content);
        } else {
          const ui = appendAssistantMessageShell({ animateRow: false, streaming: false });
          renderSourcesStrip(ui.sourcesEl, msg.sources || [], { animate: false });
          ui.rawText = msg.content || "";
          ui.bodyEl.innerHTML = renderMarkdownSafe(ui.rawText);
          if (msg.needs_human_review === true) {
            renderEscalationBanner(ui.escalationEl, {
              reason: msg.escalation_reason || "",
              confidence: typeof msg.do_tin_cay === "number" ? msg.do_tin_cay : null,
              question: "",
            });
          }
          ui.actionsEl.hidden = false;
        }
      }
      scrollToBottom(false);
    }

    if (isMobileViewport()) {
      closeMobileSidebar();
    }
  } catch (err) {
    showToast(err.message || "Không thể tải nội dung phiên.", "error");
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
      showToast("Phiên đang ở Thùng rác. Bấm Khôi phục để mở lại.", "info");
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
      showToast(!isPinned ? "Đã ghim phiên lên đầu danh sách." : "Đã bỏ ghim phiên.", "success");
    } catch (err) {
      showToast(err.message || "Không thể cập nhật ghim.", "error");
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
      showToast("Đã chuyển phiên vào Thùng rác.", "success");
    } catch (err) {
      showToast(err.message || "Không thể xóa phiên.", "error");
    }
  } else if (action === "restore") {
    try {
      await api.restoreSession(sessionId, studentId);
      await loadSidebarSessions();
      showToast("Đã khôi phục phiên hội thoại.", "success");
    } catch (err) {
      showToast(err.message || "Không thể khôi phục phiên.", "error");
    }
  } else if (action === "perm-delete") {
    const ok = await askConfirm({
      title: "Xóa vĩnh viễn phiên?",
      message: "Toàn bộ tin nhắn trong phiên này sẽ bị xóa hoàn toàn khỏi cơ sở dữ liệu và không thể khôi phục.",
      confirmLabel: "Xóa vĩnh viễn",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.permanentDeleteSession(sessionId, studentId);
      await loadSidebarSessions();
      showToast("Đã xóa vĩnh viễn phiên hội thoại.", "success");
    } catch (err) {
      showToast(err.message || "Không thể xóa vĩnh viễn.", "error");
    }
  }
}

async function handleEmptyTrash() {
  if (!state.student) {
    openStudentLoginModal("Vui lòng đăng nhập MSSV để quản lý Thùng rác.");
    return;
  }
  if (!state.sessions.length) {
    showToast("Thùng rác hiện đang trống.", "info");
    return;
  }
  const ok = await askConfirm({
    title: "Dọn sạch Thùng rác?",
    message: `Xóa vĩnh viễn toàn bộ ${state.sessions.length} phiên trong thùng rác? Hành động này không thể hoàn tác.`,
    confirmLabel: "Dọn thùng rác",
    danger: true,
  });
  if (!ok) return;

  try {
    const res = await api.emptyTrash(state.student.student_id);
    await loadSidebarSessions();
    showToast(res?.message || "Đã dọn sạch thùng rác.", "success");
  } catch (err) {
    showToast(err.message || "Không thể dọn thùng rác.", "error");
  }
}

function startNewSession({ silent = false } = {}) {
  if (state.isStreaming && state.streamAbortController) {
    state.streamAbortController.abort();
  }
  state.sessionId = createSessionId(Boolean(state.student));
  state.sessionPersisted = false;
  updateSessionTitle("Cuộc trò chuyện mới");
  dom.messagesList.innerHTML = "";
  dom.messagesList.hidden = true;
  dom.emptyState.hidden = false;
  renderEmptyState();
  renderSessionList();
  if (isMobileViewport()) {
    closeMobileSidebar();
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
    openStudentLoginModal("Vui lòng đăng nhập MSSV để xuất sao lưu JSON dữ liệu cá nhân.", "export-json");
    return;
  }
  try {
    const { blob, filename } = await api.exportSessionsJson(state.student.student_id);
    api.triggerBlobDownload(blob, filename);
    showToast(`Đã tải xuống tệp sao lưu ${filename}.`, "success");
  } catch (err) {
    showToast(err.message || "Xuất JSON sao lưu thất bại.", "error");
  }
}

async function handleImportJsonFile(event) {
  const file = event.target.files?.[0];
  event.target.value = "";
  if (!file) return;

  if (!state.student) {
    openStudentLoginModal("Vui lòng đăng nhập MSSV trước khi nhập dữ liệu sao lưu JSON.");
    return;
  }

  try {
    const res = await api.importSessionsJson(file, state.student.student_id);
    await loadSidebarSessions();
    showToast(res?.message || "Đã khôi phục dữ liệu từ file JSON.", "success");
  } catch (err) {
    showToast(err.message || "Không thể nhập tệp JSON sao lưu.", "error");
  }
}

async function handleExportWord() {
  if (!state.student) {
    openStudentLoginModal("Chế độ khách không lưu phiên trên máy chủ. Đăng nhập MSSV để lưu và xuất biên bản Word.");
    return;
  }
  if (!state.sessionPersisted) {
    showToast("Hãy gửi ít nhất một câu hỏi trong phiên này trước khi xuất Word.", "info");
    return;
  }
  dom.btnExportWord.disabled = true;
  try {
    const { blob, filename } = await api.exportSessionWord(state.sessionId, state.student.student_id);
    api.triggerBlobDownload(blob, filename);
    showToast(`Đã xuất biên bản Word (${filename}).`, "success");
  } catch (err) {
    showToast(err.message || "Không thể xuất file Word cho phiên này.", "error");
  } finally {
    dom.btnExportWord.disabled = false;
  }
}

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
    <p class="escalation-banner-reason">${escapeHtml(cleanReason)}</p>
    <div class="escalation-banner-actions">
      <button
        type="button"
        class="escalation-hitl-btn"
        data-escalation-action="prepare-hitl"
        data-question="${escapeHtml(String(question || "").slice(0, 300))}"
        data-reason="${escapeHtml(cleanReason.slice(0, 300))}"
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

  const docId = extractDocIdFromSource(src);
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
  openModal("modal-doc-detail");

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
      openStudentLoginModal("Vui lòng đăng nhập MSSV để gửi phiếu yêu cầu lên Phòng Giáo vụ.");
      return;
    }
    const q = escalationBtn.dataset.question || "";
    const reason = escalationBtn.dataset.reason || "";
    const qPart = q ? ` cho câu hỏi: "${q}"` : "";
    const rPart = reason ? ` (Lý do: ${reason})` : "";
    dom.chatInput.value = `Hãy gửi yêu cầu lên Phòng Giáo vụ hỗ trợ trực tiếp${qPart}${rPart}.`;
    autoResizeComposer();
    dom.chatInput.focus();
    showToast("Đã soạn sẵn yêu cầu gửi Phòng Giáo vụ — bấm Gửi để lập phiếu chờ duyệt.", "info");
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
      showToast("Đã sao chép nội dung trả lời.", "success");
    } catch {
      showToast("Trình duyệt không cho phép sao chép tự động.", "warning");
    }
  } else if (action === "tts") {
    if (typeof window.speechSynthesis === "undefined") {
      showToast("Trình duyệt hiện tại không hỗ trợ đọc giọng nói (Web Speech API).", "warning");
      return;
    }

    if (state.speakingButtonEl === actionBtn) {
      stopSpeechPlayback();
      return;
    }

    stopSpeechPlayback();

    const spokenText = normalizeTextForSpeech(rawText);
    if (!spokenText) {
      showToast("Không có nội dung văn bản để đọc.", "info");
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
    showToast("Vui lòng đợi tài liệu đang xử lý hoàn tất.", "info");
    return;
  }

  dom.chatInput.value = "";
  autoResizeComposer();

  dom.emptyState.hidden = true;
  dom.messagesList.hidden = false;

  appendUserMessage(question);
  const assistantUI = appendAssistantMessageShell({ animateRow: true, streaming: true });
  scrollToBottom(true);

  const abortController = new AbortController();
  state.isStreaming = true;
  state.streamAbortController = abortController;
  updateSendButtonUI();

  let rafScheduled = false;
  const flushMarkdown = () => {
    rafScheduled = false;
    const stickBottom = isNearBottom(dom.chatViewport, 110);
    assistantUI.bodyEl.innerHTML = renderMarkdownSafe(assistantUI.rawText);
    if (stickBottom) {
      scrollToBottom(false);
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
          assistantUI.bodyEl.innerHTML = renderMarkdownSafe(assistantUI.rawText);
          assistantUI.indicator.hidden = true;
          if (donePayload && donePayload.can_nguoi_xu_ly === true) {
            renderEscalationBanner(assistantUI.escalationEl, {
              reason: donePayload.ly_do_chuyen_giao_vu || "",
              confidence: typeof donePayload.do_tin_cay === "number" ? donePayload.do_tin_cay : null,
              question,
            });
          }
          assistantUI.actionsEl.hidden = !assistantUI.rawText.trim();
          scrollToBottom(false);
        },
        onError(err) {
          assistantUI.indicator.hidden = true;
          if (!assistantUI.rawText.trim()) {
            assistantUI.bodyEl.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err.message)}</div>`;
          }
          showToast(err.message || "Lỗi khi tạo câu trả lời.", "error");
        },
      }
    );

    if (result?.aborted) {
      assistantUI.indicator.hidden = true;
      if (assistantUI.rawText.trim()) {
        assistantUI.bodyEl.innerHTML = renderMarkdownSafe(assistantUI.rawText);
        assistantUI.actionsEl.hidden = false;
      } else {
        assistantUI.bodyEl.innerHTML = `<p style="color:var(--text-muted); font-style:italic;">Đã dừng tạo phản hồi.</p>`;
      }
      showToast("Đã dừng luồng phản hồi.", "info");
    } else if (state.student) {
      state.sessionPersisted = true;
      await loadSidebarSessions();
      const updatedSession = state.sessions.find((s) => s.session_id === state.sessionId);
      if (updatedSession && updatedSession.title) {
        updateSessionTitle(updatedSession.title);
      }
      setTimeout(() => {
        if (state.student) {
          refreshStudentMemoryBadge();
          loadProactiveNotifications({ silent: true });
        }
      }, 350);
    }
  } catch (err) {
    assistantUI.indicator.hidden = true;
    const msg = err?.message || "Không thể kết nối máy chủ NTU EduBot.";
    assistantUI.bodyEl.innerHTML = `<div class="inline-notice is-error">${escapeHtml(msg)}</div>`;
    showToast(msg, "error");
  } finally {
    state.isStreaming = false;
    state.streamAbortController = null;
    updateSendButtonUI();
    dom.chatInput.focus();
  }
}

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
      <span class="doc-chip-title">${escapeHtml(doc.title)}</span>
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
  openModal("modal-doc-detail");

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
    showToast("Đã gỡ tài liệu khỏi ngữ cảnh câu hỏi.", "info");
  } else if (action === "delete") {
    if (!state.student) {
      openStudentLoginModal("Vui lòng đăng nhập MSSV để xóa tài liệu cá nhân.");
      return;
    }
    const ok = await askConfirm({
      title: "Xóa tài liệu cá nhân?",
      message: `Xóa vĩnh viễn "${docObj?.title || docId}" khỏi kho dữ liệu của bạn?`,
      confirmLabel: "Xóa tài liệu",
      danger: true,
    });
    if (!ok) return;

    try {
      await api.deleteDocument(docId, state.student.student_id);
      removeActiveDocContext(docId);
      showToast("Đã xóa tài liệu cá nhân.", "success");
    } catch (err) {
      showToast(err.message || "Không thể xóa tài liệu.", "error");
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
    openStudentLoginModal(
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
    showToast(
      `Đã nạp "${res.extra_info?.title || res.filename}" (${res.total_chunks} đoạn trích). Bạn có thể hỏi hoặc đối chiếu ngay.`,
      "success",
      5000
    );
  } catch (err) {
    showToast(err.message || "Tải lên và xử lý tài liệu thất bại.", "error");
  } finally {
    setUploadingStatus(false, "");
  }
}

async function openMyDocsModal() {
  if (!state.student) {
    openStudentLoginModal("Vui lòng đăng nhập MSSV để xem danh sách tài liệu cá nhân đã tải lên.");
    return;
  }
  dom.myDocsList.innerHTML = `<div class="skeleton-line" style="width:100%; height:44px;"></div>`;
  openModal("modal-my-docs");

  try {
    const docs = await api.listStudentDocuments(state.student.student_id);
    renderMyDocsList(Array.isArray(docs) ? docs : []);
  } catch (err) {
    if (err?.status === 401) {
      closeModal("modal-my-docs");
      handleStudentAuthExpired(err);
      return;
    }
    dom.myDocsList.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err.message)}</div>`;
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
      <div class="my-doc-title" title="${escapeHtml(doc.title || doc.filename)}">${escapeHtml(doc.title || doc.filename)}</div>
      <div class="my-doc-sub">${escapeHtml(doc.filename || "")} · <span class="mono-num">${doc.total_chunks || 0}</span> đoạn</div>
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
    const ok = await askConfirm({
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
      showToast("Đã xóa tài liệu cá nhân.", "success");
    } catch (err) {
      showToast(err.message || "Không thể xóa tài liệu.", "error");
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
    openStudentLoginModal(
      "Vui lòng đăng nhập MSSV để sử dụng tính năng chuyển giọng nói thành văn bản."
    );
    return;
  }

  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || typeof MediaRecorder === "undefined") {
    showToast("Trình duyệt không hỗ trợ ghi âm microphone.", "warning");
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
        showToast("Không thu được dữ liệu âm thanh.", "warning");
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
          autoResizeComposer();
          dom.chatInput.focus();
          showToast("Đã nhận diện giọng nói.", "success");
        } else {
          showToast("Không nhận diện được lời nói trong đoạn ghi âm.", "warning");
        }
      } catch (err) {
        if (!handleStudentAuthExpired(err)) {
          showToast(err.message || "Lỗi chuyển giọng nói thành văn bản.", "error");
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
      dom.voiceTimer.textContent = formatTimer(state.recordingSeconds);
      if (state.recordingSeconds >= 90 && state.mediaRecorder && state.isRecording) {
        state.mediaRecorder.stop();
      }
    }, 1000);
  } catch (err) {
    stopRecordingStreams();
    showToast("Không thể truy cập microphone. Hãy kiểm tra quyền trình duyệt.", "error");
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
      <td><strong>${escapeHtml(g.grade)}</strong></td>
      <td class="mono-num">${Number(g.min_score10).toFixed(1)} – ${Number(g.max_score10).toFixed(1)}</td>
      <td class="mono-num">${Number(g.gpa4).toFixed(1)}</td>
      <td>${escapeHtml(g.label)}</td>
    `;
    dom.gpaScaleBody.appendChild(tr);
  }
}

function addGpaRow(preset = { name: "", credits: 3, qt: "", thi: "" }) {
  const row = document.createElement("div");
  row.className = "gpa-row-grid";
  row.innerHTML = `
    <input type="text" class="form-input gpa-row-name" placeholder="Tên học phần" value="${escapeHtml(preset.name)}" />
    <input type="number" class="form-input mono-num gpa-row-credits" min="1" max="15" step="1" placeholder="TC" value="${escapeHtml(preset.credits)}" />
    <input type="number" class="form-input mono-num gpa-row-qt" min="0" max="10" step="0.1" placeholder="Đ.QT" value="${escapeHtml(preset.qt)}" />
    <input type="number" class="form-input mono-num gpa-row-thi" min="0" max="10" step="0.1" placeholder="Đ.Thi" value="${escapeHtml(preset.thi)}" />
    <span class="badge badge-neutral mono-num gpa-row-result">-</span>
    <button type="button" class="icon-btn" data-gpa-remove="1" title="Xóa học phần" aria-label="Xóa học phần">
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
  openModal("modal-gpa");

  if (!state.gpaConfig) {
    try {
      state.gpaConfig = await api.getGpaConfig();
    } catch {
      state.gpaConfig = getFallbackGpaConfig();
      showToast("Đang dùng công thức GPA chuẩn NTU mặc định.", "warning");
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
      handleStudentAuthExpired(err);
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
        <div class="memory-field-value mono-num">${escapeHtml(profile.cohort)}</div>
      </div>
    `);
  }
  if (profile.major) {
    cards.push(`
      <div class="memory-field-card">
        <div class="memory-field-label">Chuyên ngành / Khoa</div>
        <div class="memory-field-value">${escapeHtml(profile.major)}</div>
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
        <div class="memory-field-value">${escapeHtml(profile.owed_courses.join(", "))}</div>
      </div>
    `);
  }
  if (Array.isArray(profile.academic_notes) && profile.academic_notes.length > 0) {
    cards.push(`
      <div class="memory-field-card is-full">
        <div class="memory-field-label">Ghi chú học vụ</div>
        <div class="memory-field-value">${escapeHtml(profile.academic_notes.join("; "))}</div>
      </div>
    `);
  }

  dom.memoryProfileContent.innerHTML = `<div class="memory-profile-grid">${cards.join("")}</div>`;
}

async function openMemoryModal() {
  if (!state.student) {
    openStudentLoginModal(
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
  openModal("modal-memory");

  try {
    const data = await api.getStudentMemory();
    state.studentMemory = data;
    updateMemoryBadgeUI(Boolean(data?.has_memory));
    renderMemoryModalContent(data);
  } catch (err) {
    if (handleStudentAuthExpired(err)) {
      closeModal("modal-memory");
      return;
    }
    if (dom.memoryProfileContent) {
      dom.memoryProfileContent.innerHTML = `<div class="inline-notice is-error">${escapeHtml(err?.message || "Không tải được hồ sơ ghi nhớ.")}</div>`;
    }
  }
}

async function handleClearMemory() {
  if (!state.student) return;
  const ok = await askConfirm({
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
    showToast("Đã xóa hồ sơ ghi nhớ dài hạn.", "success");
  } catch (err) {
    if (!handleStudentAuthExpired(err)) {
      showToast(err?.message || "Không thể xóa hồ sơ ghi nhớ.", "error");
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
        ? `<button type="button" class="btn btn-sm btn-secondary" data-ack-request-id="${escapeHtml(alert.request_id)}">Đã xem</button>`
        : `<button type="button" class="btn btn-sm btn-ghost" data-dismiss-alert-id="${escapeHtml(alert.id)}" aria-label="Ẩn thông báo">Ẩn</button>`;

      return `
        <div class="proactive-alert-item ${sevClass}" role="status">
          <div class="proactive-alert-body">
            <div class="proactive-alert-title">${escapeHtml(alert.title)}</div>
            <div class="proactive-alert-msg">${escapeHtml(alert.message)}</div>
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
      handleStudentAuthExpired(err);
      return;
    }
    if (!silent) {
      showToast(err?.message || "Không tải được thông báo học vụ.", "error");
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
      showToast("Đã xác nhận xem thông báo duyệt đơn.", "success");
    } catch (err) {
      ackBtn.disabled = false;
      if (!handleStudentAuthExpired(err)) {
        showToast(err?.message || "Không thể xác nhận thông báo.", "error");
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

/* ==========================================================================
   DOM Binding & Initialization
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

function bindEvents() {
  dom.btnSidebarToggle.addEventListener("click", toggleSidebar);
  dom.btnSidebarClose.addEventListener("click", toggleSidebar);
  dom.sidebarBackdrop.addEventListener("click", closeMobileSidebar);

  dom.btnNewSession.addEventListener("click", () => startNewSession());

  dom.sidebarTabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".sidebar-tab-btn");
    if (!btn) return;
    setSidebarTab(btn.dataset.status, true);
  });

  dom.btnEmptyTrash.addEventListener("click", handleEmptyTrash);
  dom.sessionList.addEventListener("click", handleSessionListClick);
  dom.sessionList.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && e.target.classList.contains("session-item")) {
      handleSessionListClick(e);
    }
  });

  dom.modeTabs.addEventListener("click", (e) => {
    const btn = e.target.closest(".mode-tab-btn");
    if (!btn) return;
    setSearchMode(btn.dataset.mode, true);
  });

  dom.btnExportWord.addEventListener("click", handleExportWord);
  dom.btnOpenMemory?.addEventListener("click", openMemoryModal);
  dom.btnClearMemory?.addEventListener("click", handleClearMemory);
  dom.btnToggleNotifications?.addEventListener("click", () => {
    state.notificationsCollapsed = !state.notificationsCollapsed;
    if (!state.notificationsCollapsed) {
      state.dismissedAlertIds.clear();
      loadProactiveNotifications({ silent: false });
    } else {
      renderProactiveAlerts();
    }
  });
  dom.proactiveAlertsInner?.addEventListener("click", handleProactiveAlertClick);

  document.addEventListener("visibilitychange", () => {
    if (!state.student) {
      stopNotificationPolling();
      return;
    }
    if (document.visibilityState === "visible") {
      loadProactiveNotifications({ silent: true });
      startNotificationPolling();
    } else {
      stopNotificationPolling();
    }
  });
  dom.btnOpenGpa.addEventListener("click", openGpaModal);
  dom.btnOpenMyDocs.addEventListener("click", openMyDocsModal);
  dom.btnExportJson.addEventListener("click", handleExportJson);
  dom.btnImportJson.addEventListener("click", () => dom.importJsonInput.click());
  dom.importJsonInput.addEventListener("change", handleImportJsonFile);

  dom.btnOpenLogin.addEventListener("click", () => openStudentLoginModal());
  dom.btnStudentLogout.addEventListener("click", handleStudentLogout);
  dom.formStudentLogin.addEventListener("submit", handleStudentLoginSubmit);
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
  dom.activeDocsBar.addEventListener("click", handleActiveDocsClick);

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
      openStudentLoginModal(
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
    if (file) handleFileUpload(file, false);
  });

  dom.btnScanOcr.addEventListener("click", () => {
    if (!state.student) {
      openStudentLoginModal(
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
    if (file) handleFileUpload(file, true);
  });

  dom.btnVoiceRecord.addEventListener("click", handleVoiceToggle);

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
    recalculateGpa();
  });

  dom.myDocsList.addEventListener("click", handleMyDocsClick);

  document.querySelectorAll("[data-close-modal]").forEach((btn) => {
    btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
  });

  document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) closeModal(backdrop.id);
    });
  });

  dom.btnConfirmOk.addEventListener("click", () => {
    const resolve = state.confirmResolve;
    state.confirmResolve = null;
    closeModal("modal-confirm");
    if (typeof resolve === "function") resolve(true);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") closeAllModals();
  });

  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => {
      if (!isMobileViewport()) {
        closeMobileSidebar();
      }
      syncNavPills(true);
    }, 100);
  });
}

async function init() {
  cacheDomElements();
  state.student = null;
  state.sessionId = createSessionId(false);

  bindEvents();
  renderStudentProfile();
  setSearchMode("rules", false);
  setSidebarTab("active", false);
  updateSendButtonUI();
  autoResizeComposer();

  requestAnimationFrame(() => syncNavPills(true));
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => syncNavPills(true)).catch(() => {});
  }

  try {
    const me = await api.studentAuthMe({ optional: true });
    if (me && me.authenticated && me.student_id) {
      const stu = me.student || { student_id: me.student_id };
      saveStudentLocal({
        student_id: stu.student_id || me.student_id,
        full_name: stu.full_name || `Sinh viên ${me.student_id}`,
        faculty: stu.faculty || "Công nghệ Thông tin",
      });
      state.sessionId = createSessionId(true);
      await Promise.all([
        loadSidebarSessions(),
        refreshStudentMemoryBadge(),
        loadProactiveNotifications({ silent: true }),
      ]);
      startNotificationPolling();
    } else {
      api.clearStudentToken();
      saveStudentLocal(null);
      updateMemoryBadgeUI(false);
      renderProactiveAlerts();
    }
  } catch {
    api.clearStudentToken();
    saveStudentLocal(null);
    updateMemoryBadgeUI(false);
    renderProactiveAlerts();
  }
}

document.addEventListener("DOMContentLoaded", init);
