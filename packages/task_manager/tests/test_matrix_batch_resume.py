"""Q-08 / Q-17: a matrix batch is a persistent task — recorded, stoppable from the task panel,
answered from storage once it has left memory, and resumed after a restart without scoring a
finished target twice."""
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import api.routes.matrix_batch as mb
from core.models import Base
from packages.task_manager.models.task_models import BackgroundTask
from packages.task_manager.services import task_runner, task_service

TARGETS = [{"source_id": "10", "label": "A"}, {"source_id": "11", "label": "B"}, {"source_id": "12", "label": "C"}]


class _InlineThread:
    def __init__(self, target=None, **_):
        self._target = target

    def start(self):
        self._target()


@pytest.fixture()
def env(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    scored = []

    def fake_target(**kw):
        scored.append(kw["source_id"])
        res = {"source_id": kw["source_id"], "score": 3}
        kw["emit_result_fn"](res)
        kw["tick_inner_fn"]()
        return [res]

    monkeypatch.setattr(mb, "_task_session", lambda: Session())
    monkeypatch.setattr(mb._threading, "Thread", _InlineThread)
    monkeypatch.setattr(mb, "_run_single_target", fake_target)
    monkeypatch.setattr(mb, "_JOB_STORE", {})
    return Session, scored


def _launch(**kw):
    return mb.launch_batch(project_id=1, matrix_key="bt_cc", direction="row", targets=TARGETS, api_key="k", **kw)


def test_a_batch_is_recorded_as_a_task_and_completed(env):
    Session, scored = env
    job = _launch(user_id=7)
    db = Session()
    task = db.query(BackgroundTask).one()
    assert scored == ["10", "11", "12"] and job.status == "completed"
    assert task.task_type == "matrix_batch" and task.status == "completed" and task.launched_by == 7
    assert "api_key" not in task.payload and task.get_payload()["job_id"] == job.job_id
    prog = task.get_progress()
    assert prog["done_source_ids"] == ["10", "11", "12"] and len(prog["results"]) == 3


def test_a_stop_from_the_task_panel_stops_the_batch(env, monkeypatch):
    Session, scored = env

    def stop_after_first(**kw):
        scored.append(kw["source_id"])
        db = Session()
        task_service.request_kill(db, db.query(BackgroundTask).one().id)
        db.close()
        kw["tick_inner_fn"]()
        return []

    monkeypatch.setattr(mb, "_run_single_target", stop_after_first)
    job = _launch()
    assert scored == ["10"] and job.status == "cancelled"
    assert Session().query(BackgroundTask).one().status == "cancelled"
    assert Session().query(BackgroundTask).one().get_progress()["done_source_ids"] == []


def test_restart_resumes_under_the_same_job_id_and_skips_finished_targets(env):
    Session, scored = env
    db = Session()
    task = task_service.create_task(db, task_type="matrix_batch", project_id=1, payload={
        "job_id": "abc123", "project_id": 1, "matrix_key": "bt_cc", "direction": "row", "targets": TARGETS})
    db.commit()
    mb._save_progress(task.id, _job_with([{"source_id": "10", "score": 2}]), ["10"])
    task_service.mark_running(db, task.id)                       # the server died while it was running

    # Before the resume, a poll is answered from storage.
    stored = mb._stored_job_dict(mb._find_task_for_job(db, 1, "abc123"))
    assert stored["status"] == "running" and stored["processed"] == 1 and len(stored["results"]) == 1

    pending = task_service.get_pending_for_resume(db)
    task_runner._resume_task(db, pending[0])
    job = mb._get_job("abc123")
    assert scored == ["11", "12"]                                # "10" is not paid for twice
    assert [r["source_id"] for r in job.results] == ["10", "11", "12"] and job.status == "completed"
    db.expire_all()
    assert db.query(BackgroundTask).one().status == "completed"


def test_incomplete_payload_is_refused_and_unknown_job_is_not_found(env):
    Session, scored = env
    db = Session()
    with pytest.raises(ValueError):
        task_runner._resume_matrix_batch(db, BackgroundTask(id=9), {"project_id": 1, "matrix_key": "bt_cc"})
    assert scored == []
    assert mb._find_task_for_job(db, 1, "deadbeef") is None
    assert mb._find_task_for_job(db, 1, "%") is None             # no wildcard reaches the LIKE


def _job_with(results):
    job = mb.AiBatchJob(job_id="abc123", total=len(TARGETS))
    job.results = list(results)
    job.updated_at = time.time()
    return job
