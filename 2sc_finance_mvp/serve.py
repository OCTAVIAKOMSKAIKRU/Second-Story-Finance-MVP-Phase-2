"""Production entry point: runs main.py inside Streamlit's ASGI app (st.App) so the service can add what a proxy
would otherwise add. Run with:  streamlit run serve.py

- Streamlit serves its static files (about 3 MB of JavaScript, CSS and fonts on a first visit) uncompressed and
  expects a proxy in front to compress them. Cloud Run has none, so StaticGZip compresses /static/ here. Those files
  are content-hashed and cached by browsers for a year, so each phone pays for them once.
- The API (api/app.py) is mounted at /api/v1, beside the Streamlit app, in the same process and connection pool.
- The phone web app (webapp.py, files in web/app/) is mounted at /app; it uses only the API.
"""
import streamlit as st
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Mount

from logic import diagnostics
diagnostics.install()   # internal testing only (SS_DIAGNOSTICS=1); does nothing otherwise
from api.app import api
from webapp import web_app


# Formats that are already compressed: gzip would spend CPU and save nothing.
PRECOMPRESSED = (".woff2", ".woff", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".gz", ".br")


class StaticGZip:
    """Gzip /static/ text files (JavaScript, CSS, SVG, maps); fonts, images, the websocket and every other path pass
    through untouched."""

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024, compresslevel=6)

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and path.startswith("/static/") and not path.lower().endswith(PRECOMPRESSED):
            await self.gzip(scope, receive, send)
        else:
            await self.app(scope, receive, send)


app = st.App("main.py", routes=[Mount("/api/v1", app=api), Mount("/app", app=web_app)], middleware=[Middleware(StaticGZip)])
