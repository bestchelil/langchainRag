# -*- coding: utf-8 -*-
"""阻止 Windows 系统睡眠/待机，供长任务期间保活。

SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) 是进程级 API，
普通权限即可，无需管理员。本进程存活期间系统不会因空闲而睡眠。
"""
import ctypes
import time

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

kernel32 = ctypes.windll.kernel32
kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
print("keep-awake: 已请求阻止系统睡眠", flush=True)
while True:
    time.sleep(60)
    kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
