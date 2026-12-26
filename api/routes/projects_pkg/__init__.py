"""
api.routes.projects_pkg — Project routes, split by domain.

Sub-modules register their endpoints on the shared router defined in _shared.py.
"""

from api.routes.projects_pkg._shared import api_router, router  # noqa: F401

import api.routes.projects_pkg.core         # noqa: F401
import api.routes.projects_pkg.archive      # noqa: F401
import api.routes.projects_pkg.citizenship  # noqa: F401
import api.routes.projects_pkg.workspace    # noqa: F401
import api.routes.projects_pkg.dashboard    # noqa: F401
import api.routes.projects_pkg.analytics    # noqa: F401

__all__ = ["router", "api_router"]
