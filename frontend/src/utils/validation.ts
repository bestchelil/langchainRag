import type { DocumentCapabilities } from "@/types/api";

export function validateUploadFiles(
  files: Pick<File, "name" | "size">[],
  capabilities: DocumentCapabilities,
): string {
  if (!files.length) return "请先选择要上传的文件";
  if (files.length > capabilities.max_batch_files) {
    return `一次最多上传 ${capabilities.max_batch_files} 个文件`;
  }
  const invalid = files.find(
    (file) => !capabilities.allowed_extensions.includes(`.${file.name.split(".").pop()?.toLowerCase()}`),
  );
  if (invalid) return `仅支持 ${capabilities.allowed_extensions.join("、")} 格式`;
  const limit = capabilities.max_upload_size_bytes ?? capabilities.max_upload_size_mb * 1024 * 1024;
  const oversized = files.find((file) => file.size > limit);
  return oversized ? `「${oversized.name}」大小不能超过 ${capabilities.max_upload_size_mb} MiB` : "";
}
