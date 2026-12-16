"""Start the development server from any folder.

    .venv\\Scripts\\python.exe run_dev.py            # http://localhost:8000/api/v1/docs
    .venv\\Scripts\\python.exe run_dev.py 8010       # another port

Run scripts/init_dev.py once first: it writes .env and creates the demo accounts.
"""
import os
import sys

import uvicorn

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)                 # .env and the SQLite file are found relative to the project folder
sys.path.insert(0, ROOT)

if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    # 127.0.0.1 only: the development server is not reachable from other machines.
    uvicorn.run("app.main:app", factory=True, host="127.0.0.1", port=port)
