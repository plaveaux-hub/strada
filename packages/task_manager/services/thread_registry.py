"""
thread_registry.py — Global registry of background task threads.

Maps task_id → threading.Thread so the kill endpoint can terminate a
thread immediately using ctypes.PyThreadState_SetAsyncExc, which injects
a SystemExit exception at the target thread's next bytecode instruction.

This is the closest Python equivalent of SIGKILL for threads.
The thread does not need to cooperate — no polling, no flag checks.

Usage
-----
    # When launching a thread:
    t = threading.Thread(target=_bg, daemon=True)
    t.start()
    register(task_id, t)

    # When killing:
    kill_thread(task_id)          # injects SystemExit, removes from registry
    # Then mark DB status yourself.

    # On natural completion:
    unregister(task_id)
"""

import ctypes
import logging
import threading
from typing import Optional

logger = logging.getLogger("strada.thread_registry")

_lock: threading.Lock = threading.Lock()
_registry: dict[int, threading.Thread] = {}


def register(task_id: int, thread: threading.Thread) -> None:
    """Register a thread for a task. Call right after thread.start()."""
    with _lock:
        _registry[task_id] = thread
    logger.debug("ThreadRegistry: registered task #%d thread=%s", task_id, thread.name)


def unregister(task_id: int) -> None:
    """Remove a task from the registry. Call on natural completion or failure."""
    with _lock:
        _registry.pop(task_id, None)
    logger.debug("ThreadRegistry: unregistered task #%d", task_id)


def get(task_id: int) -> Optional[threading.Thread]:
    with _lock:
        return _registry.get(task_id)


def kill_thread(task_id: int) -> bool:
    """
    Immediately terminate the thread registered for task_id.

    Injects SystemExit into the target thread via ctypes.
    The thread will raise SystemExit at its next bytecode instruction —
    no cooperation needed, no polling, no waiting for document boundaries.

    Returns True if the thread was found and the signal was sent.
    Returns False if no thread is registered for this task_id (already done).

    Note: 'finally' blocks in the target thread WILL still run, which is
    correct — they close DB sessions and release resources.
    """
    with _lock:
        thread = _registry.pop(task_id, None)

    if thread is None:
        logger.warning("ThreadRegistry: kill task #%d — no thread registered (already done?)", task_id)
        return False

    if not thread.is_alive():
        logger.warning("ThreadRegistry: kill task #%d — thread %s is already dead", task_id, thread.name)
        return False

    tid = thread.ident
    if tid is None:
        logger.error("ThreadRegistry: kill task #%d — thread has no ident (never started?)", task_id)
        return False

    # Inject SystemExit into the target thread.
    # PyThreadState_SetAsyncExc returns the number of threads modified.
    # A return value of 0 means the thread id was not found (thread already exited).
    # A return value > 1 would be a bug (should never happen with a real thread id).
    result = ctypes.pythonapi.PyThreadState_SetAsyncExc(
        ctypes.c_ulong(tid),
        ctypes.py_object(SystemExit),
    )

    if result == 0:
        logger.warning(
            "ThreadRegistry: kill task #%d — PyThreadState_SetAsyncExc returned 0 "
            "(thread %s may have just exited)", task_id, thread.name
        )
        return False

    if result > 1:
        # More than one thread modified — should be impossible, but undo it immediately.
        ctypes.pythonapi.PyThreadState_SetAsyncExc(ctypes.c_ulong(tid), None)
        logger.error(
            "ThreadRegistry: kill task #%d — PyThreadState_SetAsyncExc returned %d "
            "(> 1). Reverted. Thread NOT killed.", task_id, result
        )
        return False

    logger.info(
        "ThreadRegistry: killed task #%d — SystemExit injected into thread %s (ident=%d)",
        task_id, thread.name, tid
    )
    return True
