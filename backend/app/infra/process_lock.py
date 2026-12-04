"""单实例进程锁。

SQLite 队列按单 Worker 部署设计。条件 UPDATE 已能防止重复领取，但定时调度、
恢复扫描和 Webhook 等后台循环仍不应在同一数据目录上运行多份。这里使用非阻塞
`flock`：锁文件可以保留，锁随进程退出自动释放；不要删除正在使用的锁文件。
"""

from __future__ import annotations

import fcntl
import os
from pathlib import Path


class ProcessLockError(RuntimeError):
    """同一数据目录已有 AuraFlow 进程持有锁。"""


class ProcessLock:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle = None

    def acquire(self) -> None:
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = self.path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            handle.close()
            raise ProcessLockError(
                f"另一个 AuraFlow 进程已持有单实例锁: {self.path}"
            ) from exc
        self._handle = handle
        handle.seek(0)
        handle.truncate()
        handle.write(str(os.getpid()))
        handle.flush()

    def release(self) -> None:
        if self._handle is None:
            return
        handle = self._handle
        self._handle = None
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        finally:
            handle.close()
