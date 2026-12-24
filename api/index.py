"""Vercel Python Serverless entrypoint routing all traffic through authenticated wsgi.app."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wsgi import app, application  # noqa: E402,F401
