import { ApiError, request } from "@/shared/http/client";
import type { AskResponse } from "@/shared/types/api";

export interface AskPayload {
  question: string;
  topK?: number;
}

/** 发起一次 RAG 问答：检索 + 生成，返回答案与引用来源。 */
export async function askQuestion(payload: AskPayload): Promise<AskResponse> {
  const response = await request<AskResponse>("/ask", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ question: payload.question, top_k: payload.topK ?? 5 }),
  });
  if (!response.data) throw new ApiError(500, "问答响应缺少数据");
  return response.data;
}
