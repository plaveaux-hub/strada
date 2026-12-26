"""
Route-order guard (invariant 7): a fixed path must never be swallowed by an earlier dynamic route
such as ``/{id}`` — that gives a silent 422 (typed id) or, worse, a wrong answer (string id).
"""
from starlette.routing import Match


def _http_routes(app):
    return [r for r in app.routes if hasattr(r, "methods") and hasattr(r, "path")]


def test_no_fixed_route_is_shadowed_by_an_earlier_dynamic_route(client):
    app = client.app
    routes = _http_routes(app)
    shadowed = []
    for idx, route in enumerate(routes):
        if "{" in route.path:
            continue                                   # only fixed paths can be swallowed
        for method in route.methods - {"HEAD", "OPTIONS"}:
            scope = {"type": "http", "path": route.path, "method": method, "root_path": ""}
            for earlier in routes[:idx]:
                if method in earlier.methods and earlier.matches(scope)[0] == Match.FULL:
                    shadowed.append(f"{method} {route.path}  is swallowed by  {earlier.path}")
                    break
    assert not shadowed, "\n".join(shadowed)
