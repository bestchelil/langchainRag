# ·以上需要掌握，以下需要理解
from typing import TypeVar

NumStr = TypeVar("NumStr", int, str)

a: NumStr = 1

print(a)


test = TypeVar("test", int, int)
e: test = 1  # Error: Type variable "test" has no meaning in this context
j: test = 2  # Error: Type variable "test" has no meaning in this context

print(e, j)
