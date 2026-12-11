"""doc_parser 统一异常定义（无 HTTP/框架耦合）。"""


class DocParserError(Exception):
    """文档解析组件基础异常。"""


class InvalidDocumentError(DocParserError, ValueError):
    """文件名非法、内容为空、魔数/结构不符或文件损坏。"""


class DocumentTooLargeError(InvalidDocumentError):
    """文件大小超过配置上限（上层可据此映射 HTTP 413）。"""


class UnsupportedFormatError(DocParserError, ValueError):
    """扩展名不支持，或本地解析器无法处理的格式（如纯扫描件/.doc）。"""


class RemoteParserError(DocParserError, RuntimeError):
    """外部 WeKnora docreader 服务配置缺失、通信失败或返回畸形流。"""
