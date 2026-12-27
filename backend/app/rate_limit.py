"""slowapi 限流器单例：按客户端 IP 计数，供路由装饰器 @limiter.limit(...) 使用。"""

from slowapi import Limiter
from slowapi.util import get_remote_address

limiter = Limiter(key_func=get_remote_address, enabled=False)
