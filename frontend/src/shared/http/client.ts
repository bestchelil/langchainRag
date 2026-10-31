import type { ApiResponse } from "@/shared/types/api";

const BASE_URL = "/api";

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
  if (token) {
    localStorage.setItem("rag_token", token);
  } else {
    localStorage.removeItem("rag_token");
  }
}

async function request<T>(
  path: string,
  options: RequestInit = {},
): Promise<ApiResponse<T>> {
  const headers = new Headers(options.headers);
  const token = getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  // FormData 交给浏览器自动设置 multipart boundary
  if (!(options.body instanceof FormData)) {
    headers.set("Accept", "application/json");
  }

  const res = await fetch(`${BASE_URL}${path}`, { ...options, headers });

  let body: ApiResponse<T> | null = null;
  try {
    body = (await res.json()) as ApiResponse<T>;
  } catch {
    body = null;
  }

  if (!res.ok) {
    // FastAPI 错误体为 {detail: "..."}，统一转成 ApiError
    const errBody = body as unknown as { detail?: string; message?: string };
    const message =
      errBody?.detail ?? errBody?.message ?? `请求失败（HTTP ${res.status}）`;
    throw new ApiError(res.status, message);
  }
  if (!body) {
    throw new ApiError(res.status, "响应不是合法的 JSON");
  }
  return body;
}

export { request };
