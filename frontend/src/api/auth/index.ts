import { ApiError, request } from "@/utils/request";
import type { AuthMeResponse, TokenOut } from "@/types/api";

export async function login(username: string, password: string): Promise<TokenOut> {
  const body = new URLSearchParams({ username, password });
  const res = await request<TokenOut>("/auth/token", { method: "POST", body });
  if (!res.data?.access_token) throw new ApiError(500, "登录响应缺少访问令牌");
  return res.data;
}

export async function getCurrentUser(): Promise<AuthMeResponse> {
  const res = await request<AuthMeResponse>("/auth/me");
  if (!res.data?.user) throw new ApiError(500, "获取当前用户信息失败");
  return res.data;
}
