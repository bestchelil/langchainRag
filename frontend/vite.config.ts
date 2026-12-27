import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";

const USED_TDESIGN_ICONS = new Set([
  "AddIcon",
  "AddRectangleIcon",
  "ArrowTriangleDownFilledIcon",
  "ArrowTriangleUpFilledIcon",
  "BacktopIcon",
  "BrowseIcon",
  "BrowseOffIcon",
  "CalendarIcon",
  "CaretRightSmallIcon",
  "Check1Icon",
  "CheckCircleFilledIcon",
  "CheckCircleIcon",
  "CheckIcon",
  "ChevronDownIcon",
  "ChevronLeftDoubleIcon",
  "ChevronLeftIcon",
  "ChevronRightCircleIcon",
  "ChevronRightDoubleIcon",
  "ChevronRightIcon",
  "ChevronUpIcon",
  "CloseCircleFilledIcon",
  "CloseIcon",
  "CopyIcon",
  "DeleteIcon",
  "DownloadIcon",
  "Edit1Icon",
  "EllipsisIcon",
  "ErrorCircleFilledIcon",
  "ErrorCircleIcon",
  "ErrorIcon",
  "FileCopyIcon",
  "FileExcelIcon",
  "FileIcon",
  "FilePdfIcon",
  "FilePowerpointIcon",
  "FileWordIcon",
  "FilterIcon",
  "HelpCircleFilledIcon",
  "ImageErrorIcon",
  "ImageIcon",
  "InfoCircleFilledIcon",
  "MinusRectangleIcon",
  "MirrorIcon",
  "NoResultFilledIcon",
  "PageFirstIcon",
  "PageLastIcon",
  "RefreshIcon",
  "Remove1Icon",
  "RemoveIcon",
  "RotationIcon",
  "RoundIcon",
  "SearchIcon",
  "SettingIcon",
  "StarFilledIcon",
  "TimeFilledIcon",
  "TimeIcon",
  "TrafficEventsFilledIcon",
  "UploadIcon",
  "VideoIcon",
  "WifiNoFilledIcon",
  "ZoomInIcon",
  "ZoomOutIcon",
]);

const VIRTUAL_TDESIGN_SLIM = "\0virtual:tdesign-vue-next-slim";

function tdesignSlimPlugin(): Plugin {
  const esRoot = fileURLToPath(new URL("./node_modules/tdesign-vue-next/es", import.meta.url)).replace(
    /\\/g,
    "/",
  );
  return {
    name: "tdesign-slim-barrel",
    enforce: "pre",
    resolveId(source) {
      if (source === "tdesign-vue-next") {
        return VIRTUAL_TDESIGN_SLIM;
      }
      return null;
    },
    load(id) {
      if (id !== VIRTUAL_TDESIGN_SLIM) return null;
      // 仅按需注册应用实际使用的 25 个 TDesign 组件与 DialogPlugin/MessagePlugin，
      // 避免全量加载 tdesign-vue-next/es/index.mjs 及其内部 100+ 未使用组件与海量 lodash-es 散文件。
      return `
import Alert from "${esRoot}/alert/index.mjs";
import Button from "${esRoot}/button/index.mjs";
import { Checkbox, CheckboxGroup } from "${esRoot}/checkbox/index.mjs";
import ConfigProvider from "${esRoot}/config-provider/index.mjs";
import Dialog from "${esRoot}/dialog/index.mjs";
import { DialogPlugin } from "${esRoot}/dialog/plugin.mjs";
import Drawer from "${esRoot}/drawer/index.mjs";
import { Form, FormItem } from "${esRoot}/form/index.mjs";
import Icon from "${esRoot}/icon/index.mjs";
import Input from "${esRoot}/input/index.mjs";
import InputNumber from "${esRoot}/input-number/index.mjs";
import Loading from "${esRoot}/loading/index.mjs";
import { MessagePlugin } from "${esRoot}/message/plugin.mjs";
import Popup from "${esRoot}/popup/index.mjs";
import Progress from "${esRoot}/progress/index.mjs";
import { Radio, RadioButton, RadioGroup } from "${esRoot}/radio/index.mjs";
import { Option, Select } from "${esRoot}/select/index.mjs";
import Skeleton from "${esRoot}/skeleton/index.mjs";
import Slider from "${esRoot}/slider/index.mjs";
import Space from "${esRoot}/space/index.mjs";
import Switch from "${esRoot}/switch/index.mjs";
import { TabPanel, Tabs } from "${esRoot}/tabs/index.mjs";
import Tag from "${esRoot}/tag/index.mjs";
import Textarea from "${esRoot}/textarea/index.mjs";
import Tooltip from "${esRoot}/tooltip/index.mjs";

const plugins = [
  Alert,
  Button,
  Checkbox,
  CheckboxGroup,
  ConfigProvider,
  Dialog,
  DialogPlugin,
  Drawer,
  Form,
  FormItem,
  Icon,
  Input,
  InputNumber,
  Loading,
  MessagePlugin,
  Option,
  Popup,
  Progress,
  Radio,
  RadioButton,
  RadioGroup,
  Select,
  Skeleton,
  Slider,
  Space,
  Switch,
  TabPanel,
  Tabs,
  Tag,
  Textarea,
  Tooltip,
];

export {
  Alert,
  Button,
  Checkbox,
  CheckboxGroup,
  ConfigProvider,
  Dialog,
  DialogPlugin,
  Drawer,
  Form,
  FormItem,
  Icon,
  Input,
  InputNumber,
  Loading,
  MessagePlugin,
  Option,
  Popup,
  Progress,
  Radio,
  RadioButton,
  RadioGroup,
  Select,
  Skeleton,
  Slider,
  Space,
  Switch,
  TabPanel,
  Tabs,
  Tag,
  Textarea,
  Tooltip,
};

export default {
  install(app) {
    for (const p of plugins) {
      app.use(p);
    }
  },
};
`;
    },
  };
}

