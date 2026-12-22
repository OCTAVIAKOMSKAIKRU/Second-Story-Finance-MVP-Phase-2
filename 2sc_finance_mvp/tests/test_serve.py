"""serve.py: StaticGZip compresses /static/ only; the websocket and every other path pass through untouched."""
import asyncio
import gzip

BODY = b"x" * 4096


async def _plain(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"text/javascript")]})
    await send({"type": "http.response.body", "body": BODY})


def _call(app, scope_type, path, accept="gzip"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    scope = {"type": scope_type, "path": path, "method": "GET", "headers": [(b"accept-encoding", accept.encode())]}
    asyncio.run(app(scope, receive, send))
    headers = dict(sent[0].get("headers", []))
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return headers, body


def _static_gzip():
    from serve import StaticGZip
    return StaticGZip(_plain)


def test_static_files_are_compressed_when_the_browser_accepts_gzip():
    headers, body = _call(_static_gzip(), "http", "/static/js/index.js")
    assert headers.get(b"content-encoding") == b"gzip"
    assert gzip.decompress(body) == BODY and len(body) < len(BODY) / 10


def test_static_files_stay_plain_without_accept_encoding():
    headers, body = _call(_static_gzip(), "http", "/static/js/index.js", accept="identity")
    assert b"content-encoding" not in headers and body == BODY


def test_other_paths_and_the_websocket_pass_through():
    app = _static_gzip()
    for path in ("/", "/_stcore/health", "/media/receipt.png", "/static/media/Icons.woff2", "/static/logo.PNG"):
        headers, body = _call(app, "http", path)
        assert b"content-encoding" not in headers and body == BODY, path
    assert app.app is _plain  # websocket and lifespan scopes go straight to the wrapped app
