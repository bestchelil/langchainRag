import type { DependenciesHealth } from "@/types/api";
import { ApiError } from "@/utils/request";

export async function fetchDependenciesHealth(): Promise<DependenciesHealth> {
  const token = typeof localStorage !== "undefined" ? localStorage.getItem("rag_token") : null;
  const res = await fetch("/health/dependencies", {
    headers: { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  let body: Record<string, unknown> | null = null;
  try {
    body = (await res.json()) as Record<string, unknown>;
  } catch {
    body = null;
  }
  if (!body || typeof body.checks !== "object" || body.checks === null) {
    const detail =
      typeof body?.detail === "string"
        ? body.detail
        : typeof body?.message === "string"
          ? body.message
          : `健康检查接口返回异常（HTTP ${res.status}）`;
    throw new ApiError(res.status, detail);
  }
  return body as unknown as DependenciesHealth;
}
