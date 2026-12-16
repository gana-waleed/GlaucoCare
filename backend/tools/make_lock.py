"""Write requirements.lock: the exact version of every installed package, with the SHA-256 of its files.

    python tools/make_lock.py            rewrite requirements.lock from this environment
    python tools/make_lock.py --check    exit 1 if requirements.lock does not match this environment

With hashes in the file, pip refuses a package whose bytes differ from the ones that were tested.
The hashes are read from PyPI and cover the wheels for Python 3.12 on Windows, Linux and macOS,
so the same file installs on a laptop and on the CI runner. Install it with:

    pip install --only-binary :all: --require-hashes -r requirements.lock
"""
import os
import re
import subprocess
import sys

import httpx

BACKEND = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
LOCK = os.path.join(BACKEND, "requirements.lock")
HEADER = ("# Written by tools/make_lock.py. Do not edit by hand.\n"
          "# pip install --only-binary :all: --require-hashes -r requirements.lock\n")


def installed() -> list[tuple[str, str]]:
    out = subprocess.run([sys.executable, "-m", "pip", "freeze", "--disable-pip-version-check"],
                         capture_output=True, text=True, check=True).stdout
    pins = []
    for line in out.splitlines():
        m = re.fullmatch(r"([A-Za-z0-9_.\-]+)==([A-Za-z0-9_.!+\-]+)", line.strip())
        if not m:
            raise SystemExit(f"cannot lock a package that is not pinned to a released version: {line!r}")
        pins.append((m.group(1), m.group(2)))
    return sorted(pins, key=lambda p: p[0].lower())


def fits_python_312(filename: str) -> bool:
    """A wheel is name-version-python-abi-platform.whl. Can CPython 3.12 install this one?"""
    python, abi = filename[:-4].split("-")[-3:-1]
    for tag in python.split("."):
        if tag in ("py3", "cp312"):
            return True
        m = re.fullmatch(r"cp3(\d+)", tag)
        if m and abi == "abi3" and int(m.group(1)) <= 12:      # built once for this Python version and every later one
            return True
    return False


def wheel_hashes(client: httpx.Client, name: str, version: str) -> list[str]:
    r = client.get(f"https://pypi.org/pypi/{name}/{version}/json")
    r.raise_for_status()
    wheels = [f for f in r.json()["urls"] if f["packagetype"] == "bdist_wheel" and not f.get("yanked")]
    fits = [f for f in wheels if fits_python_312(f["filename"])]
    if not fits:
        raise SystemExit(f"{name}=={version} has no wheel for Python 3.12 on PyPI")
    pure = any(f["filename"].endswith("-none-any.whl") for f in fits)
    for platform in ("win_amd64", "x86_64"):
        if not pure and not any(platform in f["filename"] for f in fits):
            raise SystemExit(f"{name}=={version} has no Python 3.12 wheel for {platform}")
    return sorted({f["digests"]["sha256"] for f in fits})


def build() -> str:
    lines = [HEADER]
    with httpx.Client(timeout=30, headers={"User-Agent": "make_lock"}) as client:
        for name, version in installed():
            hashes = wheel_hashes(client, name, version)
            lines.append(f"{name}=={version} \\\n" + " \\\n".join(f"    --hash=sha256:{h}" for h in hashes) + "\n")
    return "".join(lines)


if __name__ == "__main__":
    text = build()
    if "--check" in sys.argv:
        current = open(LOCK, encoding="utf-8").read() if os.path.exists(LOCK) else ""
        if current.replace("\r\n", "\n") != text:
            raise SystemExit("requirements.lock does not match this environment: run python tools/make_lock.py")
        print("requirements.lock is up to date")
    else:
        with open(LOCK, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"wrote requirements.lock: {text.count('==')} packages, {text.count('--hash=')} hashes")
