"""
task_models.py — BackgroundTask ORM model.

Single source of truth for all long-running background processes in STRADA.
All process state is persisted here — threads are disposable, the DB is authoritative.
"""
from core.timeutil import utcnow

from sqlalchemy import Column, Integer, String, Text, DateTime, ForeignKey
from core.models import Base
from core.ai_json import safe_json_field

# ── Task type constants ───────────────────────────────────────────────────────

TASK_TYPE_CORPUS_RUN    = "corpus_run"
TASK_TYPE_ANALYSIS_RUN  = "analysis_run"
TASK_TYPE_MATRIX_BATCH  = "matrix_batch"
TASK_TYPE_SIGNAL_RERUN  = "signal_rerun"

TASK_TYPES = (
    TASK_TYPE_CORPUS_RUN,
    TASK_TYPE_ANALYSIS_RUN,
    TASK_TYPE_MATRIX_BATCH,
    TASK_TYPE_SIGNAL_RERUN,
)

TASK_TYPE_LABELS = {
    TASK_TYPE_CORPUS_RUN:   "Corpus Run",
    TASK_TYPE_ANALYSIS_RUN: "Analysis Run",
    TASK_TYPE_MATRIX_BATCH: "Matrix AI Batch",
    TASK_TYPE_SIGNAL_RERUN: "Signal Re-run",
}

# ── Status constants ──────────────────────────────────────────────────────────

STATUS_PENDING     = "pending"
STATUS_RUNNING     = "running"
STATUS_COMPLETED   = "completed"
STATUS_FAILED      = "failed"
STATUS_CANCELLED   = "cancelled"
STATUS_INTERRUPTED = "interrupted"   # server restarted mid-run

ACTIVE_STATUSES   = (STATUS_PENDING, STATUS_RUNNING)
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_FAILED, STATUS_CANCELLED, STATUS_INTERRUPTED)


# ── ORM Model ─────────────────────────────────────────────────────────────────

class BackgroundTask(Base):
    """
    Persistent record for a long-running background process.

    Lifecycle:
        1. Created with status=pending before thread is launched
        2. Thread sets status=running immediately on start
        3. Thread updates progress JSON periodically (per document)
        4. Thread sets status=completed|failed|cancelled on finish
        5. On server restart: pending|running tasks are resumed by TaskRunner

    Resumability contract:
        - payload: full parameters needed to relaunch the task autonomously
        - progress.docs_done: list of doc_ids already processed (skip on resume)
        - progress.total_docs: total expected
        - progress.docs_done count / total_docs = visual progress bar
    """
    __tablename__      = "background_tasks"
    __table_args__     = {"extend_existing": True}

    id              = Column(Integer, primary_key=True, autoincrement=True)
    task_type       = Column(String(50),  nullable=False)
    status          = Column(String(20),  nullable=False, default=STATUS_PENDING)
    project_id      = Column(Integer, ForeignKey("projects.id",  ondelete="SET NULL"), nullable=True)
    launched_by     = Column(Integer, ForeignKey("users.id",     ondelete="SET NULL"), nullable=True)
    launched_at     = Column(DateTime, default=utcnow, nullable=False)
    updated_at      = Column(DateTime, default=utcnow, onupdate=utcnow, nullable=False)
    completed_at    = Column(DateTime, nullable=True)
    payload         = Column(Text, nullable=True)   # JSON — full relaunch params
    progress        = Column(Text, nullable=True)   # JSON — {docs_done:[],total_docs:N,...}
    error_msg       = Column(Text, nullable=True)
    api_tokens_used = Column(Integer, nullable=False, default=0)
    worker_pid      = Column(Integer, nullable=True)   # OS PID of child process
    run_ref_id      = Column(Integer, nullable=True)   # FK to CollectionRun / AnalysisRun
    run_ref_type    = Column(String(50), nullable=True)  # "collection_run" | "analysis_run" | ...
    tenant_id       = Column(String(50), nullable=False, default="default")

    # ── Helpers ───────────────────────────────────────────────────────────────

    def get_payload(self) -> dict:
        return safe_json_field(self.payload, default={}, expect_type=dict)

    def get_progress(self) -> dict:
        return safe_json_field(self.progress, default={}, expect_type=dict)

    @property
    def progress_pct(self) -> int:
        p = self.get_progress()
        total = p.get("total_docs", 0)
        done  = len(p.get("docs_done", []))
        if total <= 0:
            return 0 if self.status != STATUS_COMPLETED else 100
        return min(100, int(done / total * 100))

    @property
    def elapsed_seconds(self) -> int:
        end = self.completed_at or utcnow()
        return max(0, int((end - self.launched_at).total_seconds()))

    @property
    def type_label(self) -> str:
        return TASK_TYPE_LABELS.get(self.task_type, self.task_type)

    def to_dict(self, *, include_payload: bool = False) -> dict:
        d = {
            "id":              self.id,
            "task_type":       self.task_type,
            "type_label":      self.type_label,
            "status":          self.status,
            "project_id":      self.project_id,
            "launched_by":     self.launched_by,
            "launched_at":     self.launched_at.isoformat() if self.launched_at else None,
            "updated_at":      self.updated_at.isoformat()  if self.updated_at  else None,
            "completed_at":    self.completed_at.isoformat() if self.completed_at else None,
            "elapsed_seconds": self.elapsed_seconds,
            "progress_pct":    self.progress_pct,
            "progress":        self.get_progress(),
            "error_msg":       self.error_msg,
            "api_tokens_used": self.api_tokens_used,
            "run_ref_id":      self.run_ref_id,
            "run_ref_type":    self.run_ref_type,
        }
        if include_payload:
            d["payload"] = self.get_payload()
        return d

    def __repr__(self):
        return f"<BackgroundTask #{self.id} {self.task_type} {self.status}>"
