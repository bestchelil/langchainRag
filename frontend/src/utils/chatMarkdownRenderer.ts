import DOMPurify from "dompurify";
import hljs from "highlight.js";
import { Marked, Renderer } from "marked";
import markedKatex from "marked-katex-extension";

let markedInstance: Marked | null = null;

function getMarked(): Marked {
  if (markedInstance) return markedInstance;

  const renderer = new Renderer();
  renderer.code = ({ text, lang }) => {
    const language = (lang || "").trim().toLowerCase();
    if (language === "mermaid") {
      const escaped = text
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
      return `<div class="wk-mermaid-pending"><pre class="mermaid">${escaped}</pre></div>`;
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
      try {
        highlighted = hljs.highlightAuto(text).value;
      } catch {
        highlighted = text
          .replace(/&/g, "&amp;")
          .replace(/</g, "&lt;")
          .replace(/>/g, "&gt;");
      }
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
