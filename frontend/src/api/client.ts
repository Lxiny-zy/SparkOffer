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

/**
 * Build an ApiError from a failed response, consuming its body once.
 *
 * Prefers the body's `request_id` over the header: they are the same value, but a
 * body survives proxies that strip unknown headers.
 */
export async function readApiError(res: Response, fallback?: string): Promise<ApiError> {
  let detail = fallback || `请求失败 (${res.status})`;
  let requestId = requestIdOf(res);
  try {
    const body = await res.json();
    if (typeof body?.request_id === "string" && body.request_id) requestId = body.request_id;
    if (typeof body?.detail === "string" && body.detail) {
      detail = body.detail;
    } else if (Array.isArray(body?.detail)) {
      // FastAPI validation errors arrive as a list of field problems.
      const first = body.detail[0];
      const loc = Array.isArray(first?.loc) ? first.loc.join(".") : "";
      detail = `参数校验失败${loc ? `：${loc}` : ""}${first?.msg ? ` — ${first.msg}` : ""}`;
    } else if (typeof body?.message === "string" && body.message) {
      detail = body.message;
    }
  } catch {
    // Non-JSON body (proxy error page, empty 502) — keep the fallback message.
  }
  return new ApiError(detail, res.status, requestId);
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
  let token: string | null = null;
  try {
    token = localStorage.getItem("token");
  } catch {
    // Authentication can still proceed in-memory when browser storage is
    // blocked (private mode, embedded webviews, or quota/security errors).
  }
  const headers: Record<string, string> = { ...extra };
  const activeToken = token || _memoryToken;
  if (activeToken) headers["Authorization"] = `Bearer ${activeToken}`;
  return headers;
}

export async function authFetch(url: string, options: RequestInit = {}): Promise<Response> {
  const headers = authHeaders(options.headers as Record<string, string>);
  const res = await fetch(url, { ...options, headers });
  if (res.status === 401) {
    // Fire session expired event instead of hard redirect
    // This allows the UI to show a re-login modal without losing page state
    _fireSessionExpired();
    throw new Error("Session expired");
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
    _fireSessionExpired();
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
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) {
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
