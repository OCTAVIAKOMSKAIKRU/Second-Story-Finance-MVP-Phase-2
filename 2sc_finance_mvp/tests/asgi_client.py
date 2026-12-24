"""A minimal in-process client for ASGI apps, so API tests need no extra package (Starlette's TestClient needs httpx)."""
import asyncio
import json
import uuid


class Reply:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        return json.loads(self.body)


def call(app, method, path, body=b"", headers=None, query="", length=True):
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if length and not any(k == b"content-length" for k, _ in hdrs):
        hdrs.append((b"content-length", str(len(body)).encode()))
    scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "scheme": "https",
             "path": path, "raw_path": path.encode(), "root_path": "", "query_string": query.encode(), "headers": hdrs,
             "server": ("testserver", 443), "client": ("127.0.0.1", 50000)}
    sent, out = False, []

    async def run():
        done = asyncio.Event()   # a browser disconnects only after the whole response arrived

        async def receive():
            nonlocal sent
            if sent:
                await done.wait()
                return {"type": "http.disconnect"}
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}

        async def send(msg):
            out.append(msg)
            if msg["type"] == "http.response.body" and not msg.get("more_body"):
                done.set()

        await app(scope, receive, send)

    asyncio.run(run())
    start = next(m for m in out if m["type"] == "http.response.start")
    headers_out = {}
    for k, v in start.get("headers", []):
        headers_out.setdefault(k.decode().lower(), []).append(v.decode())
    return Reply(start["status"], headers_out, b"".join(m.get("body", b"") for m in out if m["type"] == "http.response.body"))


def as_json(data, headers=None):
    return dict(body=json.dumps(data).encode(), headers={"content-type": "application/json", **(headers or {})})


def multipart(files, fields=None, headers=None):
    """files: {field: (file name, bytes)}; fields: {name: text}."""
    b = uuid.uuid4().hex
    parts = []
    for k, v in (fields or {}).items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for k, (name, data) in files.items():
        parts.append(f'--{b}\r\nContent-Disposition: form-data; name="{k}"; filename="{name}"\r\n'
                     f'Content-Type: application/octet-stream\r\n\r\n'.encode() + data + b"\r\n")
    body = b"".join(parts) + f"--{b}--\r\n".encode()
    return dict(body=body, headers={"content-type": f"multipart/form-data; boundary={b}", **(headers or {})})
