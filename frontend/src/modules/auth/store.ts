import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { getStoredToken, setStoredToken } from "@/shared/http/client";
import type { JwtPayload } from "@/shared/types/api";

function decodePayload(token: string | null): JwtPayload | null {
  if (!token) return null;
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    // JWT 使用 base64url；浏览器 atob 需要普通 base64 并补齐 padding。
    const base64 = part.replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="))) as JwtPayload;
  } catch {
    return null;
  }
}

export const useAuthStore = defineStore("auth", () => {
  const token = ref(getStoredToken());
  const payload = computed(() => decodePayload(token.value));
  const username = computed(() => payload.value?.sub ?? "用户");
  const role = computed(() => payload.value?.role ?? "viewer");
  const isAuthenticated = computed(() => {
    const expiresAt = payload.value?.exp;
    return !!payload.value && (!expiresAt || expiresAt * 1000 > Date.now());
  });
  const canUpload = computed(() => ["admin", "uploader"].includes(role.value));
  const canDelete = computed(() => role.value === "admin");
  const roleLabel = computed(() => ({ admin: "管理员", uploader: "上传员", viewer: "查看者" })[role.value] ?? role.value);

  function setToken(value: string) {
    token.value = value;
    setStoredToken(value);
  }

  function logout() {
    token.value = null;
    setStoredToken(null);
  }

  return { token, username, role, roleLabel, isAuthenticated, canUpload, canDelete, setToken, logout };
});
