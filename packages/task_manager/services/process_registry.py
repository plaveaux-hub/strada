"""
process_registry.py — Global registry of background worker processes.

Maps task_id → multiprocessing.Process.

Kill is OS-level (SIGKILL on Linux, TerminateProcess on Windows):
  - Immediate: no cooperation from the child required
  - Releases socket FDs, memory, and any active LLM connection
  - Works even when the child is blocked in C-level socket I/O
"""

import logging
import multiprocessing
import threading
from typing import Optional

logger = logging.getLogger("strada.process_registry")

_lock: threading.Lock = threading.Lock()
_registry: dict[int, multiprocessing.Process] = {}


def register(task_id: int, proc: multiprocessing.Process) -> None:
    """Register a process for a task. Call right after proc.start()."""
    with _lock:
        _registry[task_id] = proc
    logger.debug("ProcessRegistry: registered task #%d pid=%s", task_id, proc.pid)


def unregister(task_id: int) -> None:
    """Remove a task from the registry on natural completion."""
    with _lock:
        _registry.pop(task_id, None)
    logger.debug("ProcessRegistry: unregistered task #%d", task_id)


def get(task_id: int) -> Optional[multiprocessing.Process]:
    with _lock:
        return _registry.get(task_id)


def kill(task_id: int) -> bool:
    """
    Immediately terminate the process registered for task_id.

    Uses proc.kill() which sends SIGKILL (Linux) or calls TerminateProcess
    (Windows). This is OS-level — the child process is terminated immediately
    even if blocked in C-level socket I/O waiting for an LLM response.

    The OS reclaims all resources: file descriptors, sockets, memory.

    Returns True if the process was found and kill signal was sent.
    Returns False if no process is registered (already finished).
    """
    with _lock:
        proc = _registry.pop(task_id, None)

    if proc is None:
        logger.warning("ProcessRegistry: kill task #%d — not registered (already done?)", task_id)
        return False

    if not proc.is_alive():
        logger.warning("ProcessRegistry: kill task #%d pid=%s — already dead", task_id, proc.pid)
        return False

    try:
        proc.kill()          # SIGKILL / TerminateProcess — immediate
        proc.join(timeout=3) # reap zombie (prevents resource leak)
        logger.info("ProcessRegistry: killed task #%d pid=%s", task_id, proc.pid)
        return True
    except Exception as e:
        logger.error("ProcessRegistry: kill task #%d failed: %s", task_id, e)
        return False


def kill_all() -> int:
    """
    Kill all registered processes. Called at server shutdown.
    Returns the number of processes killed.
    """
    with _lock:
        items = list(_registry.items())
        _registry.clear()

    killed = 0
    for task_id, proc in items:
        if proc.is_alive():
            try:
                proc.kill()
                proc.join(timeout=2)
                killed += 1
                logger.info("ProcessRegistry: shutdown kill task #%d pid=%s", task_id, proc.pid)
            except Exception as e:
                logger.warning("ProcessRegistry: shutdown kill task #%d failed: %s", task_id, e)

    return killed


def list_active() -> list[tuple[int, int]]:
    """Return [(task_id, pid), ...] for all live processes."""
    with _lock:
        return [
            (tid, proc.pid)
            for tid, proc in _registry.items()
            if proc.is_alive()
        ]
