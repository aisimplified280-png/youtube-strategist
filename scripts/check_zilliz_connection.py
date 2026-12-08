"""Manual Zilliz connectivity check. Requires ZILLIZ_CLOUD_URI and ZILLIZ_CLOUD_TOKEN."""
import json
import sys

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
