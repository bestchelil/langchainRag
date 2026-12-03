"""查询侧标识符扩展（方案C，docs/24 结论延伸）。

自然语言问题 -> LLM 扩出候选英文标识符（函数名/宏名/文件名/API 名等）
-> 拼进 BM25 字面召回，把「用符号才查得到的代码块」拉回来。

设计要点：
- 只在 retrieval_query_expansion_enabled 打开时被调用；任何失败都静默回退到原问题，
  绝不阻断检索主链路（扩展是召回增强，不是召回前置条件）。
- dense 语义路始终用原问题（保语义），只有 sparse(BM25) 用扩展后的文本（加标识符）。
  实测（docs/24 方案C）：sparse-only 扩展 3/6 -> 5/6，且不产生 dense 扩展的稀释回归。
- 端点独立配置（query_expansion_*），空值回退 deepseek_*，与问答主模型解耦。
"""
import asyncio
import json
import re

from backend.app.config import Settings
from backend.app.services import model_factory

_EXPAND_PROMPT_TEMPLATE = (
    "你是嵌入式技术文档检索助手。下面是用户的一个中文问题。请推断该问题答案的代码或文档中"
    "最可能出现的英文标识符（函数名、宏名、文件名、API 名、结构体名、寄存器名等），用于辅助关键词检索。\n"
    "直接输出一个 JSON 字符串数组（该问题的候选标识符列表，字符串）。最多输出 5 个最相关的标识符，"
    "按相关性从高到低排序。每个标识符要原样精确"
    "（例如 lv_example_canvas、lv_port_disp_template、HAL_TIM_PeriodElapsedCallback），"
    "不要加 .c/.h 后缀或括号，不要编造不存在的符号。推断不出时输出空数组 []。"
    "不要输出任何其它内容，不要用 markdown 代码块。\n\n"
    "问题：{question}"
)


def _parse_identifiers(content: str) -> list[str]:
    """从模型输出里抠出第一个 JSON 数组，容错 markdown 代码块与前后杂质。"""
    content = (content or "").strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z]*\s*", "", content)
        content = re.sub(r"\s*```$", "", content)
    start, end = content.find("["), content.rfind("]")
    if start == -1 or end == -1 or end <= start:
        return []
    try:
        parsed = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(x) for x in parsed if str(x).strip()]


def _model_for_expansion(settings: Settings):
    base_url = settings.query_expansion_base_url or settings.deepseek_base_url
    api_key = settings.query_expansion_api_key or settings.deepseek_api_key
    model_name = settings.query_expansion_model or settings.deepseek_model
    ua = settings.query_expansion_user_agent or settings.deepseek_user_agent
    s = settings.model_copy(update={
        "deepseek_base_url": base_url,
        "deepseek_api_key": api_key,
        "deepseek_model": model_name,
        "deepseek_user_agent": ua,
    })
    return model_factory.create_model(
        temperature=0.1,
        settings=s,
        user_agent=ua,
        max_tokens=settings.query_expansion_max_tokens,
    )


def expand_query_identifiers(query_text: str, settings: Settings) -> str:
    """返回「原问题 + 标识符」的增强文本；失败或空结果返回原问题。

    标识符用空格拼在原问题之后，tokenize_zh 会原样保留英文标识符作为 BM25 token。
    """
    try:
        model = _model_for_expansion(settings)
        prompt = _EXPAND_PROMPT_TEMPLATE.replace("{question}", query_text)
        text, _usage = asyncio.run(model_factory.invoke_text(model, prompt))
        identifiers = _parse_identifiers(text)
    except Exception:
        # 端点不可达 / 限流 / 解析失败等一律回退，不阻断检索。
        return query_text
    if not identifiers:
        return query_text
    return f"{query_text} {' '.join(identifiers)}".strip()
