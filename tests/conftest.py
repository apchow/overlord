"""Test bootstrap.

``app`` calls ``load_dotenv()`` at import time, so a developer's local ``.env`` (with a live
Gemini key) would otherwise pull real network calls and real model wording into the suite.
Assertions here describe the deterministic fallback path, so the suite pins itself offline
before any test module imports ``app``. ``load_dotenv`` does not override variables that are
already set in the environment, which is what makes this work.
"""
from __future__ import annotations

import os

os.environ["OVERLORD_LIVE_LLM"] = "0"
os.environ.setdefault("GRADIO_ANALYTICS_ENABLED", "False")
