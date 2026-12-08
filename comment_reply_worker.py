"""Daily unattended comment-reply draft worker. It never publishes replies."""
from __future__ import annotations
import logging, os
from googleapiclient.discovery import build
from core.comments.auto_drafts import generate_safe_comment_reply_drafts
from core.persistent_store import SupabasePersistentStore
from worker import _cipher, _get_owner_credentials
from youtube_analytics_connector import CHANNEL_ID

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("youtube-strategist.comment-drafts")

def _ai_secrets() -> dict:
    return {
        "ai": {
            "provider": os.getenv("AI_PROVIDER", "gemini"),
            "allow_model_fallbacks": os.getenv("AI_ALLOW_MODEL_FALLBACKS", "true"),
            "allow_cross_provider_fallback": os.getenv("AI_ALLOW_CROSS_PROVIDER_FALLBACK", "true"),
            "generation": {"max_output_tokens": 500, "temperature": 0.2, "json_mode": True},
        },
        "gemini": {
            "api_key": os.getenv("GEMINI_API_KEY", ""),
            "comment_model": os.getenv("GEMINI_COMMENT_MODEL", "gemini-3.1-flash-lite"),
            "comment_fallback_models": [x.strip() for x in os.getenv("GEMINI_COMMENT_FALLBACK_MODELS", "gemini-3.5-flash-lite,gemini-3.8-flash").split(",") if x.strip()],
        },
        "groq": {
            "api_key": os.getenv("GROQ_API_KEY", ""),
            "model": os.getenv("GROQ_COMMENT_MODEL", "openai/gpt-oss-20b"),
            "fallback_models": [x.strip() for x in os.getenv("GROQ_COMMENT_FALLBACK_MODELS", "").split(",") if x.strip()],
        },
        "openrouter": {
            "api_key": os.getenv("OPENROUTER_API_KEY", ""),
            "enabled": os.getenv("OPENROUTER_ENABLED", "false"),
            "allow_private_data": os.getenv("OPENROUTER_ALLOW_PRIVATE_DATA", "false"),
        },
        "SUPABASE_URL": os.getenv("SUPABASE_URL", ""),
        "SUPABASE_SERVICE_ROLE_KEY": os.getenv("SUPABASE_SERVICE_ROLE_KEY", ""),
        "AI_USAGE_BUDGET_ENABLED": "true",
        "AI_USAGE_BUDGET_FAIL_CLOSED": "true",
        "AI_USAGE_BUDGET_TIMEZONE": "Asia/Kolkata",
    }

def main() -> int:
    url, key = os.environ["SUPABASE_URL"], os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    root = SupabasePersistentStore.worker_client(url, key)
    cipher, secrets = _cipher(os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"]), _ai_secrets()
    owners = root._request("GET", "owner_oauth_credentials", params={
        "purpose": "eq.youtube", "revoked": "eq.false", "select": "owner_key",
        "order": "updated_at.desc", "limit": "100",
    })
    seen, staged_total, errors_total = set(), 0, 0
    for row in owners or []:
        owner = str(row.get("owner_key") or "").strip()
        if not owner or owner in seen:
            continue
        seen.add(owner)
        store = SupabasePersistentStore.worker_client(url, key)
        store.owner_key = owner
        try:
            credentials = _get_owner_credentials(store, owner, cipher)
            youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
            channels = youtube.channels().list(part="id", mine=True).execute().get("items") or []
            if not channels or str(channels[0].get("id") or "") != CHANNEL_ID:
                log.warning("Skipping owner %s: channel identity mismatch.", owner[:10])
                continue
            result = generate_safe_comment_reply_drafts(
                youtube, store, secrets,
                limit=int(os.getenv("COMMENT_DRAFTS_PER_RUN", "5")),
                scan_limit=int(os.getenv("COMMENT_DRAFT_SCAN_LIMIT", "300")),
                max_age_days=7,
            )
            staged_total += int(result.get("staged") or 0)
            errors_total += int(result.get("errors") or 0)
            log.info("Comment draft scan owner=%s scanned=%s staged=%s existing=%s unsafe=%s errors=%s",
                owner[:10], result.get("scanned_count"), result.get("staged"),
                result.get("skipped_existing"), result.get("skipped_unsafe"), result.get("errors"))
        except Exception:
            errors_total += 1
            log.exception("Comment draft generation failed for owner %s.", owner[:10])
    log.info("Daily comment draft worker finished: staged=%s errors=%s", staged_total, errors_total)
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
