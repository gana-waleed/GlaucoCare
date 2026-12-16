"""Refuse request bodies that are too large, before the application stores them.

Without this, the framework would receive and store a whole upload (of any
size, from anyone, signed in or not) before the route's own 15 MB check ran.

Two guards:
  1. a declared Content-Length over the limit is refused before the application sees the request;
  2. a body sent without a declared length is counted as it arrives. At the limit the
     application is told the client has gone, whatever it then tries to answer is dropped,
     and this middleware answers 413 itself.

Before answering, the rest of the body is read and thrown away (never stored), up to four
times the limit. A client that is only a little over, such as a doctor with a 20 MB
photograph, therefore receives the 413 and can show "too large". Without that step the
server would hang up while the client was still sending and the client would see a
network error instead. Beyond four times the limit the connection is simply closed.

A reverse proxy in front of the server should carry the same limit; this is
the application's own lock, not a replacement for that one.
"""
import json
import secrets

from app.core.config import API_PREFIX

DRAIN_FACTOR = 4


class BodyLimit:
    def __init__(self, app, json_limit: int, upload_limit: int):
        self.app, self.json_limit, self.upload_limit = app, json_limit, upload_limit

    def _limit(self, scope) -> tuple[int, str, str]:
        path = scope["path"]
        if scope["method"] == "POST" and path.startswith(f"{API_PREFIX}/patients/") and path.endswith("/scans"):
            return self.upload_limit, "file_too_large", "The image is too large."
        return self.json_limit, "request_too_large", "The request body is too large."

    @staticmethod
    async def _drain(receive, already: int, cap: int) -> bool:
        """Read and discard what is left of the body. False when it is longer than the cap."""
        seen = already
        while seen <= cap:
            event = await receive()
            if event["type"] != "http.request":
                return True
            seen += len(event.get("body", b""))
            if not event.get("more_body"):
                return True
        return False

    @staticmethod
    async def _refuse(send, code: str, message: str, close: bool) -> None:
        request_id = "req_" + secrets.token_hex(8)
        body = json.dumps({"error": {"code": code, "message": message}, "request_id": request_id}).encode()
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()),
                   (b"x-request-id", request_id.encode())]
        if close:
            headers.append((b"connection", b"close"))
        await send({"type": "http.response.start", "status": 413, "headers": headers})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        limit, code, message = self._limit(scope)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            drained = int(declared) <= DRAIN_FACTOR * limit and await self._drain(receive, 0, DRAIN_FACTOR * limit)
            return await self._refuse(send, code, message, close=not drained)

        seen, over, ended, started = 0, False, False, False

        async def counted():
            nonlocal seen, over, ended
            if over:
                return {"type": "http.disconnect"}
            event = await receive()
            if event["type"] == "http.request":
                seen += len(event.get("body", b""))
                ended = not event.get("more_body")
                if seen > limit:
                    over = True
                    return {"type": "http.disconnect"}
            return event

        async def guarded(event):
            nonlocal started
            if over:
                return                      # the application's answer to a cut-off body is not sent
            if event["type"] == "http.response.start":
                started = True
            await send(event)

        try:
            await self.app(scope, counted, guarded)
        except Exception:
            if not over:
                raise
        if over and not started:
            drained = ended or await self._drain(receive, seen, DRAIN_FACTOR * limit)
            await self._refuse(send, code, message, close=not drained)
