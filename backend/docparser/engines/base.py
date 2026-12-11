"""解析引擎抽象协议。"""

from __future__ import annotations

from typing import Protocol

from backend.docparser.config import ParserConfig
from backend.docparser.models import ParsedDocument
from backend.docparser.validator import ValidatedInput

"""
抽象基类 / Protocol 接口声明
只声明接口  后续实现在子类中实现
"""


class ParserEngine(Protocol):
    """所有文档解析后端需实现的最小协议。"""

    def parse(self, item: ValidatedInput, config: ParserConfig) -> ParsedDocument: ...
