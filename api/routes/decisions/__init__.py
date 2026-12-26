"""
api.routes.decisions — Decision Core routes, split by domain.

Sub-modules register their endpoints on the shared router defined in _shared.py.
Import order matters: _shared must be first so router exists before other
modules reference it.
"""

from api.routes.decisions._shared import router  # noqa: F401 — defines the router

# Each import below registers its @router.* endpoints as a side-effect
import api.routes.decisions.cases    # noqa: F401
import api.routes.decisions.causal   # noqa: F401
import api.routes.decisions.brief    # noqa: F401
import api.routes.decisions.triage   # noqa: F401
import api.routes.decisions.options  # noqa: F401
import api.routes.decisions.reviews  # noqa: F401
import api.routes.decisions.tasks    # noqa: F401

__all__ = ["router"]
