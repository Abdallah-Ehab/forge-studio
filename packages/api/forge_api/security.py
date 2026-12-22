"""Reject requests that a website in the user's browser could have caused."""

import json
import os
from collections.abc import Iterable
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_NAMES = {"127.0.0.1", "localhost", "::1"}
DEV_ORIGINS = ("http://localhost:5173", "http://127.0.0.1:5173")  # the Vite dev server


def _hostname(netloc: str) -> str | None:
    if any(c in netloc for c in "@/?#\\"):
        return None
    try:
        return urlsplit(f"//{netloc}").hostname
    except ValueError:
        return None


class LocalOnlyMiddleware:
    """Checks `Host` (against DNS rebinding) and `Origin` (against cross-site requests).

    It wraps the whole app, so WebSockets and mounted apps such as `/mcp` are covered too. Clients that
    aren't browsers send no Origin and are let through.
    """

    def __init__(self, app: ASGIApp, extra_origins: Iterable[str] = ()) -> None:
        self.app = app
        env = os.environ.get("FORGE_ALLOWED_ORIGINS", "").split(",")
        self.origins = {*DEV_ORIGINS, *extra_origins, *(o.strip() for o in env if o.strip())}

    def _origin_allowed(self, origin: str, host: str, path: str) -> bool:
        if origin in self.origins or origin == f"http://{host}":
            return True
        # /mcp can't approve a gate, so other local apps may use it.
        is_mcp = path == "/mcp" or path.startswith("/mcp/")
        scheme, _, netloc = origin.partition("://")
        return is_mcp and scheme in ("http", "https") and _hostname(netloc) in LOCAL_NAMES

    def _problem(self, scope: Scope) -> str | None:
        headers = [(k.decode("latin-1"), v.decode("latin-1")) for k, v in scope["headers"]]
        hosts = [v for k, v in headers if k == "host"]
        if len(hosts) != 1 or _hostname(hosts[0]) not in LOCAL_NAMES:
            return "unexpected Host header"
        for origin in (v for k, v in headers if k == "origin"):
            if not self._origin_allowed(origin, hosts[0], scope["path"]):
                return "unexpected Origin header"
        return None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        problem = self._problem(scope) if scope["type"] in ("http", "websocket") else None
        if problem is None:
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await receive()
            await send({"type": "websocket.close", "code": 1008, "reason": problem})
        else:
            body = json.dumps({"code": "Forbidden", "message": problem, "details": {}}).encode()
            headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]
            await send({"type": "http.response.start", "status": 403, "headers": headers})
            await send({"type": "http.response.body", "body": body})
