export const API_BASE: string = "/api";

/** Response header the backend stamps on every response (see utils/request_middleware.py). */
export const REQUEST_ID_HEADER = "X-Request-Id";

/**
 * An API failure that carries the backend's correlation id.
 *
 * `message` deliberately embeds the id, because the app surfaces errors through
 * dozens of existing `toast.error(err.message)` call sites — putting the id in the
 * message means every one of them gains a lookup handle with no change at the
 * call site. `requestId` stays separately available for UI that wants to render
 * it as its own copyable element.
 */
export class ApiError extends Error {
  readonly status: number;
  readonly requestId: string;
  /** The raw `detail` from the backend, without the appended id. */
  readonly detail: string;

  constructor(detail: string, status: number, requestId: string) {
    super(requestId ? `${detail}（诊断号 ${requestId}）` : detail);
    this.name = "ApiError";
    this.status = status;
    this.requestId = requestId;
    this.detail = detail;
  }
}

export function requestIdOf(res: Response): string {
  return res.headers.get(REQUEST_ID_HEADER) || "";
}

/** Pull a request id off anything thrown, for UI that renders it explicitly. */
export function errorRequestId(err: unknown): string {
  if (err instanceof ApiError) return err.requestId;
  const candidate = (err as { requestId?: unknown } | null)?.requestId;
  return typeof candidate === "string" ? candidate : "";
}

const EXACT_ERROR_MAP: Record<string, string> = {
  "Internal server error": "服务器内部错误，请稍后重试",
  "Internal Server Error": "服务器内部错误，请稍后重试",
  "Invalid email or password": "邮箱或密码错误",
  "Invalid invite code": "邀请码无效",
  "Registration is disabled": "当前未开放注册",
  "Invalid email format": "邮箱格式不正确",
  "Email already registered": "该邮箱已注册",
  "Email already in use": "该邮箱已被使用",
  "Too many failed attempts, try again later": "失败尝试次数过多，请稍后再试",
  "Too many registration attempts, try again later": "注册尝试次数过多，请稍后再试",
  "Too many password verification attempts, try again later": "密码验证尝试次数过多，请稍后再试",
  "Current password is required to change email": "修改邮箱需要输入当前密码",
  "Current password is incorrect": "当前密码不正确",
  "Owner email is fixed by DEFAULT_EMAIL in .env; change it there": "管理员邮箱由服务端环境变量 DEFAULT_EMAIL 固定，请在服务端配置中修改",
  "User not found": "用户不存在",
  "Owner only": "仅站点管理员可执行此操作",
  "Access denied.": "无权访问该资源",
  "Access denied": "无权访问该资源",
  "Invalid token": "登录凭证无效，请重新登录",
  "Invalid or expired token": "登录凭证无效或已过期，请重新登录",
  "Authentication service unavailable": "认证服务暂时不可用，请稍后重试",
  "Only PDF files are supported.": "仅支持上传 PDF 格式文件",
  "The uploaded file is not a valid PDF.": "上传的文件不是有效的 PDF 文件",
  "Algorithm session not found.": "算法会话不存在或已过期，请重新解题",
  "Algorithm card not found.": "算法收藏卡片不存在",
  "Favorite not found.": "收藏记录不存在",
  "Session not found. It may have expired.": "会话不存在或已过期",
  "Session not found.": "会话不存在",
  "Action not found": "执行动作不存在",
  "Job not found": "任务不存在",
  "Task not found": "后台任务不存在",
  "Unsupported training mode": "不支持的训练模式",
  "Streaming is only supported for topic_drill mode.": "流式出题仅支持专项训练模式",
  "A message is required.": "请输入回答内容",
  "A different interview turn is pending.": "当前有另一轮回答正在处理中，请稍候",
  "Evaluation is already in progress for this session.": "该会话正在生成评估报告，请勿重复提交",
  "Interview not yet reviewed.": "该场训练尚未完成评估，无法查看复盘",
  "Interview not yet reviewed": "该场训练尚未完成评估，无法查看复盘",
  "No topics configured": "尚未配置训练领域",
  "Invalid enabled channel configuration": "已启用渠道的配置不完整",
  "Embedding rebuild queue is full; index was not invalidated.": "向量索引重建队列已满，原索引已保留，请稍后重试",
  "Embedding rebuild queue is full; affected indexes were not invalidated.": "向量索引重建队列已满，原索引已保留，请稍后重试",
  "File is too large for inline reading": "文件过大，暂不支持在线预览",
  "File is not valid UTF-8": "文件不是有效的 UTF-8 编码",
  "High-frequency file is not valid UTF-8": "高频题库文件不是有效的 UTF-8 编码",
  "Unable to read file": "无法读取文件内容",
  "Unable to read high-frequency file": "无法读取高频题库文件",
  "Unable to stat file": "无法读取文件状态",
  "File exceeds maximum downloadable size": "文件大小超过可下载上限",
  "File exceeds maximum previewable size": "文件大小超过可预览上限",
  "High-frequency file is too large for inline reading": "高频题库文件过大，暂不支持在线直读",
  "High-frequency file exceeds maximum previewable size": "高频题库文件过大，暂不支持在线预览",
  "File changed since it was loaded; reload before saving.": "文件已被其他页面修改，请刷新后再保存",
  "File changed since it was loaded; reload before deleting.": "文件已被其他页面修改，请刷新后再删除",
  "High-frequency file changed; reload before saving.": "高频题库已被其他页面修改，请刷新后再保存",
  "Source changed; follow-up rebuild queued": "源文件已变化，已排队补建索引",
  "Follow-up enqueue cancelled": "后续重建任务已取消",
  "Follow-up enqueue failed": "后续重建任务入队失败",
  "filename must be a string": "文件名必须为字符串",
  "content must be a string": "文档内容必须为字符串",
  "request body must be an object": "请求体格式不正确",
  "dependencies not ready": "后端依赖尚未就绪，请稍后重试",
  "Stored API key cannot be tested against a changed API base or proxy; enter the key again.": "已修改 API Base URL 或代理地址，无法使用已保存的脱敏密钥测试，请重新输入 API Key",
};

