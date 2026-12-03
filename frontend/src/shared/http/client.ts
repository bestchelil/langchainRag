import type { ApiResponse } from "@/shared/types/api";

const BASE_URL = "/api";
export const SESSION_CHANGED_EVENT = "rag-session-changed";

export class ApiError extends Error {
  status: number;
  code: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = status;
  }
}

export function getStoredToken(): string | null {
  return localStorage.getItem("rag_token");
}

export function setStoredToken(token: string | null) {
  if (token) localStorage.setItem("rag_token", token);
  else localStorage.removeItem("rag_token");
  window.dispatchEvent(new Event(SESSION_CHANGED_EVENT));
}

/** 后端错误统一走 ApiResponse 信封 {code,message,data}（见 backend/app/errors.py）：
 *  - HTTP 异常：message 为错误文本，data 为 null；
 *  - 422 校验失败：message 为通用文案「请求参数校验失败」，字段级明细在 data 数组。
 *  只展示位置和消息，不回显 input 等请求数据；同时兼容默认 FastAPI 的 {detail:...} 形态。 */
export function errorMessage(body: unknown, status: number): string {
  const fallback = `请求失败（HTTP ${status}）`;
  if (!body || typeof body !== "object") return fallback;
  const { detail, message, data } = body as { detail?: unknown; message?: unknown; data?: unknown };

  const fieldMessages = (list: unknown[]): string => {
    const messages = list.map((item: unknown) => {
      if (!item || typeof item !== "object") return "";
      const { loc, msg } = item as { loc?: unknown; msg?: unknown };
      const field = Array.isArray(loc) ? loc.filter((part) => part !== "body").join(".") : "";
      return typeof msg === "string" ? `${field ? `${field}：` : ""}${msg}` : "";
    }).filter(Boolean);
    return messages.join("；") || "请求参数无效，请检查后重试";
  };

  // 后端 422 的校验明细在 data 数组（优先，能给出字段级提示）
  if (Array.isArray(data)) return fieldMessages(data);
  // 兼容默认 FastAPI 的 422 detail 数组形态
  if (Array.isArray(detail)) return fieldMessages(detail);
  // 后端 HTTP 异常的错误文本在 message；默认 FastAPI 在 detail
  if (typeof message === "string") return message;
  if (typeof detail === "string") return detail;
  return fallback;
}

async function request<T>(path: string, options: RequestInit = {}): Promise<ApiResponse<T>> {
  const headers = new Headers(options.headers);
  const token = getStoredToken();
  if (token) headers.set("Authorization", `Bearer ${token}`);
  headers.set("Accept", "application/json");

  const timeoutSignal = AbortSignal.timeout(options.body instanceof FormData ? 300_000 : 120_000);
  const signal = options.signal ? AbortSignal.any([options.signal, timeoutSignal]) : timeoutSignal;
  let res: Response;
  try {
    res = await fetch(`${BASE_URL}${path}`, { ...options, headers, signal });
  } catch (err) {
    if (timeoutSignal.aborted) throw new ApiError(0, "请求等待超时；后台操作可能仍在继续，请刷新状态后再决定是否重试");
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, "网络连接失败，请检查网络后重试");
  }
  // 先清会话，避免错误响应 JSON 解析失败时仍保留失效身份。
  if (res.status === 401 && token && getStoredToken() === token) setStoredToken(null);
  let body: ApiResponse<T> | null = null;
  try { body = (await res.json()) as ApiResponse<T>; } catch { /* 下方统一处理非法响应 */ }
  if (!res.ok) throw new ApiError(res.status, errorMessage(body, res.status));
  if (!body || typeof body.code !== "number") throw new ApiError(res.status, "响应不是合法的 API 数据");
  if (body.code !== 0) throw new ApiError(body.code, errorMessage(body, body.code));
  return body;
}

export { request };
