import axios, { AxiosError, type AxiosRequestConfig } from "axios";

export interface ApiResponse<T = unknown> {
  code: number;
  message: string;
  data: T | null;
}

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
  if (typeof localStorage === "undefined") return null;
  return localStorage.getItem("rag_token");
}

export function setStoredToken(token: string | null): void {
  if (typeof localStorage !== "undefined") {
    if (token) localStorage.setItem("rag_token", token);
    else localStorage.removeItem("rag_token");
  }
  if (typeof window !== "undefined") {
    window.dispatchEvent(new Event(SESSION_CHANGED_EVENT));
  }
}

export function errorMessage(body: unknown, status: number): string {
  const fallback = `请求失败（HTTP ${status}）`;
  if (!body || typeof body !== "object") return fallback;
  const { detail, message, data } = body as { detail?: unknown; message?: unknown; data?: unknown };

  const fieldMessages = (list: unknown[]): string => {
    const messages = list
      .map((item: unknown) => {
        if (!item || typeof item !== "object") return "";
        const { loc, msg } = item as { loc?: unknown; msg?: unknown };
        const field = Array.isArray(loc) ? loc.filter((part) => part !== "body").join(".") : "";
        return typeof msg === "string" ? `${field ? `${field}：` : ""}${msg}` : "";
      })
      .filter(Boolean);
    return messages.join("；") || "请求参数无效，请检查后重试";
  };

  if (Array.isArray(data)) return fieldMessages(data);
  if (Array.isArray(detail)) return fieldMessages(detail);
  if (typeof message === "string" && message) return message;
  if (typeof detail === "string" && detail) return detail;
  return fallback;
}

export const httpClient = axios.create({
  baseURL: BASE_URL,
  timeout: 120_000,
  headers: { Accept: "application/json" },
});

httpClient.interceptors.request.use((config) => {
  const token = getStoredToken();
  if (token) {
    config.headers.set("Authorization", `Bearer ${token}`);
  }
  if (typeof localStorage !== "undefined") {
    const locale = localStorage.getItem("WeKnora_locale") || "zh-CN";
    config.headers.set("Accept-Language", locale);
  }
  return config;
});

function toApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  if (err instanceof AxiosError) {
    if (err.code === "ECONNABORTED") {
      return new ApiError(0, "请求等待超时；后台操作可能仍在继续，请刷新状态后再决定是否重试");
    }
    if (!err.response) {
      return new ApiError(0, "网络连接失败，请检查网络后重试");
    }
    const status = err.response.status;
    if (status === 401) {
      const token = getStoredToken();
      if (token) setStoredToken(null);
    }
    return new ApiError(status, errorMessage(err.response.data, status));
  }
  return new ApiError(0, err instanceof Error ? err.message : "请求失败");
}

/** 兼容旧版 ApiResponse 信封请求（/api/auth, /api/documents, /api/chunks, /api/ask） */
export async function request<T>(path: string, options: RequestInit = {}): Promise<ApiResponse<T>> {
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
    if (timeoutSignal.aborted) {
      throw new ApiError(0, "请求等待超时；后台操作可能仍在继续，请刷新状态后再决定是否重试");
    }
    if (err instanceof DOMException && err.name === "AbortError") throw err;
    throw new ApiError(0, "网络连接失败，请检查网络后重试");
  }
  if (res.status === 401 && token && getStoredToken() === token) setStoredToken(null);
  let body: ApiResponse<T> | null = null;
  try {
    body = (await res.json()) as ApiResponse<T>;
  } catch {
    /* handled below */
  }
  if (!res.ok) throw new ApiError(res.status, errorMessage(body, res.status));
  if (!body || typeof body.code !== "number") {
    throw new ApiError(res.status, "响应不是合法的 API 数据");
  }
  if (body.code !== 0) throw new ApiError(body.code, errorMessage(body, body.code));
  return body;
}

/** 裸 JSON 请求（WeKnora 对齐路由：/knowledge-bases, /wiki, /graph, /connectors, /chat, /mcp, /channels） */
export async function apiGet<T>(url: string, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.get<T>(url, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

export async function apiPost<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.post<T>(url, data, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

export async function apiPut<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.put<T>(url, data, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

export async function apiPatch<T>(url: string, data?: unknown, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.patch<T>(url, data, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

export async function apiDelete<T = void>(url: string, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.delete<T>(url, config);
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}

export async function apiUpload<T>(url: string, formData: FormData, config?: AxiosRequestConfig): Promise<T> {
  try {
    const res = await httpClient.post<T>(url, formData, {
      timeout: 300_000,
      ...config,
    });
    return res.data;
  } catch (err) {
    throw toApiError(err);
  }
}
