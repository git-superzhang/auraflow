"""单实例进程锁测试。"""

from __future__ import annotations

import multiprocessing

import pytest

from app.infra.process_lock import ProcessLock, ProcessLockError


def _hold_lock(path: str, ready: multiprocessing.Event, release: multiprocessing.Event) -> None:
    lock = ProcessLock(__import__("pathlib").Path(path))
    lock.acquire()
    ready.set()
    release.wait(5)
    lock.release()


def test_process_lock_rejects_second_holder_and_releases(tmp_path) -> None:
    path = tmp_path / "auraflow.lock"
    first = ProcessLock(path)
    first.acquire()
    try:
        with pytest.raises(ProcessLockError):
            ProcessLock(path).acquire()
    finally:
        first.release()

    second = ProcessLock(path)
    second.acquire()
    second.release()


def test_process_lock_is_held_across_processes(tmp_path) -> None:
    path = tmp_path / "auraflow.lock"
    ready = multiprocessing.Event()
    release = multiprocessing.Event()
    process = multiprocessing.Process(target=_hold_lock, args=(str(path), ready, release))
    process.start()
    try:
        assert ready.wait(5)
        with pytest.raises(ProcessLockError):
            ProcessLock(path).acquire()
    finally:
        release.set()
        process.join(5)
    assert process.exitcode == 0
    lock = ProcessLock(path)
    lock.acquire()
    lock.release()
