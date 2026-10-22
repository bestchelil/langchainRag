"""文档模块的本地诊断脚本。

从项目根目录运行：uv run python -m backend.scripts.documents_check
"""

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from backend.app.config import get_settings
from backend.app.schema import DocumentOut
from backend.db.base import Base
from backend.db.models import DocumentStatus, PolicyDocument
from backend.db.session import get_session_factory


def check_metadata() -> None:
    """输出已注册到 Base 的 ORM 表，用于确认模型导入是否成功。"""
    print("ORM 注册表:")
    print(sorted(Base.metadata.tables.keys()))


def check_database_rows() -> None:
    """查询已有文档的核心状态；连接失败时仅报告错误，不中断其他检查。"""
    try:
        with get_session_factory()() as session:
            rows = session.scalars(select(PolicyDocument)).all()
    except SQLAlchemyError as error:
        print(f"数据库查询失败: {error.__class__.__name__}: {error}")
        return

    print("文档记录:")
    if not rows:
        print("暂无文档记录")
        return

    for row in rows:
        # status 在 ORM 中是 DocumentStatus 枚举，value 是可读的字符串状态。
        print((row.filename, row.topic, row.status.value, row.chunk_count))


def get_route_path() -> str | None:
    """输出应用注册的全部路径。

    FastAPI 会把 include_router 的结果保留为延迟展开的路由对象，
    直接遍历 app.routes 拿不到子路由的 path；OpenAPI 的 paths 才是稳定来源。
    """
    from main import app

    api_prefix = get_settings().api_prefix.rstrip("/")
    all_paths = sorted(app.openapi()["paths"])
    api_paths = [path for path in all_paths if path.startswith(f"{api_prefix}/")]

    print("全部路径:")
    print(all_paths)
    print(f"{api_prefix} 前缀路径:")
    print(api_paths or "当前尚未注册 API 路由")


def check_routes() -> None:
    """输出应用全部路由，并单独列出配置 API 前缀下的路由。"""
    # main.py 位于项目根目录；导入 app 不会启动 uvicorn，因为启动逻辑受 __main__ 保护。
    from main import app

    api_prefix = get_settings().api_prefix.rstrip("/")
    all_paths = sorted(app.openapi()["paths"])
    api_paths = [path for path in all_paths if path.startswith(f"{api_prefix}/")]

    print("全部路径:")
    print(all_paths)
    print(f"{api_prefix} 前缀路径:")
    print(api_paths or "当前尚未注册 API 路由")


def check_schema() -> None:
    """验证 SQLAlchemy 文档对象能通过 from_attributes 转换为 Pydantic 输出模型。"""
    # 手动构造 ORM 实例，模拟从数据库读取到的一条文档记录，不写入数据库。
    document = PolicyDocument(
        id="demo-document-id",
        filename="a.txt",
        stored_path="data/uploads/a.txt",
        content_type="text/plain",
        topic="人才政策",
        effective_date=None,
        status=DocumentStatus.ready,
        error_message=None,
        chunk_count=0,
        index_version=1,
        created_at=datetime.now(),
    )

    # DocumentOut 的 from_attributes=True 支持直接从 ORM 对象读取字段。
    output = DocumentOut.model_validate(document)
    print("Schema 转换结果:")
    print(output)


def main() -> None:
    """按不会写入业务数据的顺序执行全部诊断项。"""
    check_schema()
    check_metadata()
    check_routes()
    check_database_rows()


if __name__ == "__main__":
    main()