const PATTERN_ERROR_MAP: [RegExp, (...matches: string[]) => string][] = [
  [/^PDF exceeds (\d+)MB\.?$/i, (_, mb) => `PDF 文件大小超过 ${mb}MB 限制`],
  [/^Combined upload size exceeds (\d+)MB\.?$/i, (_, mb) => `单次上传总大小超过 ${mb}MB 限制`],
  [/^Index (?:full|incremental) rebuild for .+ already queued.*$/i, () => "该领域索引重建任务已在队列中"],
  [/^Index (?:full|incremental) rebuild for .+ submitted.*$/i, () => "已提交索引重建任务"],
  [/^Password must be at least (\d+) characters\.?$/i, (_, n) => `密码长度至少需要 ${n} 个字符`],
  [/^Password must be at most (\d+) UTF-8 bytes\.?$/i, (_, n) => `密码长度不能超过 ${n} 字节`],
  [/^Unknown topic:\s*(.+)$/i, (_, topic) => `未知的知识领域：${topic}`],
  [/^Invalid topic\./i, () => "无效的训练领域"],
  [/^Unsupported mode for this endpoint:\s*(.+)$/i, (_, m) => `当前接口不支持该训练模式：${m}`],
  [/^File not found:\s*(.+)$/i, (_, f) => `文件不存在：${f}`],
  [/^File already exists:\s*(.+)$/i, (_, f) => `文件已存在：${f}`],
  [/^Invalid filename:\s*(.+)$/i, (_, f) => `文件名不合法：${f}`],
  [/^Filename must end with one of\s*(.+)$/i, (_, exts) => `文件名后缀必须为：${exts}`],
  [/^Upload at most (\d+) files per request$/i, (_, n) => `单次最多上传 ${n} 个文件`],
  [/^All embedding channels must use the same model\. Found:\s*(.+)$/i, (_, m) => `所有 Embedding 渠道必须使用同一模型（当前：${m}）`],
  [/^Unknown channel section:\s*(.+)$/i, (_, s) => `未知的渠道分组：${s}`],
  [/^(.+): api_base is required when enabled$/i, (_, label) => `${label}：启用时必须填写 API Base URL`],
  [/^(.+): at least one API key is required when enabled$/i, (_, label) => `${label}：启用时至少需要填写一个 API Key`],
  [/^(.+): model is required when enabled$/i, (_, label) => `${label}：启用时必须填写模型名称`],
  [/^(.+): api_model is required for an enabled API channel$/i, (_, label) => `${label}：启用 API 渠道时必须填写模型名称`],
  [/^(.+): api_base or an API key is required for an enabled API channel$/i, (_, label) => `${label}：启用 API 渠道时必须填写 API Base URL 或 API Key`],
  [/^(.+): local_model or local_path is required for an enabled local channel$/i, (_, label) => `${label}：启用本地渠道时必须填写本地模型名或路径`],
  [/^(.+): backend must be 'api' or 'local'$/i, (_, label) => `${label}：后端类型必须为 api 或 local`],
];

