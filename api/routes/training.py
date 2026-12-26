"""
api/routes/training.py — STRADA Training Guide routes

Pages are rendered with the application's shared Jinja environment
(request.app.state.templates) so that i18n and the per-request language apply.
"""
from fastapi import APIRouter
from fastapi.requests import Request
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/training", tags=["training"])


def _render(request: Request, name: str):
    return request.app.state.templates.TemplateResponse(request, f"training/{name}.html", {})


@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def training_hub(request: Request):
    return _render(request, "hub")


@router.get("/admin-strada", response_class=HTMLResponse)
def persona_admin_strada(request: Request):
    return _render(request, "persona_admin_strada")


@router.get("/admin-projet", response_class=HTMLResponse)
def persona_admin_projet(request: Request):
    return _render(request, "persona_admin_projet")


@router.get("/analyst", response_class=HTMLResponse)
def persona_analyst(request: Request):
    return _render(request, "persona_analyst")


@router.get("/reader", response_class=HTMLResponse)
def persona_reader(request: Request):
    return _render(request, "persona_reader")


@router.get("/semantic-engineer", response_class=HTMLResponse)
def persona_semantic_engineer(request: Request):
    return _render(request, "persona_semantic_engineer")
