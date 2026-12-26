"""
FastAPI dependencies for API v1 authentication.

Usage in any API router:

    from packages.core.auth.api_deps import require_api_user, require_admin

    @router.get("/items")
    def list_items(
        current_user = Depends(require_api_user),
        db: Session = Depends(get_db),
    ):
        ...

    @router.delete("/items/{id}")
    def delete_item(
        id: int,
        current_user = Depends(require_admin),
        db: Session = Depends(get_db),
    ):
        ...
"""

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session


def _get_db_for_dep():
    """Shared DB session factory for auth dependencies."""
    try:
        from packages.core.database.provider import get_storage
        storage = get_storage()          # the shared provider: one engine for the whole process
        with storage.get_session() as db:
            yield db
    except ImportError:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()


def require_api_user(request: Request, db: Session = Depends(_get_db_for_dep)):
    """
    FastAPI dependency: resolve authenticated user from any of:
      1. Session cookie  (strada_session) — existing HTML/API flows
      2. Authorization: Bearer <jwt>      — JWT access token (AUTH-01)
      3. X-API-Key: <raw_key>             — Personal API key (AUTH-01)

    Raises HTTP 401 if none of the above yield a valid user.
    Returns the User ORM object.
    """
    from core.models import User

    # ── 1. Bearer JWT ──────────────────────────────────────────────────────
    auth_header = request.headers.get("Authorization", "")
    if auth_header.startswith("Bearer "):
        token = auth_header[7:].strip()
        from packages.core.auth.jwt_service import validate_jwt
        payload = validate_jwt(token)
        if payload:
            try:
                user_id = int(payload["sub"])
            except (KeyError, ValueError):
                raise HTTPException(
                    status_code=401,
                    detail={"code": "invalid_token", "message": "Malformed JWT payload"},
                )
            user = db.query(User).filter(User.id == user_id, User.active == True).first()
            if user:
                return user
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_token", "message": "JWT token invalid or expired"},
        )

    # ── 2. X-API-Key ──────────────────────────────────────────────────────
    api_key_header = request.headers.get("X-API-Key", "")
    if api_key_header:
        from packages.core.auth.jwt_service import resolve_user_from_api_key
        user = resolve_user_from_api_key(db, api_key_header.strip())
        if user:
            return user
        raise HTTPException(
            status_code=401,
            detail={"code": "invalid_api_key", "message": "API key invalid, revoked, or expired"},
        )

    # ── 3. Session cookie (existing flow) ─────────────────────────────────
    from core.auth import SESSION_COOKIE, get_session_user_id
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthenticated", "message": "Authentication required"},
        )

    user_id = get_session_user_id(token)
    if not user_id:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthenticated", "message": "Session expired or invalid"},
        )

    user = db.query(User).filter(User.id == user_id, User.active == True).first()
    if not user:
        raise HTTPException(
            status_code=401,
            detail={"code": "unauthenticated", "message": "User not found or inactive"},
        )

    return user


def require_admin(current_user=Depends(require_api_user)):
    """
    FastAPI dependency: require authenticated user with admin role.
    Raises HTTP 403 if user is not an admin.
    """
    if current_user.role != "admin":
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Admin role required"},
        )
    return current_user


def require_analyst_or_admin(current_user=Depends(require_api_user)):
    """
    FastAPI dependency: require authenticated user with analyst, semantic_engineer,
    or admin role. Raises HTTP 403 if user is viewer-only.

    semantic_engineer is included here because this dependency gates vocabulary
    and quality endpoints that are the semantic_engineer's primary domain.
    """
    if current_user.role not in ("admin", "analyst", "semantic_engineer"):
        raise HTTPException(
            status_code=403,
            detail={"code": "forbidden", "message": "Analyst, Semantic Engineer or admin role required"},
        )
    return current_user


def require_project_member(min_role: str = "readonly"):
    """
    FastAPI dependency factory: checks that the current user
    is a member of the project with a minimum role.

    Usage dans un routeur :
        @router.get("/{project_id}/items")
        def list_items(
            project_id: int,
            current_user = Depends(require_project_member()),
            db: Session = Depends(get_db),
        ): ...

    L'admin STRADA (user.role == 'admin') bypasse le check membership.
    Raises HTTP 403 if not a member or role insufficient.
    """

    def _dependency(
        request: Request,
        current_user=Depends(require_api_user),
        db: "Session" = Depends(_get_db_for_dep),
    ):
        # Admin STRADA — full access without membership check
        if getattr(current_user, "role", None) == "admin":
            return current_user

        # Extract project_id from path params
        project_id = request.path_params.get("project_id")
        if project_id is None:
            raise HTTPException(
                status_code=400,
                detail={"code": "missing_project_id", "message": "project_id required"},
            )
        try:
            project_id = int(project_id)
        except (ValueError, TypeError):
            raise HTTPException(status_code=400, detail={"code": "invalid_project_id"})

        from core.auth import get_project_role
        ROLE_ORDER = {"admin": 4, "analyst": 3, "semantic_engineer": 2, "readonly": 1}
        role = get_project_role(db, current_user, project_id)
        if role is None:
            raise HTTPException(
                status_code=403,
                detail={"code": "not_project_member", "message": "Access to this project is not authorised."},
            )
        if ROLE_ORDER.get(role, 0) < ROLE_ORDER.get(min_role, 1):
            raise HTTPException(
                status_code=403,
                detail={"code": "insufficient_role",
                        "message": f"Role '{role}' is insufficient — '{min_role}' required."},
            )
        return current_user

    return _dependency


def require_admin_or_project_admin(
    request: Request,
    current_user=Depends(require_api_user),
    db: "Session" = Depends(_get_db_for_dep),
):
    """
    FastAPI dependency : accepte soit un admin STRADA global,
    or a project admin ('admin' role in ProjectMember).
    Raises HTTP 403 otherwise.
    """
    # Admin STRADA global
    if getattr(current_user, "role", None) == "admin":
        return current_user

    # Project admin
    project_id = request.path_params.get("project_id")
    if project_id is not None:
        try:
            project_id = int(project_id)
            from core.auth import get_project_role
            if get_project_role(db, current_user, project_id) == "admin":
                return current_user
        except (ValueError, TypeError):
            pass

    raise HTTPException(
        status_code=403,
        detail={"code": "forbidden", "message": "STRADA admin or project admin required."},
    )
