const SVG_SCRIPT_CLASS = "t-svg-js-stylesheet--unique-class";
const ICONFONT_LINK_CLASS = "t-iconfont-stylesheet--unique-class";
const BLOCKED_ICON_VERSIONS = [
  "0.4.0",
  "0.4.1",
  "0.4.2",
  "0.4.3",
  "0.4.4",
  "0.4.5",
  "0.4.6",
  "0.4.7",
  "0.4.8",
  "0.4.9",
  "0.4.10",
  "0.4.11",
  "0.4.12",
];

let installed = false;

export function installTDesignIconOfflineGuard(): void {
  if (installed || typeof document === "undefined") return;
  installed = true;

  const body = document.body;
  if (!body) {
    document.addEventListener("DOMContentLoaded", () => installTDesignIconOfflineGuard(), {
      once: true,
    });
    installed = false;
    return;
  }

  for (const version of BLOCKED_ICON_VERSIONS) {
    const src = `https://tdesign.gtimg.com/icon/${version}/fonts/index.js`;
    if (!document.querySelector(`script.${SVG_SCRIPT_CLASS}[src="${src}"]`)) {
      const stub = document.createElement("script");
      stub.setAttribute("class", SVG_SCRIPT_CLASS);
      stub.setAttribute("src", src);
      stub.setAttribute("type", "text/no-load");
      body.appendChild(stub);
    }
    const href = `https://tdesign.gtimg.com/icon/${version}/fonts/index.css`;
    if (!document.querySelector(`link.${ICONFONT_LINK_CLASS}[href="${href}"]`)) {
      const stub = document.createElement("link");
      stub.setAttribute("class", ICONFONT_LINK_CLASS);
      stub.setAttribute("href", href);
      stub.setAttribute("rel", "preload-blocked");
      document.head.appendChild(stub);
    }
  }
}
