"""Manual Zilliz connectivity check. Requires ZILLIZ_CLOUD_URI and ZILLIZ_CLOUD_TOKEN."""
from __future__ import annotations

import json
import sys
from pathlib import Path

# Running `python scripts/check_zilliz_connection.py` places the scripts/
# directory on sys.path, not the repository root. Add the project root so
# this entry point works consistently in GitHub Actions and local shells.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.zilliz_vector_store import check_zilliz_connection


if __name__ == "__main__":
    try:
        result = check_zilliz_connection()
    except Exception as exc:
        print(json.dumps({
            "connected": False,
            "error_type": type(exc).__name__,
            "message": str(exc)[:300],
        }))
        sys.exit(1)
    print(json.dumps(result, sort_keys=True))
