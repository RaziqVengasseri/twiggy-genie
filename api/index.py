"""Vercel entry point: exposes the FastAPI app (REST API, /mcp and the Genie chat) as one Python function.

Static frontend files are served by Vercel from frontend/dist (see vercel.json).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.main import app  # noqa: E402,F401
