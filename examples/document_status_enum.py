import enum


class DocumentStatus(str, enum.Enum):
    pending = "pending"
    ready = "ready"
    failed = "failed"


# 测试 1: 基本值
print(DocumentStatus.pending)  # DocumentStatus.pending
print(DocumentStatus.pending.value)  # "pending"
print(DocumentStatus.pending.name)  # "pending"
