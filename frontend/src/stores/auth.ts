import { computed, onScopeDispose, ref, watch } from "vue";
import { defineStore } from "pinia";

import { getCurrentUser } from "@/api/auth";
import { getStoredToken, SESSION_CHANGED_EVENT, setStoredToken } from "@/utils/request";
import type { JwtPayload, UserInfo } from "@/types/api";

function decodePayload(token: string | null): JwtPayload | null {
  if (!token) return null;
  try {
    const part = token.split(".")[1];
    if (!part) return null;
    const base64 = part.replace(/-/g, "+").replace(/_/g, "/");
    return JSON.parse(atob(base64.padEnd(Math.ceil(base64.length / 4) * 4, "="))) as JwtPayload;
  } catch {
    return null;
  }
}

const ROLE_LEVEL: Record<string, number> = {
  viewer: 1,
  uploader: 2,
  editor: 2,
  admin: 3,
};

export const useAuthStore = defineStore("auth", () => {
  const token = ref(getStoredToken());
  const user = ref<UserInfo | null>(null);
  const payload = computed(() => decodePayload(token.value));
  const now = ref(Date.now());
  let refreshPromise: Promise<UserInfo | null> | null = null;

  const isAuthenticated = computed(() => {
    const expiresAt = payload.value?.exp;
    return !!payload.value && typeof expiresAt === "number" && expiresAt * 1000 > now.value;
  });

  const userId = computed(() => user.value?.id ?? payload.value?.sub ?? "");
  const username = computed(() => user.value?.username ?? payload.value?.sub ?? "用户");
  const role = computed(() => user.value?.role ?? payload.value?.role ?? "viewer");
  const tenantId = computed(() => user.value?.tenant_id ?? null);
  const canUpload = computed(
    () => isAuthenticated.value && ["admin", "uploader"].includes(role.value),
  );
  const canDelete = computed(() => isAuthenticated.value && role.value === "admin");
  const roleLabel = computed(
    () => ({ admin: "管理员", uploader: "上传员", viewer: "查看者" })[role.value] ?? role.value,
  );

  function hasRole(minRole: "viewer" | "uploader" | "admin"): boolean {
    return (ROLE_LEVEL[role.value] ?? 0) >= (ROLE_LEVEL[minRole] ?? 0);
  }

  async function refreshFromAuthMe(): Promise<UserInfo | null> {
    if (!isAuthenticated.value) {
      user.value = null;
      return null;
    }
    if (refreshPromise) return refreshPromise;
    refreshPromise = getCurrentUser()
      .then((res) => {
        user.value = res.user;
        return res.user;
      })
      .catch(() => user.value)
      .finally(() => {
        refreshPromise = null;
      });
    return refreshPromise;
  }

  async function ensureAuthMe(): Promise<UserInfo | null> {
    if (user.value) return user.value;
    return refreshFromAuthMe();
  }

  const syncSession = () => {
    token.value = getStoredToken();
    now.value = Date.now();
    if (!token.value) user.value = null;
  };
  if (typeof window !== "undefined") {
    window.addEventListener(SESSION_CHANGED_EVENT, syncSession);
    window.addEventListener("storage", syncSession);
    window.addEventListener("focus", syncSession);
  }
  const timer =
    typeof window !== "undefined"
      ? window.setInterval(() => {
          now.value = Date.now();
        }, 1000)
      : 0;

  watch(
    isAuthenticated,
    (valid) => {
      if (!valid && token.value) logout();
    },
    { immediate: true },
  );

  onScopeDispose(() => {
    if (typeof window !== "undefined") {
      window.clearInterval(timer);
      window.removeEventListener(SESSION_CHANGED_EVENT, syncSession);
      window.removeEventListener("storage", syncSession);
      window.removeEventListener("focus", syncSession);
    }
  });

  function setToken(value: string) {
    token.value = value;
    setStoredToken(value);
  }

  function logout() {
    token.value = null;
    user.value = null;
    setStoredToken(null);
  }

  return {
    token,
    user,
    userId,
    username,
    role,
    tenantId,
    roleLabel,
    isAuthenticated,
    canUpload,
    canDelete,
    hasRole,
    refreshFromAuthMe,
    ensureAuthMe,
    setToken,
    logout,
  };
});
