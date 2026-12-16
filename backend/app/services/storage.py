"""File storage for fundus photographs and heat maps, and short-lived signed links to them.

The files sit in a folder on the server (settings.storage_dir). A file is
never served by its name alone: the API hands out a link that carries an
expiry time and a signature, and GET /files/... checks both. Whoever holds a
valid link can fetch that one file until it expires; nobody can build a link
without the server's secret. This is the same idea as the signed URLs of a
cloud object store, which this module can later be swapped for.
"""
import hashlib
import hmac
import os
import re
import time
from datetime import datetime, timezone

# Keys are made by the server only, never from user input. This pattern is a second lock.
KEY = re.compile(r"^(scans|heatmaps)/[0-9a-f-]{36}(/[0-9a-f-]{36})?\.(jpg|png)$")
SIGNATURE = re.compile(r"^[0-9a-f]{64}$")
MEDIA = {"jpg": "image/jpeg", "png": "image/png"}


class Storage:
    def __init__(self, root: str, secret: str, ttl_seconds: int):
        self.root = os.path.abspath(root)
        # A separate key for file links, derived from the main secret, so a file
        # signature can never be mistaken for (or reused as) an access token.
        self._key = hmac.new(secret.encode(), b"glaucocare file links", hashlib.sha256).digest()
        self.ttl = ttl_seconds
        os.makedirs(self.root, exist_ok=True)

    def _path(self, key: str) -> str:
        if not KEY.match(key):
            raise ValueError(f"bad storage key: {key!r}")
        return os.path.join(self.root, *key.split("/"))

    def put(self, key: str, data: bytes) -> None:
        path = self._path(key)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)             # the file appears complete or not at all

    def get(self, key: str) -> bytes:
        with open(self._path(key), "rb") as f:
            return f.read()

    def _sign(self, key: str, expires: int) -> str:
        return hmac.new(self._key, f"{key}:{expires}".encode(), hashlib.sha256).hexdigest()

    def signed_url(self, base: str, key: str) -> tuple[str, datetime]:
        expires = int(time.time()) + self.ttl
        url = f"{base}/files/{key}?exp={expires}&sig={self._sign(key, expires)}"
        return url, datetime.fromtimestamp(expires, timezone.utc)

    def check(self, key: str, expires: int, signature: str) -> bool:
        if not KEY.match(key) or not SIGNATURE.match(signature) or expires < time.time():
            return False
        return hmac.compare_digest(self._sign(key, expires), signature)