function translateBackendError(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return trimmed;
  if (EXACT_ERROR_MAP[trimmed]) return EXACT_ERROR_MAP[trimmed];
  for (const [pattern, formatter] of PATTERN_ERROR_MAP) {
    const match = trimmed.match(pattern);
    if (match) return formatter(...match);
  }
  return trimmed;
}

function statusFallbackMessage(status: number, fallback?: string): string {
  if (status === 413) return "上传内容超过网关大小限制";
  if (status === 502 || status === 503 || status === 504) return "服务暂时不可用，请稍后重试";
  if (status === 429) return "请求过于频繁，请稍后再试";
  if (status === 403) return "没有权限执行此操作";
  if (status === 404) return fallback || "请求的资源不存在";
  if (status >= 500) return fallback || "服务器内部错误，请稍后重试";
  return fallback || `请求失败 (${status})`;
}

/**
 * Build an ApiError from a failed response, consuming its body once.
 *
 * Prefers the body's `request_id` over the header: they are the same value, but a
 * body survives proxies that strip unknown headers.
 */
export async function readApiError(res: Response, fallback?: string): Promise<ApiError> {
  let detail = statusFallbackMessage(res.status, fallback);
  let requestId = requestIdOf(res);
  try {
    const rawText = await res.text();
    const trimmed = rawText.trim();
    if (trimmed) {
      if (/^(<!doctype\b|<html\b)/i.test(trimmed)) {
        detail = statusFallbackMessage(res.status, fallback);
      } else {
        try {
          const body = JSON.parse(trimmed);
          if (typeof body?.request_id === "string" && body.request_id) requestId = body.request_id;
          if (typeof body?.detail === "string" && body.detail) {
            detail = translateBackendError(body.detail);
          } else if (Array.isArray(body?.detail)) {
            // FastAPI validation errors arrive as a list of field problems.
            const first = body.detail[0];
            const loc = Array.isArray(first?.loc) ? first.loc.join(".") : "";
            const msg = typeof first?.msg === "string" ? translateBackendError(first.msg) : "";
            detail = `参数校验失败${loc ? `：${loc}` : ""}${msg ? ` — ${msg}` : ""}`;
          } else if (body?.detail && typeof body.detail === "object") {
            const detailObj = body.detail as Record<string, unknown>;
            if (typeof detailObj.request_id === "string" && detailObj.request_id && !requestId) {
              requestId = detailObj.request_id;
            }
            const msg = typeof detailObj.message === "string" && detailObj.message
              ? translateBackendError(detailObj.message)
              : "";
            const errs = Array.isArray(detailObj.errors)
              ? detailObj.errors
                  .filter((item): item is string => typeof item === "string" && item.trim().length > 0)
                  .map((item) => translateBackendError(item))
              : [];
            if (msg && errs.length > 0) detail = `${msg}：${errs.join("；")}`;
            else if (msg) detail = msg;
            else if (errs.length > 0) detail = errs.join("；");
          } else if (typeof body?.message === "string" && body.message) {
            detail = translateBackendError(body.message);
          } else if (typeof body?.error === "string" && body.error) {
            detail = translateBackendError(body.error);
          }
        } catch {
          // Non-JSON plain text body (avoid dumping arbitrary HTML markup).
          if (!/^<\w+/i.test(trimmed)) {
            detail = translateBackendError(trimmed.slice(0, 300));
          }
        }
      }
    }
  } catch {
    // Body unreadable — keep status fallback message.
  }
  return new ApiError(detail, res.status, requestId);
}

