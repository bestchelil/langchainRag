import { ref } from "vue";
import { defineStore } from "pinia";

export interface ToastOptions {
  /** 错误类型用红色背景 */
  kind?: "success" | "error";
  /** 自动关闭毫秒数，默认 3500 */
  duration?: number;
}

export interface ToastItem {
  id: number;
  message: string;
  kind: "success" | "error";
}

let nextId = 1;

/** 全局 Toast 队列（跨模块复用，替代各页面自制 toast） */
export const useToastStore = defineStore("toast", () => {
  const toasts = ref<ToastItem[]>([]);
  const timers = new Map<number, ReturnType<typeof setTimeout>>();

  function show(message: string, options: ToastOptions = {}) {
    const id = nextId++;
    const kind = options.kind ?? "success";
    const duration = options.duration ?? 3500;
    toasts.value.push({ id, message, kind });
    timers.set(
      id,
      setTimeout(() => dismiss(id), duration),
    );
    return id;
  }

  function dismiss(id: number) {
    const timer = timers.get(id);
    if (timer) {
      clearTimeout(timer);
      timers.delete(id);
    }
    toasts.value = toasts.value.filter((t: ToastItem) => t.id !== id);
  }

  function success(message: string, options?: ToastOptions) {
    return show(message, { ...options, kind: "success" });
  }

  function error(message: string, options?: ToastOptions) {
    return show(message, {
      ...options,
      kind: "error",
      duration: options?.duration ?? 5000,
    });
  }

  return { toasts, show, dismiss, success, error };
});
