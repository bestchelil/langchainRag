from pathlib import Path

BACKEND_RO0T = Path(__file__).resolve().parents[1]
print(BACKEND_RO0T)


# Path(__file__).resolve()   获取当前文件的绝对路径