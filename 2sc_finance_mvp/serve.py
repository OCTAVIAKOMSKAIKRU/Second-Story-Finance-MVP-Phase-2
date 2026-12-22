"""Production entry point: runs main.py inside Streamlit's ASGI app (st.App) so the service can add what a proxy
would otherwise add. Run with:  streamlit run serve.py

- Streamlit serves its static files (about 3 MB of JavaScript, CSS and fonts on a first visit) uncompressed and
  expects a proxy in front to compress them. Cloud Run has none, so StaticGZip compresses /static/ here. Those files
  are content-hashed and cached by browsers for a year, so each phone pays for them once.
- Later phases mount the API alongside Streamlit through st.App's routes.
"""
import streamlit as st
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware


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


app = st.App("main.py", middleware=[Middleware(StaticGZip)])