function tdesignIconsTreeshake(): Plugin {
  return {
    name: "tdesign-icons-treeshake",
    enforce: "pre",
    transform(code, id) {
      if (id.replace(/\\/g, "/").endsWith("/tdesign-icons-vue-next/esm/index.js")) {
        // tdesign-icons-vue-next 入口会导出 2300+ 个独立图标组件文件（7000+ 散文件），
        // 导致 Rollup 在 Windows 下解析图膨胀与耗时过长；仅保留实际被引用的 63 个符号及 SVG Sprite Icon。
        const filteredLines = code
          .split(/\r?\n/)
          .map((line) => {
            if (line.includes("./_chunks/dep-a1f8f5d1.js")) {
              return "const icons = {};";
            }
            const match = line.match(/^export\s+\{\s*default\s+as\s+(\w+)\s*\}\s+from\s+['"]\.\/components\//);
            if (match && !USED_TDESIGN_ICONS.has(match[1])) {
              return "";
            }
            return line;
          })
          .filter(Boolean);
        return { code: filteredLines.join("\n"), map: null };
      }
      return null;
    },
  };
}

export default defineConfig({
  plugins: [vue(), tdesignSlimPlugin(), tdesignIconsTreeshake()],
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  css: {
    preprocessorOptions: {
      less: {
        javascriptEnabled: true,
      },
    },
  },
  build: {
    chunkSizeWarningLimit: 900,
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (
            id.includes("node_modules/tdesign-vue-next") ||
            id.includes("node_modules/tdesign-icons-vue-next")
          ) {
            return "tdesign-vendor";
          }
          if (
            id.includes("node_modules/highlight.js") ||
            id.includes("node_modules/katex") ||
            id.includes("node_modules/marked") ||
            id.includes("node_modules/dompurify")
          ) {
            return "markdown-vendor";
          }
          if (
            id.includes("node_modules/vue") ||
            id.includes("node_modules/pinia") ||
            id.includes("node_modules/vue-router") ||
            id.includes("node_modules/vue-i18n") ||
            id.includes("node_modules/@vue/")
          ) {
            return "vue-vendor";
          }
          if (id.includes("node_modules")) {
            return "vendor";
          }
          return undefined;
        },
      },
    },
  },
  server: {
    proxy: {
      "/api": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/health": { target: "http://127.0.0.1:8000", changeOrigin: true },
      "/metrics": { target: "http://127.0.0.1:8000", changeOrigin: true },
    },
  },
});
