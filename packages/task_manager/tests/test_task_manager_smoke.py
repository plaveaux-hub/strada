"""
packages/task_manager/tests/test_task_manager_smoke.py
=======================================================
Smoke tests for the task manager (background AI task orchestration).

Aligned with the actual API (v0.66): worker dispatch happens in
worker_process._run_task / worker_entrypoint, task creation in
task_service.create_task, launching in task_launcher, and statuses are
string constants on task_models (no enum).
"""


def test_worker_process_importable():
    from packages.task_manager.services.worker_process import worker_entrypoint, _run_task
    assert callable(worker_entrypoint)
    assert callable(_run_task)


def test_task_service_importable():
    from packages.task_manager.services.task_service import (
        create_task, mark_running, mark_completed, mark_failed,
    )
    for fn in (create_task, mark_running, mark_completed, mark_failed):
        assert callable(fn)


def test_task_runner_importable():
    from packages.task_manager.services.task_runner import resume_pending
    assert callable(resume_pending)


def test_all_worker_types_dispatchable():
    """Every declared task type must be handled by _run_task's dispatch."""
    import inspect
    from packages.task_manager.services import worker_process
    from packages.task_manager.models import task_models

    declared = {
        getattr(task_models, name)
        for name in dir(task_models)
        if name.startswith("TASK_TYPE_")
        and isinstance(getattr(task_models, name), str)
    }
    source = inspect.getsource(worker_process._run_task)
    handled_constants = {
        getattr(task_models, name)
        for name in dir(task_models)
        if name.startswith("TASK_TYPE_") and name in source
        and isinstance(getattr(task_models, name), str)
    }
    missing = declared - handled_constants
    assert not missing, f"Task types without a dispatch branch: {missing}"


def test_task_status_constants():
    """Task status constants must cover the full lifecycle."""
    from packages.task_manager.models import task_models as tm
    assert tm.STATUS_PENDING   == "pending"
    assert tm.STATUS_RUNNING   == "running"
    assert tm.STATUS_COMPLETED == "completed"
    assert tm.STATUS_FAILED    == "failed"
    # Lifecycle partition is coherent
    assert set(tm.ACTIVE_STATUSES).isdisjoint(set(tm.TERMINAL_STATUSES))
