import { createI18n } from "vue-i18n";
import zhCN from "./locales/zh-CN";
import enUS from "./locales/en-US";

export type SupportedLocale = "zh-CN" | "en-US";

const LOCALE_STORAGE_KEY = "WeKnora_locale";

export function getSavedLocale(): SupportedLocale {
  if (typeof localStorage === "undefined") return "zh-CN";
  const saved = localStorage.getItem(LOCALE_STORAGE_KEY);
  return saved === "en-US" ? "en-US" : "zh-CN";
}

export function saveLocale(locale: SupportedLocale): void {
  if (typeof localStorage !== "undefined") {
    localStorage.setItem(LOCALE_STORAGE_KEY, locale);
  }
}

const i18n = createI18n({
  legacy: false,
  locale: getSavedLocale(),
  fallbackLocale: "zh-CN",
  messages: {
    "zh-CN": zhCN,
    "en-US": enUS,
  },
});

export default i18n;
