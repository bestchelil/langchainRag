import { ApiError, request } from "@/utils/request";
import type { AskResponse } from "@/types/api";

export async function askQuestion(payload: { question: string; top_k?: number }): Promise<AskResponse> {
  const res = await request<AskResponse>("/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  if (!res.data) throw new ApiError(500, "问答响应缺少数据");
  return res.data;
}
