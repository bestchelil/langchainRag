/**
 * 依赖无关的轻量 Markdown 渲染器。
 *
 * 覆盖模型回答里最常见的结构：标题、粗体/斜体、行内代码、围栏代码块、
 * 无序/有序列表、引用、分隔线、GEM 表格、链接。策略是「先转义再套格式」，
 * 因此任何 HTML 都会被当作纯文本展示，不存在注入风险。
 */

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/** 仅放行 http/https/mailto/锚点/相对路径，拦截 javascript: 等危险协议。 */
const SAFE_URL = /^(https?:|mailto:|#|\/|\.{1,2}\/)/i;

/**
 * 行内格式化：输入必须是未转义的原文。先整体转义，再用占位符保护行内代码，
 * 依次套链接 → 粗体 → 斜体，最后还原代码。只支持 `**粗体**` 与 `*斜体*`，
 * 不使用 `_` 以免误伤 snake_case 标识符。
 */
function renderInline(raw: string): string {
  let text = escapeHtml(raw);
  const codeSpans: string[] = [];

  // 行内代码：先抽出并保护，避免内容被后续规则二次处理
  text = text.replace(/`([^`]+)`/g, (_m, code: string) => {
    const index = codeSpans.push(`<code>${code}</code>`) - 1;
    return `\u0000${index}\u0000`;
  });

  // 链接 [文字](地址)
  text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_m, label: string, url: string) => {
    if (!SAFE_URL.test(url)) return label;
    return `<a href="${url}" target="_blank" rel="noopener noreferrer">${label}</a>`;
  });

  // 粗体 / 斜体（在已转义文本上处理，标记符不受转义影响）
  text = text.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*]+?)\*/g, "<em>$1</em>");

  text = text.replace(/\u0000(\d+)\u0000/g, (_m, i: string) => codeSpans[Number(i)]);
  return text;
}

function parseTableRow(line: string): string[] {
  let text = line.trim();
  if (text.startsWith("|")) text = text.slice(1);
  if (text.endsWith("|")) text = text.slice(0, -1);
  return text.split("|").map((cell) => cell.trim());
}

/** 段落内换行保留为 <br>，贴合对话场景（模型按行书写时不会挤成一团）。 */
function paragraph(html: string): string {
  return `<p>${html.replace(/\n/g, "<br>")}</p>`;
}

export function renderMarkdown(src: string): string {
  if (!src) return "";
  const lines = src.replace(/\r\n?/g, "\n").split("\n");
  const out: string[] = [];
  let paragraphBuf: string[] = [];

  const flushParagraph = () => {
    if (paragraphBuf.length) {
      out.push(paragraph(renderInline(paragraphBuf.join("\n"))));
      paragraphBuf = [];
    }
  };

  let i = 0;
  while (i < lines.length) {
    const line = lines[i];
    const trimmed = line.trim();

    // 围栏代码块 ```lang ... ```
    const fence = line.match(/^\s*(```|~~~)(.*)$/);
    if (fence) {
      flushParagraph();
      const lang = fence[2].trim();
      const buf: string[] = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith(fence[1])) {
        buf.push(lines[i]);
        i += 1;
      }
      i += 1; // 跳过闭合围栏（缺失时也安全地结束）
      const code = escapeHtml(buf.join("\n"));
      const langAttr = lang ? ` class="language-${escapeHtml(lang)}"` : "";
      out.push(`<pre><code${langAttr}>${code}</code></pre>`);
      continue;
    }

    // 空行 → 段落结束
    if (!trimmed) {
      flushParagraph();
      i += 1;
      continue;
    }

    // 表格：当前行以 | 开头，且下一行是分隔行
    if (trimmed.startsWith("|") && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1].trim()) && lines[i + 1].trim().includes("-")) {
      flushParagraph();
      const header = parseTableRow(trimmed);
      i += 2; // 跳过分隔行
      const body: string[][] = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        body.push(parseTableRow(lines[i].trim()));
        i += 1;
      }
      const thead = `<tr>${header.map((c) => `<th>${renderInline(c)}</th>`).join("")}</tr>`;
      const tbody = body
        .map((row) => `<tr>${row.map((c) => `<td>${renderInline(c)}</td>`).join("")}</tr>`)
        .join("");
      out.push(`<table><thead>${thead}</thead>${tbody ? `<tbody>${tbody}</tbody>` : ""}</table>`);
      continue;
    }

    // 标题 # … ######
    const heading = line.match(/^\s*(#{1,6})\s+(.+?)\s*#*\s*$/);
    if (heading) {
      flushParagraph();
      const level = heading[1].length;
      out.push(`<h${level}>${renderInline(heading[2])}</h${level}>`);
      i += 1;
      continue;
    }

    // 分隔线
    if (/^\s*(-{3,}|\*{3,}|_{3,})\s*$/.test(line)) {
      flushParagraph();
      out.push("<hr>");
      i += 1;
      continue;
    }

    // 引用块
    if (/^\s*>\s?/.test(line)) {
      flushParagraph();
      const buf: string[] = [];
      while (i < lines.length && /^\s*>\s?/.test(lines[i])) {
        buf.push(lines[i].replace(/^\s*>\s?/, ""));
        i += 1;
      }
      out.push(paragraph(renderInline(buf.join("\n"))).replace("<p>", "<blockquote><p>").replace("</p>", "</p></blockquote>"));
      continue;
    }

    // 无序列表
    if (/^\s*[-*+]\s+/.test(line)) {
      flushParagraph();
      const buf: string[] = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        buf.push(`<li>${renderInline(lines[i].replace(/^\s*[-*+]\s+/, ""))}</li>`);
        i += 1;
      }
      out.push(`<ul>${buf.join("")}</ul>`);
      continue;
    }

    // 有序列表
    if (/^\s*\d+[.)]\s+/.test(line)) {
      flushParagraph();
      const buf: string[] = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) {
        buf.push(`<li>${renderInline(lines[i].replace(/^\s*\d+[.)]\s+/, ""))}</li>`);
        i += 1;
      }
      out.push(`<ol>${buf.join("")}</ol>`);
      continue;
    }

    // 普通段落行
    paragraphBuf.push(line);
    i += 1;
  }

  flushParagraph();
  return out.join("\n");
}
