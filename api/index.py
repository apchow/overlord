import os
import shutil
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")

# On Vercel the deployed code folder is read-only and only /tmp can be written, so the
# SQLite databases, receipts, exports, inbox and editable policies live there instead.
# /tmp is per-instance and is wiped on cold starts; set DATABASE_URL to a hosted Postgres
# for data that has to persist.
if os.environ.get("VERCEL") and not os.environ.get("OVERLORD_WORKSPACE_DIR"):
    _workspace = Path("/tmp/overlord-workspace")
    _workspace.mkdir(parents=True, exist_ok=True)
    os.environ["OVERLORD_WORKSPACE_DIR"] = str(_workspace)
    if not os.environ.get("OVERLORD_POLICIES_FILE"):
        _policies = _workspace / "policies.json"
        if not _policies.exists():
            shutil.copyfile(ROOT_DIR / "policies.json", _policies)
        os.environ["OVERLORD_POLICIES_FILE"] = str(_policies)

import gradio as gr  # noqa: E402
from fastapi import FastAPI  # noqa: E402

from app import demo  # noqa: E402

fastapi_app = FastAPI(title="Project Overlord // Financial Defense Engine")


@fastapi_app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "project-overlord"}


app = gr.mount_gradio_app(fastapi_app, demo, path="/")
