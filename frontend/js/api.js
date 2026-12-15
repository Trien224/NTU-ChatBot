(function (global) {
  "use strict";

/**
 * NTU EduBot — Shared Frontend API SDK
 * Centralizes all REST, multipart, blob download, and SSE streaming calls
 * for both the Student Portal (/) and the Admin Portal (/admin).
 */

const API_BASE = "/api/v1";
const ADMIN_TOKEN_KEY = "ntu_admin_token";
const STUDENT_TOKEN_KEY = "ntu_student_token";

class ApiError extends Error {
  /**
   * @param {string} message
   * @param {number} status
   * @param {any} payload
   */
  constructor(message, status = 500, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

function getAdminToken() {
  try {
    return sessionStorage.getItem(ADMIN_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

function setAdminToken(token) {
  try {
    if (token) {
      sessionStorage.setItem(ADMIN_TOKEN_KEY, token);
    } else {
      sessionStorage.removeItem(ADMIN_TOKEN_KEY);
    }
  } catch {
    // Ignore storage restriction errors; HttpOnly cookie remains active
  }
}

function clearAdminToken() {
  setAdminToken("");
}

function getStudentToken() {
  try {
    return sessionStorage.getItem(STUDENT_TOKEN_KEY) || "";
  } catch {
    return "";
  }
}

function setStudentToken(token) {
  try {
    if (token) {
      sessionStorage.setItem(STUDENT_TOKEN_KEY, token);
    } else {
      sessionStorage.removeItem(STUDENT_TOKEN_KEY);
    }
  } catch {
    // Ignore storage restriction errors; HttpOnly cookie remains active
  }
}

function clearStudentToken() {
  setStudentToken("");
}

function buildQuery(params = {}) {
  const sp = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && String(value).trim() !== "") {
      sp.set(key, String(value).trim());
    }
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : "";
}

function extractErrorMessage(payload, fallbackText, status) {
  if (payload && typeof payload === "object") {
    const detail = payload.detail;
    if (typeof detail === "string" && detail.trim()) {
      return detail.trim();
    }
    if (Array.isArray(detail) && detail.length > 0) {
      const first = detail[0];
      if (typeof first === "string") return first;
      if (first && typeof first.msg === "string") return first.msg;
    }
    if (typeof payload.message === "string" && payload.message.trim()) {
      return payload.message.trim();
    }
  }
  if (typeof fallbackText === "string" && fallbackText.trim()) {
    return fallbackText.trim();
  }
  return `Yêu cầu thất bại (HTTP ${status}).`;
}

function extractFilenameFromHeaders(headers, fallbackFilename) {
  const disposition = headers.get("content-disposition") || "";
  const utf8Match = disposition.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match && utf8Match[1]) {
    try {
      return decodeURIComponent(utf8Match[1].replace(/["']/g, "").trim());
    } catch {
      return utf8Match[1].replace(/["']/g, "").trim();
    }
  }
  const asciiMatch = disposition.match(/filename=([^;]+)/i);
  if (asciiMatch && asciiMatch[1]) {
    return asciiMatch[1].replace(/["']/g, "").trim();
  }
  return fallbackFilename;
}

async function parseErrorResponse(response) {
  const contentType = (response.headers.get("content-type") || "").toLowerCase();
  let payload = null;
  let rawText = "";
  try {
    if (contentType.includes("application/json")) {
      payload = await response.json();
    } else {
      rawText = await response.text();
      try {
        payload = JSON.parse(rawText);
      } catch {
        payload = null;
      }
    }
  } catch {
    // Ignore body parsing errors
  }
  const message = extractErrorMessage(payload, rawText, response.status);
  return new ApiError(message, response.status, payload);
}

/**
 * Unified request helper with credentials and optional Admin/Student Bearer injection.
 */
async function apiRequest(
  path,
  {
    method = "GET",
    body = undefined,
    headers = {},
    admin = false,
    student = false,
    signal = undefined,
    responseType = "json",
    fallbackFilename = "download",
  } = {}
) {
  const finalHeaders = { ...headers };

  if (admin) {
    const token = getAdminToken();
    if (token && !finalHeaders.Authorization) {
      finalHeaders.Authorization = `Bearer ${token}`;
    }
  } else if (student) {
    const token = getStudentToken();
    if (token && !finalHeaders.Authorization) {
      finalHeaders.Authorization = `Bearer ${token}`;
    }
  }

  let finalBody = body;
  if (body !== undefined && body !== null && !(body instanceof FormData) && !(body instanceof Blob)) {
    if (typeof body === "object") {
      finalBody = JSON.stringify(body);
      if (!finalHeaders["Content-Type"]) {
        finalHeaders["Content-Type"] = "application/json";
      }
    }
  }

  const response = await fetch(path, {
    method,
    credentials: "include",
    headers: finalHeaders,
    body: finalBody,
    signal,
  });

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (responseType === "blob") {
    const blob = await response.blob();
    const filename = extractFilenameFromHeaders(response.headers, fallbackFilename);
    return { blob, filename };
  }

  if (responseType === "text") {
    return response.text();
  }

  if (response.status === 204) {
    return null;
  }

  return response.json();
}

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename || "download";
  link.style.display = "none";
  document.body.appendChild(link);
  link.click();
  setTimeout(() => {
    URL.revokeObjectURL(url);
    link.remove();
  }, 500);
}

/* ==========================================================================
   System Status & Health
   ========================================================================== */

function getApiStatus() {
  return apiRequest(`${API_BASE}/status`);
}

function getHealth() {
  return apiRequest("/health");
}

/* ==========================================================================
   Admin Authentication (/api/v1/auth/*)
   ========================================================================== */

async function adminLogin(pin) {
  const data = await apiRequest(`${API_BASE}/auth/admin-login`, {
    method: "POST",
    body: { pin },
  });
  if (data && data.access_token) {
    setAdminToken(data.access_token);
  }
  return data;
}

function adminMe({ optional = false } = {}) {
  const qs = optional ? "?optional=1" : "";
  return apiRequest(`${API_BASE}/auth/admin-me${qs}`, { admin: true });
}

async function adminLogout() {
  try {
    return await apiRequest(`${API_BASE}/auth/admin-logout`, {
      method: "POST",
      admin: true,
    });
  } finally {
    clearAdminToken();
  }
}

/* ==========================================================================
   Student Signed Token Authentication (/api/v1/auth/student/*)
   ========================================================================== */

async function studentAuthLogin({
  student_id,
  pin,
  full_name = null,
  faculty = null,
}) {
  const data = await apiRequest(`${API_BASE}/auth/student/login`, {
    method: "POST",
    body: { student_id, pin, full_name, faculty },
  });
  if (data && data.access_token) {
    setStudentToken(data.access_token);
  }
  return data;
}

function studentAuthMe({ optional = false } = {}) {
  const qs = optional ? "?optional=1" : "";
  return apiRequest(`${API_BASE}/auth/student/me${qs}`, { student: true });
}

async function studentAuthLogout() {
  try {
    return await apiRequest(`${API_BASE}/auth/student/logout`, {
      method: "POST",
      student: true,
    });
  } finally {
    clearStudentToken();
  }
}

/* ==========================================================================
   Student Profile & Chat (/api/v1/chat/*)
   ========================================================================== */

function sendChatMessage({
  session_id,
  question,
  top_k = 5,
  student_id = null,
  active_doc_ids = [],
  search_mode = "rules",
}) {
  return apiRequest(`${API_BASE}/chat/message`, {
    method: "POST",
    student: true,
    body: {
      session_id,
      question,
      top_k,
      student_id,
      active_doc_ids,
      search_mode,
    },
  });
}

/**
 * Stream chat answer over POST SSE using fetch + ReadableStream + AbortController.
 * Handles chunk boundaries cleanly via line buffering and processes:
 * `sources`, `message`, `done`, and `error`.
 */
async function streamChat(
  {
    session_id,
    question,
    top_k = 5,
    student_id = null,
    active_doc_ids = [],
    search_mode = "rules",
  },
  { signal, onSources, onMessage, onDone, onError } = {}
) {
  const headers = {
    "Content-Type": "application/json",
    Accept: "text/event-stream",
  };
  const studentToken = getStudentToken();
  if (studentToken) {
    headers.Authorization = `Bearer ${studentToken}`;
  }

  let response;
  try {
    response = await fetch(`${API_BASE}/chat/stream`, {
      method: "POST",
      credentials: "include",
      headers,
      body: JSON.stringify({
        session_id,
        question,
        top_k,
        student_id,
        active_doc_ids,
        search_mode,
      }),
      signal,
    });
  } catch (err) {
    if (err && err.name === "AbortError") {
      return { aborted: true, completed: false };
    }
    throw err;
  }

  if (!response.ok) {
    throw await parseErrorResponse(response);
  }

  if (!response.body) {
    throw new ApiError("Trình duyệt không hỗ trợ đọc luồng phản hồi (ReadableStream).", 500);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");

  let lineBuffer = "";
  let currentEvent = "message";
  let dataLines = [];
  let completed = false;
  let errorReceived = false;

  const dispatchEvent = () => {
    if (dataLines.length === 0) {
      currentEvent = "message";
      return;
    }

    const rawData = dataLines.join("\n");
    const eventName = (currentEvent || "message").trim().toLowerCase();
    dataLines = [];
    currentEvent = "message";

    let parsed = rawData;
    try {
      parsed = JSON.parse(rawData);
    } catch {
      // Keep raw string if payload is plain text
    }

    if (eventName === "sources") {
      onSources?.(Array.isArray(parsed) ? parsed : []);
    } else if (eventName === "message") {
      const token =
        parsed && typeof parsed === "object"
          ? parsed.token ?? parsed.content ?? ""
          : typeof parsed === "string"
            ? parsed
            : "";
      if (token) {
        onMessage?.(String(token), parsed);
      }
    } else if (eventName === "done") {
      completed = true;
      onDone?.(parsed);
    } else if (eventName === "error") {
      errorReceived = true;
      const errMsg =
        parsed && typeof parsed === "object"
          ? parsed.message || parsed.detail || "Đã xảy ra lỗi khi tạo phản hồi."
          : String(parsed || "Đã xảy ra lỗi khi tạo phản hồi.");
      onError?.(new ApiError(errMsg, 500, parsed));
    }
  };

  const processLine = (rawLine) => {
    const line = rawLine.endsWith("\r") ? rawLine.slice(0, -1) : rawLine;
    if (line === "") {
      dispatchEvent();
      return;
    }
    if (line.startsWith(":")) {
      return;
    }
    if (line.startsWith("event:")) {
      currentEvent = line.slice(6).trim();
      return;
    }
    if (line.startsWith("data:")) {
      const val = line.slice(5);
      dataLines.push(val.startsWith(" ") ? val.slice(1) : val);
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;

      lineBuffer += decoder.decode(value, { stream: true });
      let newlineIdx;
      while ((newlineIdx = lineBuffer.indexOf("\n")) !== -1) {
        const line = lineBuffer.slice(0, newlineIdx);
        lineBuffer = lineBuffer.slice(newlineIdx + 1);
        processLine(line);
      }
    }

    lineBuffer += decoder.decode();
    if (lineBuffer.length > 0) {
      const trailingLines = lineBuffer.split("\n");
      for (const l of trailingLines) {
        processLine(l);
      }
    }
    dispatchEvent();

    if (!completed && !errorReceived) {
      onDone?.({ status: "completed", session_id });
    }
    return { aborted: false, completed: true };
  } catch (err) {
    if ((err && err.name === "AbortError") || signal?.aborted) {
      return { aborted: true, completed: false };
    }
    throw err;
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // Ignore lock release issues
    }
  }
}

/* ==========================================================================
   Session Lifecycle & Backup (/api/v1/chat/sessions*)
   ========================================================================== */

function listSessions({ student_id = null, status = "active", limit = 50 } = {}) {
  const qs = buildQuery({ student_id, status, limit });
  return apiRequest(`${API_BASE}/chat/sessions${qs}`, { student: true });
}

function getChatHistory(session_id, student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/history/${encodeURIComponent(session_id)}${qs}`, {
    admin,
    student: !admin,
  });
}

function updateSession(session_id, { title = undefined, is_pinned = undefined }, student_id = null) {
  const qs = buildQuery({ student_id });
  const body = {};
  if (title !== undefined) body.title = title;
  if (is_pinned !== undefined) body.is_pinned = is_pinned;
  return apiRequest(`${API_BASE}/chat/sessions/${encodeURIComponent(session_id)}${qs}`, {
    method: "PATCH",
    body,
    student: true,
  });
}

function softDeleteSession(session_id, student_id = null) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/${encodeURIComponent(session_id)}${qs}`, {
    method: "DELETE",
    student: true,
  });
}

function restoreSession(session_id, student_id = null) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/${encodeURIComponent(session_id)}/restore${qs}`, {
    method: "POST",
    student: true,
  });
}

function permanentDeleteSession(session_id, student_id = null) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/${encodeURIComponent(session_id)}/permanent${qs}`, {
    method: "DELETE",
    student: true,
  });
}

function clearAllSessions(student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/all${qs}`, {
    method: "DELETE",
    admin,
    student: !admin,
  });
}

function emptyTrash(student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/trash/empty${qs}`, {
    method: "DELETE",
    admin,
    student: !admin,
  });
}

function exportSessionWord(session_id, student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/${encodeURIComponent(session_id)}/export-word${qs}`, {
    responseType: "blob",
    admin,
    student: !admin,
    fallbackFilename: `NTU_EduBot_TuVanHocVu_${session_id.slice(0, 12)}.doc`,
  });
}

function exportSessionsJson(student_id = "all", { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/export-json${qs}`, {
    responseType: "blob",
    admin,
    student: !admin,
    fallbackFilename: `NTU_Backup_${student_id || "all"}.json`,
  });
}

function importSessionsJson(fileOrPayload, student_id = null) {
  if (fileOrPayload instanceof File || fileOrPayload instanceof Blob) {
    const formData = new FormData();
    formData.append("file", fileOrPayload, fileOrPayload.name || "backup.json");
    if (student_id) {
      formData.append("student_id", student_id);
    }
    return apiRequest(`${API_BASE}/chat/sessions/import-json`, {
      method: "POST",
      body: formData,
      student: true,
    });
  }

  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/chat/sessions/import-json${qs}`, {
    method: "POST",
    body: fileOrPayload,
    student: true,
  });
}

/* ==========================================================================
   GPA Config & Admin Stats (/api/v1/chat/gpa-config, admin-*)
   ========================================================================== */

function getGpaConfig() {
  return apiRequest(`${API_BASE}/chat/gpa-config`);
}

/* ==========================================================================
   Student Long-Term Memory & Proactive Alerts (/api/v1/chat/memory, notifications)
   ========================================================================== */

function getStudentMemory() {
  return apiRequest(`${API_BASE}/chat/memory`, { student: true });
}

function clearStudentMemory() {
  return apiRequest(`${API_BASE}/chat/memory`, {
    method: "DELETE",
    student: true,
  });
}

function getProactiveNotifications() {
  return apiRequest(`${API_BASE}/chat/notifications`, { student: true });
}

function ackNotifications(requestIds = null) {
  const body = Array.isArray(requestIds) && requestIds.length ? { request_ids: requestIds } : {};
  return apiRequest(`${API_BASE}/chat/notifications/ack`, {
    method: "POST",
    body,
    student: true,
  });
}

function updateGpaConfig(config) {
  return apiRequest(`${API_BASE}/chat/gpa-config`, {
    method: "PUT",
    body: config,
    admin: true,
  });
}

function resetGpaConfig() {
  return apiRequest(`${API_BASE}/chat/gpa-config/reset`, {
    method: "POST",
    admin: true,
  });
}

function getAdminStats() {
  return apiRequest(`${API_BASE}/chat/admin-stats`, { admin: true });
}

function getAdminOverviewDetails(limit = 50) {
  const qs = buildQuery({ limit });
  return apiRequest(`${API_BASE}/chat/admin-overview-details${qs}`, { admin: true });
}

function getAdminTraces(limit = 50, { includeBackground = false } = {}) {
  const qs = buildQuery({
    limit,
    include_background: includeBackground ? "true" : "false",
  });
  return apiRequest(`${API_BASE}/admin/traces${qs}`, { admin: true });
}

function getAdminApprovals({ status = null, limit = 100 } = {}) {
  const qs = buildQuery({ status, limit });
  return apiRequest(`${API_BASE}/admin/approvals${qs}`, { admin: true });
}

function decideAdminApproval(request_id, { decision, review_note = "" }) {
  return apiRequest(`${API_BASE}/admin/approvals/${encodeURIComponent(request_id)}/decision`, {
    method: "POST",
    body: { decision, review_note },
    admin: true,
  });
}

/* ==========================================================================
   Document Ingestion & Management (/api/v1/documents/*)
   ========================================================================== */

function uploadDocument({
  file,
  title = null,
  student_id = null,
  scope = "student",
  category = "rules",
  admin = false,
}) {
  const formData = new FormData();
  formData.append("file", file);
  if (title && title.trim()) formData.append("title", title.trim());
  if (student_id && student_id.trim()) formData.append("student_id", student_id.trim());
  if (scope) formData.append("scope", scope);
  if (category) formData.append("category", category);

  return apiRequest(`${API_BASE}/documents/upload`, {
    method: "POST",
    body: formData,
    admin,
    student: !admin,
  });
}

function scanCameraDocument({
  file,
  title = null,
  student_id = null,
  scope = "student",
  category = "rules",
  admin = false,
}) {
  const formData = new FormData();
  formData.append("file", file);
  if (title && title.trim()) formData.append("title", title.trim());
  if (student_id && student_id.trim()) formData.append("student_id", student_id.trim());
  if (scope) formData.append("scope", scope);
  if (category) formData.append("category", category);

  return apiRequest(`${API_BASE}/documents/scan-camera`, {
    method: "POST",
    body: formData,
    admin,
    student: !admin,
  });
}

function listDocuments({ student_id = null, scope = null } = {}) {
  const qs = buildQuery({ student_id, scope });
  const needsStudentAuth = scope === "student" || Boolean(student_id && String(student_id).trim());
  return apiRequest(`${API_BASE}/documents/list${qs}`, { student: needsStudentAuth });
}

function listStudentDocuments(student_id = null) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/documents/student${qs}`, { student: true });
}

function getDocumentDetail(doc_id, student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/documents/${encodeURIComponent(doc_id)}/detail${qs}`, {
    admin,
    student: !admin,
  });
}

function getDocumentFileUrl(doc_id, student_id = null) {
  const qs = buildQuery({ student_id });
  return `${API_BASE}/documents/${encodeURIComponent(doc_id)}/file${qs}`;
}

function updateDocumentTitle(doc_id, title, student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/documents/${encodeURIComponent(doc_id)}${qs}`, {
    method: "PATCH",
    body: { title },
    admin,
    student: !admin,
  });
}

function deleteDocument(doc_id, student_id = null, { admin = false } = {}) {
  const qs = buildQuery({ student_id });
  return apiRequest(`${API_BASE}/documents/${encodeURIComponent(doc_id)}${qs}`, {
    method: "DELETE",
    admin,
    student: !admin,
  });
}

function restoreSeedDocuments() {
  return apiRequest(`${API_BASE}/documents/restore-seed`, {
    method: "POST",
    admin: true,
  });
}

/* ==========================================================================
   Voice STT / TTS (/api/v1/voice/*)
   ========================================================================== */

function transcribeAudio(audioBlob, filename = "recording.webm", { admin = false } = {}) {
  const formData = new FormData();
  formData.append("audio", audioBlob, filename);
  const useAdmin = Boolean(admin) || (!getStudentToken() && Boolean(getAdminToken()));
  return apiRequest(`${API_BASE}/voice/transcribe`, {
    method: "POST",
    body: formData,
    admin: useAdmin,
    student: !useAdmin,
  });
}

function getVoiceConfig() {
  return apiRequest(`${API_BASE}/voice/config`);
}

  global.NTUApi = {
    ApiError,
    getAdminToken,
    setAdminToken,
    clearAdminToken,
    getStudentToken,
    setStudentToken,
    clearStudentToken,
    triggerBlobDownload,
    getApiStatus,
    getHealth,
    adminLogin,
    adminMe,
    adminLogout,
    studentAuthLogin,
    studentAuthMe,
    studentAuthLogout,
    sendChatMessage,
    streamChat,
    listSessions,
    getChatHistory,
    updateSession,
    softDeleteSession,
    restoreSession,
    permanentDeleteSession,
    clearAllSessions,
    emptyTrash,
    exportSessionWord,
    exportSessionsJson,
    importSessionsJson,
    getGpaConfig,
    getStudentMemory,
    clearStudentMemory,
    getProactiveNotifications,
    ackNotifications,
    updateGpaConfig,
    resetGpaConfig,
    getAdminStats,
    getAdminOverviewDetails,
    getAdminTraces,
    getAdminApprovals,
    decideAdminApproval,
    uploadDocument,
    scanCameraDocument,
    listDocuments,
    listStudentDocuments,
    getDocumentDetail,
    getDocumentFileUrl,
    updateDocumentTitle,
    deleteDocument,
    restoreSeedDocuments,
    transcribeAudio,
    getVoiceConfig,
  };
})(window);
