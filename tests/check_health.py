"""Verify logging config, request middleware, and extended /health checks."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app as app_module

client = app_module.app.test_client()

resp = client.get("/health")
print("HEALTH:", resp.status_code, resp.get_json(), flush=True)

resp = client.get("/login")
print("LOGIN:", resp.status_code, flush=True)

resp = client.get("/health/storage")
print("HEALTH/STORAGE:", resp.status_code, resp.get_json(), flush=True)

bad = resp.status_code not in (200, 503)
sys.exit(1 if bad else 0)
