import type { DependenciesHealth } from "@/types/api";

export async function fetchDependenciesHealth(): Promise<DependenciesHealth> {
  const token = typeof localStorage !== "undefined" ? localStorage.getItem("rag_token") : null;
  const res = await fetch("/health/dependencies", {
    headers: { Accept: "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}) },
  });
  return (await res.json()) as DependenciesHealth;
}
