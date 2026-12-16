"""Check the request-size limits against a running server, over a real network connection.

    python scripts/live_limits.py 8001

The automated tests talk to the application in memory, where a refused upload
always gets its answer back. Over a real connection a server that answers
before the client has finished sending can make the client see a network
error instead. This script checks what a real client sees.
"""
import os
import sys
import time

import httpx

ROOT = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
def local_port() -> int:
    """The port of the development server on this machine. A number and nothing else, so the
    address this script calls cannot be pointed at another host."""
    text = sys.argv[1] if len(sys.argv) > 1 else "8000"
    if not text.isdecimal() or not 1 <= int(text) <= 65535:
        raise SystemExit("the port must be a number between 1 and 65535")
    port = int(text)
    return port


B = f"http://127.0.0.1:{local_port()}/api/v1"
UPLOAD = B + "/patients/00000000-0000-4000-8000-000000000000/scans"
failed = []


def stored():
    return sum(len(files) for _, _, files in os.walk(os.path.join(ROOT, "data", "storage")))


def attempt(label, want, send):
    start = time.time()
    try:
        r = send()
        got = (r.status_code, r.json()["error"]["code"])
    except httpx.HTTPError as e:
        got = ("connection closed", type(e).__name__)
    ok = got == want if isinstance(want, tuple) else got[0] == want
    if not ok:
        failed.append(label)
    print(f"{'ok  ' if ok else 'FAIL'} {label}: {got} in {time.time() - start:.2f} s" + ("" if ok else f"  (wanted {want})"))


def upload(megabytes):
    return lambda: httpx.post(UPLOAD, files={"file": ("x.jpg", b"\0" * (megabytes * 1024 * 1024))},
                              data={"eye": "right"}, timeout=60)


def chunked(megabytes):
    def body():                 # a well-formed multipart body, sent in pieces with no Content-Length
        yield b'--x\r\nContent-Disposition: form-data; name="file"; filename="x.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'
        for _ in range(megabytes):
            yield b"\0" * (1024 * 1024)
        yield b"\r\n--x--\r\n"
    return lambda: httpx.post(UPLOAD, content=body(), headers={"Content-Type": "multipart/form-data; boundary=x"}, timeout=60)


before = stored()
attempt("20 MB photograph, no token", (413, "file_too_large"), upload(20))
attempt("60 MB photograph, no token", (413, "file_too_large"), upload(60))
attempt("300 MB upload, no token", "connection closed", upload(300))
attempt("20 MB with no declared length", (413, "file_too_large"), chunked(20))
attempt("300 KB of JSON to sign-in", (413, "request_too_large"),
        lambda: httpx.post(B + "/auth/login", content=b'{"email": "' + b"a" * 300_000 + b'"}',
                           headers={"Content-Type": "application/json"}))
attempt("a normal sign-in attempt still works", (401, "invalid_credentials"),
        lambda: httpx.post(B + "/auth/login", json={"email": "nobody@example.com", "password": "x" * 20}))
attempt("a 1 MB upload with no token reaches the sign-in check", (401, "unauthorized"), upload(1))
attempt("odd signature on a file link", (404, "not_found"),
        lambda: httpx.get(B + "/files/heatmaps/00000000-0000-0000-0000-000000000000.png?exp=9999999999&sig=%C3%A9"))
print("files in storage before and after:", before, stored())
if before != stored():
    failed.append("storage changed")
print("health:", httpx.get(B + "/health").json()["status"])
print("\nALL OK" if not failed else f"\n{len(failed)} FAILED: {failed}")
sys.exit(1 if failed else 0)
