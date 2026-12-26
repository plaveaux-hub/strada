"""
excom_summary_v1 — FR-02-02: Executive summary REST endpoint.

GET /api/v1/projects/{id}/excom/summary — returns structured JSON summary.
Accessible to all project members (readonly+).
"""

from fastapi import APIRouter, Depends
from starlette.requests import Request
from starlette.responses import JSONResponse

from packages.core.auth.api_deps import require_project_member
from core.errors import internal_error_ref

router = APIRouter(
    prefix="/api/v1/projects/{project_id}/excom",
    tags=["excom"],
    dependencies=[Depends(require_project_member())],
)


@router.get("/summary")
def get_summary(
    request: Request,
    project_id: int,
    db=Depends(lambda: None),  # placeholder — actual dep injected at registration
):
    """
    FR-02-02: Executive summary endpoint.

    Returns the structured summary with overall_status, headline,
    portfolio breakdown, health scores, alerts and next actions.

    Response time target: <2s.
    """
    from packages.excom.services.executive_summary_service import (
        get_executive_summary,
    )

    # Get DB session from request state (standard STRADA pattern)
    from core.database import SessionLocal
    db_session = SessionLocal()

    try:
        summary = get_executive_summary(
            db_session,
            project_id=project_id,
        )
        return JSONResponse(content=summary)
    except Exception as e:
        return JSONResponse(
            content={"error": internal_error_ref(e)},
            status_code=500,
        )
    finally:
        db_session.close()
