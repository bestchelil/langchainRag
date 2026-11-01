import { ApiError, request } from "@/shared/http/client";
import type { TokenOut } from "@/shared/types/api";

/** OAuth2 密码模式使用表单而非 JSON。 */
export async function login(username: string, password: string): Promise<TokenOut> {
  const body = new URLSearchParams({ username, password });
  const response = await request<TokenOut>("/auth/token", { method: "POST", body });
  if (!response.data) throw new ApiError(500, "登录响应缺少访问令牌");
  return response.data;
}
