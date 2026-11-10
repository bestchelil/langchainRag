"""中文分词工具：入库与查询两侧共用同一实现，保证 BM25 词表一致。

为什么预分词而不是用 Milvus 服务端 jieba analyzer（docs/11 D3）：
- 行为 100% 确定（纯 Python，本地可单测），不依赖服务端 analyzer 版本能力；
- 分词结果落库可见（content_tokens 字段），排查召回问题时一目了然。
代价：每行多存一份空格分词文本（content_tokens），Milvus 默认 analyzer 按空格切词。
"""

import jieba


def tokenize_zh(text: str) -> str:
    """中文分词并空格连接。空片（纯空白 token）丢弃。"""
    return " ".join(t for t in jieba.lcut(text) if t.strip())
