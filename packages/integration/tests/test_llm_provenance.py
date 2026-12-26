"""
Signal provenance (R-LLM-8) records the backend and model that actually ran.

Regression: provenance read the backend configuration without a database session, so it always
fell back to "anthropic" — Ollama runs were stamped "anthropic / claude-sonnet-4-5" — and the
analysis-run path dropped the stamp altogether.
"""
import pytest

from core.models import AnalysisRun, Project, Signal, User, set_setting
from core.pipeline._anthropic import _get_backend_config
from core.pipeline.score_service import _persist_run_signals
from core.pipeline.signal_service import _stamp_llm_provenance


@pytest.fixture
def ollama_backend(monkeypatch, db_session):
    for var in ("STRADA_LLM_BACKEND", "STRADA_OLLAMA_URL", "STRADA_OLLAMA_MODEL"):
        monkeypatch.delenv(var, raising=False)
    admin = db_session.query(User).filter(User.username == "admin").first()
    set_setting(db_session, "llm.backend", "ollama", admin.id)
    set_setting(db_session, "llm.ollama_model", "qwen-provenance-test", admin.id)
    db_session.commit()
    yield admin
    set_setting(db_session, "llm.backend", "mock", admin.id)
    db_session.commit()


def test_config_without_session_reads_the_settings(ollama_backend):
    cfg = _get_backend_config()
    assert cfg["backend"] == "ollama"
    assert cfg["ollama_model"] == "qwen-provenance-test"


def test_stamp_records_the_local_model(ollama_backend):
    signals = [{"description": "x"}]
    _stamp_llm_provenance(signals, "abcd1234")
    assert signals[0]["_llm_backend"] == "ollama"
    assert signals[0]["_llm_model_id"] == "qwen-provenance-test"
    assert signals[0]["_llm_prompt_ver"] == "abcd1234"


def test_analysis_run_path_keeps_the_stamp(ollama_backend, db_session):
    project = Project(name="Provenance", client="ACME", description="", owner_id=ollama_backend.id)
    db_session.add(project)
    db_session.flush()
    run = AnalysisRun(project_id=project.id, launched_by=ollama_backend.id, run_number=9901,
                      label="provenance", status="running")
    db_session.add(run)
    db_session.commit()
    raw = [{"description": "Stewardship roles are vacant", "raw_excerpt": "roles are vacant",
            "target_level": "BT", "signal_class": "weak", "direction": "degradation",
            "_llm_backend": "ollama", "_llm_model_id": "qwen-provenance-test", "_llm_prompt_ver": "abcd1234"}]
    assert _persist_run_signals(db_session, run, project_id=project.id, node_signals_raw=raw) == 1
    db_session.commit()
    sig = db_session.query(Signal).filter(Signal.analysis_run_id == run.id).one()
    assert (sig.llm_backend, sig.llm_model_id, sig.llm_prompt_ver) == ("ollama", "qwen-provenance-test", "abcd1234")
    db_session.delete(sig)
    db_session.delete(run)
    db_session.delete(project)
    db_session.commit()
