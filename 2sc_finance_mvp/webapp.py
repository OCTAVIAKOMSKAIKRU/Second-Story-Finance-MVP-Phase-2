"""The phone web app (Phase 2), served at /app beside the API and the Streamlit app.

- Plain HTML, CSS and JavaScript in web/app/: no framework, no build step, no font download (system fonts), so a
  first visit costs a few kilobytes and the app stays readable on a slow or capped connection.
- It talks only to /api/v1 on the same origin. The session lives in the API's HttpOnly cookie; the page never stores
  a token.
- Strict headers: the page may load only its own files and call only its own origin (Content-Security-Policy), may
  not be framed, sends no referrer, and may use passkeys only for itself.
- Files are revalidated on each visit (ETag), so an unchanged file costs a 304 and no body.
"""
import os

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import FileResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import NotModifiedResponse, StaticFiles

ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web", "app")

HEADERS = {
    "content-security-policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                               "connect-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-frame-options": "DENY",
    "permissions-policy": "publickey-credentials-create=(self), publickey-credentials-get=(self), camera=(), "
                          "microphone=(), geolocation=()",
    "cross-origin-opener-policy": "same-origin",
    "cache-control": "no-cache",
}


class SecurityHeaders:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                have = {k.lower() for k, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [
                    (k.encode(), v.encode()) for k, v in HEADERS.items() if k.encode() not in have]
            await send(message)
        await self.app(scope, receive, send_with_headers)


def _file(path, media_type=None):
    """One file, revalidated like the StaticFiles mount: an unchanged file is a 304 with no body. A bare FileResponse
    ignores If-None-Match, so the page, colours and logo used to download in full on every visit."""
    async def handler(request):
        response = FileResponse(path, media_type=media_type, stat_result=os.stat(path))
        if StaticFiles.is_not_modified(None, response.headers, request.headers):
            return NotModifiedResponse(response.headers)
        return response
    return handler


web_app = Starlette(
    routes=[
        Route("/", _file(os.path.join(WEB, "index.html"), "text/html; charset=utf-8")),
        Route("/tokens.css", _file(os.path.join(ROOT, "ui", "web", "tokens.css"), "text/css; charset=utf-8")),
        Route("/logo.svg", _file(os.path.join(ROOT, "assets", "logo-stacked.svg"), "image/svg+xml")),
        Mount("/", app=StaticFiles(directory=WEB)),
    ],
    middleware=[Middleware(SecurityHeaders), Middleware(GZipMiddleware, minimum_size=512, compresslevel=6)],
)