/** Keep the auth-expiry message stable while retaining the response correlation id. */
export async function readUnauthorizedError(res: Response, message = "Session expired"): Promise<ApiError> {
  const parsed = await readApiError(res, message);
  return new ApiError(message, 401, parsed.requestId);
}

// Session expired event — components can listen to this to show re-login UI
type SessionExpiredListener = () => void;
const _sessionExpiredListeners: SessionExpiredListener[] = [];
let _sessionExpiredFired = false;
// Keep auth usable when a browser blocks localStorage (private mode or an
// embedded webview). AuthContext updates this value whenever the session changes.
let _memoryToken: string | null = null;

export function setMemoryAuthToken(token: string | null) {
  _memoryToken = token;
}

export function hasMemoryAuthToken(): boolean {
  return Boolean(_memoryToken);
}

export function onSessionExpired(listener: SessionExpiredListener) {
  _sessionExpiredListeners.push(listener);
  return () => {
    const idx = _sessionExpiredListeners.indexOf(listener);
    if (idx >= 0) _sessionExpiredListeners.splice(idx, 1);
  };
}

function _fireSessionExpired() {
  if (_sessionExpiredFired) return; // Only fire once per session
  _sessionExpiredFired = true;
  _sessionExpiredListeners.forEach((fn) => fn());
}

export function resetSessionExpired() {
  _sessionExpiredFired = false;
}

export function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  const headers: Record<string, string> = { ...extra };
  // AuthProvider owns this tab's identity. Reading shared storage here could
  // send an old editor's contents with another tab's newly signed-in account.
  if (_memoryToken) headers["Authorization"] = `Bearer ${_memoryToken}`;
  return headers;
}

export async function authFetch(url: string, options: RequestInit = {}): Promise<Response> {
  const sentToken = _memoryToken;
  const headers = authHeaders(options.headers as Record<string, string>);
  const res = await fetch(url, { ...options, headers });
  if (res.status === 401) {
    // Fire session expired event instead of hard redirect
    // This allows the UI to show a re-login modal without losing page state
    if (Boolean(sentToken) && _memoryToken === sentToken) {
      _fireSessionExpired();
    }
    throw await readUnauthorizedError(res);
  }
  if (res.status >= 500) {
    // ApiError rather than a bare Error: a 5xx is precisely the case worth looking
    // up in /api/diagnostics/errors, and the id has to reach the user to do that.
    throw await readApiError(res, `后端暂时不可用 (${res.status})`);
  }
  return res;
}

/**
 * Handle a 401 on a streaming response by firing the session-expired event
 * (shows the re-login modal without losing page state). Returns true if the
 * caller should stop (it was a 401), false otherwise. Use this instead of a
 * hard window.location redirect in hand-rolled stream readers.
 */
export function handleStreamUnauthorized(res: Response): boolean {
  if (res.status === 401) {
    if (_memoryToken) _fireSessionExpired();
    return true;
  }
  return false;
}

/**
 * Parse an SSE response body into an async stream of `data:` JSON events.
 * Shared transport primitive for every streaming consumer — yields each parsed
 * event object. Malformed frames are skipped; an empty trailing chunk never throws.
 */
export async function* iterSSEFrames(res: Response): AsyncGenerator<any> {
  const reader = res.body!.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) {
        buffer += decoder.decode();
        for (const rawLine of buffer.split("\n")) {
          const line = rawLine.replace(/\r$/, "");
          if (!line.startsWith("data: ")) continue;
          try {
            yield JSON.parse(line.slice(6));
          } catch {
            // skip malformed SSE frame
          }
        }
        break;
      }
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const rawLine of lines) {
        const line = rawLine.replace(/\r$/, "");
        if (!line.startsWith("data: ")) continue;
        try {
          yield JSON.parse(line.slice(6));
        } catch {
          // skip malformed SSE frame
        }
      }
    }
  } finally {
    // A consumer that `break`s out of the for-await loop (e.g. on a `done` event)
    // triggers the generator's .return(), running this finally. Cancel the reader
    // so the underlying fetch connection is released immediately instead of
    // lingering until the server closes it (the backend keeps it alive with 30s
    // heartbeats), which otherwise accumulates dangling connections.
    reader.cancel().catch(() => {});
  }
}
