# -*- coding: utf-8 -*-
"""串行铺开 8 个 ready 文档的 figure 视觉描述：生成 → 入库 → 校验。

复用 LVGL V1.5 已验证的流程：
  build_vision_enrichment.py --include-missing → enrichment_vision_<name>.json
  ingest_structured_pdf --enrichment ... --write --replace

每个文档独立原子写 enrichment，续跑可跳过已生成；ingest 的 --replace 会
替换该文档 live 索引（canonical + ai_description 子块）。
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
PDF_DIR = Path("D:/Desktop/【正点原子】DNESP32S3开发板")

# (name, pdf 文件名, bundle 相对路径)
# hardware / arduino / idf 已完成并入库，这里只处理剩余 5 个文档。
DOCS = [
    ("micropython", "DNESP32S3使用指南-Micropython版_V1.1.pdf", "pdf_analysis/acceptance/multi/micropython"),
    ("readme", "DNESP32S3开发板使用前必看说明(IDF版)_V1.0.pdf", "pdf_analysis/acceptance/multi/readme"),
    ("ide", "Espressif_IDE使用说明_V1.0.pdf", "pdf_analysis/acceptance/multi/ide"),
    ("freertos", "FreeRTOS开发指南_V1.10.pdf", "pdf_analysis/acceptance/multi/freertos"),
    ("tutorial", "LVGL开发指南-ESP32S3 LVGL移植教程.pdf", "pdf_analysis/acceptance/bundle"),
]

env = dict(os.environ)
env["PYTHONIOENCODING"] = "utf-8"


def run(args, **kw):
    print("  $ " + " ".join(str(a) for a in args), flush=True)
    subprocess.run(args, cwd=ROOT, env=env, check=True, **kw)


def main():
    for name, pdf, bundle in DOCS:
        enrich = ROOT / "pdf_analysis/acceptance" / f"enrichment_vision_{name}.json"
        pdf_path = PDF_DIR / pdf
        bundle_path = ROOT / bundle
        print(f"===== [{name}] 生成视觉描述 =====", flush=True)
        run([str(PY), "pdf_analysis/scripts/build_vision_enrichment.py",
             "--pdf", str(pdf_path), "--bundle", str(bundle_path),
             "--out", str(enrich), "--include-missing", "--delay", "0.5"])
        print(f"===== [{name}] 入库 =====", flush=True)
        run([str(PY), "-m", "backend.scripts.ingest_structured_pdf",
             "--pdf", str(pdf_path), "--bundle", str(bundle_path),
             "--enrichment", str(enrich), "--write", "--replace"])
        print(f"===== [{name}] 完成 =====", flush=True)
    print("ALL DONE", flush=True)


if __name__ == "__main__":
    sys.exit(main())
