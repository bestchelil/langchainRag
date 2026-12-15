import DOMPurify from "dompurify";
import hljs from "highlight.js/lib/core";
import bash from "highlight.js/lib/languages/bash";
import css from "highlight.js/lib/languages/css";
import diff from "highlight.js/lib/languages/diff";
import go from "highlight.js/lib/languages/go";
import ini from "highlight.js/lib/languages/ini";
import java from "highlight.js/lib/languages/java";
import javascript from "highlight.js/lib/languages/javascript";
import json from "highlight.js/lib/languages/json";
import markdown from "highlight.js/lib/languages/markdown";
import python from "highlight.js/lib/languages/python";
import rust from "highlight.js/lib/languages/rust";
import sql from "highlight.js/lib/languages/sql";
import typescript from "highlight.js/lib/languages/typescript";
import xml from "highlight.js/lib/languages/xml";
import yaml from "highlight.js/lib/languages/yaml";
import { Marked, Renderer } from "marked";
import markedKatex from "marked-katex-extension";

// 按需注册主流技术文档语言，避免打包 190+ 冷门语法导致 Vite 构建耗时与体积膨胀。
hljs.registerLanguage("bash", bash);
hljs.registerLanguage("sh", bash);
hljs.registerLanguage("shell", bash);
hljs.registerLanguage("css", css);
hljs.registerLanguage("diff", diff);
hljs.registerLanguage("go", go);
hljs.registerLanguage("ini", ini);
hljs.registerLanguage("toml", ini);
hljs.registerLanguage("java", java);
hljs.registerLanguage("javascript", javascript);
hljs.registerLanguage("js", javascript);
hljs.registerLanguage("json", json);
hljs.registerLanguage("markdown", markdown);
hljs.registerLanguage("md", markdown);
hljs.registerLanguage("python", python);
hljs.registerLanguage("py", python);
hljs.registerLanguage("rust", rust);
hljs.registerLanguage("rs", rust);
hljs.registerLanguage("sql", sql);
hljs.registerLanguage("typescript", typescript);
hljs.registerLanguage("ts", typescript);
hljs.registerLanguage("xml", xml);
hljs.registerLanguage("html", xml);
hljs.registerLanguage("yaml", yaml);
hljs.registerLanguage("yml", yaml);

let markedInstance: Marked | null = null;

function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function getMarked(): Marked {
  if (markedInstance) return markedInstance;

  const renderer = new Renderer();
  renderer.code = ({ text, lang }) => {
    const language = (lang || "").trim().toLowerCase();
    if (language === "mermaid") {
      return `<div class="wk-mermaid-pending"><pre class="mermaid">${escapeHtml(text)}</pre></div>`;
    }
    let highlighted = "";
    if (language && hljs.getLanguage(language)) {
      try {
        highlighted = hljs.highlight(text, { language }).value;
      } catch {
        highlighted = "";
      }
    }
    if (!highlighted) {
      highlighted = escapeHtml(text);
    }
    return `<pre class="chat-code-block__pre"><code class="hljs language-${language || "text"}">${highlighted}</code></pre>`;
  };

  const instance = new Marked({
    gfm: true,
    breaks: true,
    renderer,
  });

  instance.use(
    markedKatex({
      throwOnError: false,
      nonStandard: true,
    }),
  );

  markedInstance = instance;
  return instance;
}

/** 渲染并清洗 Markdown（支持 GFM、代码块高亮、KaTeX 公式、Wiki [[slug]] 内链样式占位） */
export function renderMarkdown(raw: string): string {
  if (!raw || !raw.trim()) return "";
  const html = getMarked().parse(raw) as string;
  return DOMPurify.sanitize(html, {
    ADD_TAGS: ["math", "semantics", "mrow", "mi", "mo", "mn", "msup", "msub", "mfrac", "annotation"],
    ADD_ATTR: ["target", "rel", "class", "style", "aria-hidden"],
  });
}
