"""全链路端到端冒烟验收脚本（针对运行中的 API / Docker Compose 环境）。

用法：
  python -m backend.scripts.smoke_e2e --base-url http://127.0.0.1:8000 \\
      --username admin --password secret [--skip-chat]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Sequence
from typing import Any


def _request_json(
    base_url: str,
    method: str,
    path: str,
    *,
    token: str | None = None,
    payload: dict[str, Any] | None = None,
    form: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[int, Any]:
    url = base_url.rstrip("/") + path
    headers: dict[str, str] = {}
    data: bytes | None = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
        try:
            return resp.status, json.loads(raw) if raw else None
        except json.JSONDecodeError:
            return resp.status, raw


def _upload_multipart(
    base_url: str,
    path: str,
    *,
    token: str,
    filename: str,
    content: bytes,
    timeout: float = 30.0,
) -> tuple[int, Any]:
    boundary = f"----smoke-{uuid.uuid4().hex}"
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        "Content-Type: text/markdown\r\n\r\n"
    ).encode() + content + f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=body,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def run_smoke(
    *,
    base_url: str,
    username: str,
    password: str,
    timeout: int = 90,
    skip_chat: bool = False,
    include_react: bool = False,
) -> dict[str, Any]:
    started = time.perf_counter()
    report: dict[str, Any] = {"base_url": base_url, "steps": []}

    def _record(name: str, ok: bool, detail: Any = None) -> None:
        report["steps"].append({"step": name, "ok": ok, "detail": detail})
        if not ok:
            raise RuntimeError(f"冒烟步骤失败 [{name}]: {detail}")

    # 1. 基础探针与指标
    st_live, live_body = _request_json(base_url, "GET", "/health/live")
    _record("health_live", st_live == 200 and live_body.get("status") == "ok", live_body)

    st_ready, ready_body = _request_json(base_url, "GET", "/health/ready")
    _record("health_ready", st_ready == 200 and ready_body.get("status") == "ok", ready_body)

    st_metrics, metrics_body = _request_json(base_url, "GET", "/metrics")
    _record(
        "metrics",
        st_metrics == 200 and "http_requests_total" in str(metrics_body),
        {"bytes": len(str(metrics_body))},
    )

    # 2. 登录获取 JWT & 核心依赖检查
    st_tok, tok_body = _request_json(
        base_url,
        "POST",
        "/api/auth/token",
        form={"username": username, "password": password},
    )
    token = ((tok_body or {}).get("data") or {}).get("access_token", "")
    _record("auth_token", st_tok == 200 and bool(token))

    st_deps, deps_body = _request_json(base_url, "GET", "/health/dependencies", token=token)
    _record("health_dependencies", st_deps == 200, deps_body)

    # 3. 建库 -> 异步上传 -> 轮询直至 ready
    kb_id = ""
    src_id = ""
    try:
        kb_name = f"smoke-kb-{uuid.uuid4().hex[:8]}"
        st_kb, kb_body = _request_json(
            base_url,
            "POST",
            "/api/knowledge-bases",
            token=token,
            payload={"name": kb_name, "description": "Phase 5 smoke verification"},
        )
        kb_id = str((kb_body or {}).get("id") or "")
        _record("create_kb", st_kb == 201 and bool(kb_id), {"kb_id": kb_id})

        sample_md = (
            "# 冒烟验收文档\n\n"
            "FastAPI 网关通过 IsolatedMilvusBackend 检索多知识库隔离向量，"
            "并结合 MySQLGraphStore 执行融合召回与双轨预算组装。\n"
        ).encode()
        st_up, up_body = _upload_multipart(
            base_url,
            f"/api/knowledge-bases/{kb_id}/sources/upload?async_process=true",
            token=token,
            filename="smoke.md",
            content=sample_md,
        )
        src_id = str((up_body or {}).get("id") or "")
        _record("upload_async", st_up == 201 and bool(src_id), up_body)

        deadline = time.monotonic() + max(5, timeout)
        final_src: dict[str, Any] = {}
        while time.monotonic() < deadline:
            _, src_detail = _request_json(
                base_url,
                "GET",
                f"/api/knowledge-bases/{kb_id}/sources/{src_id}",
                token=token,
            )
            final_src = src_detail or {}
            if final_src.get("status") in {"ready", "failed"}:
                break
            time.sleep(1.5)
        _record(
            "source_ready",
            final_src.get("status") == "ready",
            {
                "status": final_src.get("status"),
                "failed_stage": final_src.get("failed_stage"),
                "error_message": final_src.get("error_message"),
            },
        )

        # 4. 混合检索与图谱总览校验
        st_lit, lit_body = _request_json(
            base_url,
            "GET",
            f"/api/knowledge-bases/{kb_id}/search-literal?q=FastAPI",
            token=token,
        )
        _record(
            "search_literal",
            st_lit == 200 and len(lit_body or []) >= 1,
            {"hits": len(lit_body or [])},
        )

        st_graph, graph_body = _request_json(
            base_url,
            "GET",
            f"/api/knowledge-bases/{kb_id}/graph",
            token=token,
        )
        _record("graph_overview", st_graph == 200 and "entities" in (graph_body or {}), graph_body)

        # 4.5 二期扩展接口可达性校验（Wiki / Connectors / Channels）
        st_wiki, _ = _request_json(
            base_url, "GET", f"/api/knowledge-bases/{kb_id}/wiki/pages", token=token
        )
        _record("ext2_wiki_list", st_wiki == 200)

        st_conn, _ = _request_json(
            base_url, "GET", f"/api/knowledge-bases/{kb_id}/connectors", token=token
        )
        _record("ext3_connectors_list", st_conn == 200)

        st_chan, _ = _request_json(
            base_url, "GET", f"/api/knowledge-bases/{kb_id}/channels", token=token
        )
        _record("ext3c_channels_list", st_chan == 200)

        if not skip_chat:
            st_sess, sess_body = _request_json(
                base_url,
                "POST",
                "/api/chat/sessions",
                token=token,
                payload={
                    "title": "冒烟问答会话",
                    "knowledge_base_ids": [kb_id],
                    "agent_mode": "rag",
                },
            )
            sess_id = str((sess_body or {}).get("id") or "")
            _record("create_chat_session", st_sess == 201 and bool(sess_id))

            req = urllib.request.Request(
                base_url.rstrip("/") + f"/api/chat/sessions/{sess_id}/messages",
                data=json.dumps({"content": "文档里提到了什么网关与向量组件？"}).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=60.0) as resp:
                sse_text = resp.read().decode("utf-8")
            _record(
                "chat_sse",
                "event: done" in sse_text,
                {"sse_bytes": len(sse_text)},
            )

            if include_react:
                st_rs, rs_body = _request_json(
                    base_url,
                    "POST",
                    "/api/chat/sessions",
                    token=token,
                    payload={
                        "title": "ReAct 冒烟会话",
                        "knowledge_base_ids": [kb_id],
                        "agent_mode": "react",
                    },
                )
                rs_id = str((rs_body or {}).get("id") or "")
                _record("create_react_session", st_rs == 201 and bool(rs_id))

                r_req = urllib.request.Request(
                    base_url.rstrip("/") + f"/api/chat/sessions/{rs_id}/messages",
                    data=json.dumps(
                        {"content": "请调用检索工具确认文档中的向量组件"}
                    ).encode("utf-8"),
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(r_req, timeout=90.0) as r_resp:
                    r_sse = r_resp.read().decode("utf-8")
                _record(
                    "react_chat_sse",
                    "event: done" in r_sse and "event: tool_call" in r_sse,
                    {"sse_bytes": len(r_sse)},
                )
    finally:
        # 5. 清理冒烟临时资源
        if kb_id and src_id and token:
            try:
                _request_json(
                    base_url,
                    "DELETE",
                    f"/api/knowledge-bases/{kb_id}/sources/{src_id}",
                    token=token,
                )
            except urllib.error.URLError:
                pass
        if kb_id and token:
            try:
                _request_json(
                    base_url,
                    "DELETE",
                    f"/api/knowledge-bases/{kb_id}",
                    token=token,
                )
            except urllib.error.URLError:
                pass

    report["duration_seconds"] = round(time.perf_counter() - started, 2)
    report["ok"] = True
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--username", required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--skip-chat", action="store_true")
    parser.add_argument("--include-react", action="store_true")
    args = parser.parse_args(argv)

    result = run_smoke(
        base_url=args.base_url,
        username=args.username,
        password=args.password,
        timeout=args.timeout,
        skip_chat=args.skip_chat,
        include_react=args.include_react,
    )
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
