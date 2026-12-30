"""Independent worker for durable metadata batch jobs.

User-initiated Batch Metadata instructions authorize publication after strict
per-video validation. Separate editor and Channel Strategist approval safeguards
remain independent and unchanged.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import socket
import time
from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet, InvalidToken
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from core.persistent_store import SupabasePersistentStore
from core.metadata.resource import (
    apply_approved_resource_proposal,
    compare_approved_resource_readback,
    fetch_video_resource,
    validate_schedule_recommendation,
)
import youtube_analytics_connector as connector
from strategist_chat import build_batch_metadata_generator
import core.batch_metadata as batch_metadata

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("youtube-strategist-worker")


def _cipher(secret: str) -> Fernet:
    if len(secret) < 32:
        raise RuntimeError("YOUTUBE_STRATEGIST_STATE_SECRET must be at least 32 characters.")
    digest = hashlib.sha256(("ai-simplified-lab-oauth-token-store:" + secret).encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def _get_owner_credentials(store, owner_key: str, cipher: Fernet):
    rows = store._request("GET", "owner_oauth_credentials", params={
        "owner_key": f"eq.{owner_key}", "purpose": "eq.youtube",
        "select": "encrypted_payload,revoked", "limit": "1",
    })
    if not rows or rows[0].get("revoked"):
        raise RuntimeError("YouTube owner OAuth grant is missing or revoked. Reconnect YouTube in the app.")
    try:
        raw = cipher.decrypt(rows[0]["encrypted_payload"].encode("ascii")).decode("utf-8")
        info = json.loads(raw)
        creds = Credentials.from_authorized_user_info(info)
    except (InvalidToken, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError("Stored YouTube OAuth credentials could not be decrypted.") from exc
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        encrypted = cipher.encrypt(creds.to_json().encode("utf-8")).decode("ascii")
        store._request("PATCH", "owner_oauth_credentials", params={
            "owner_key": f"eq.{owner_key}", "purpose": "eq.youtube",
        }, payload={"encrypted_payload": encrypted, "updated_at": datetime.now(timezone.utc).isoformat()},
           prefer="return=minimal")
    if not creds.valid:
        raise RuntimeError("YouTube OAuth credentials are expired. Reconnect YouTube in the app.")
    return creds


def _record_live_metadata_snapshot(store, owner_key: str, video_id: str, snippet: dict, source: str = "worker") -> dict:
    """Record the exact live title/description/tags and return the cooldown decision."""
    rows = store._request("POST", "rpc/record_video_metadata_snapshot", payload={
        "p_owner_key": owner_key,
        "p_video_id": video_id,
        "p_title": snippet.get("title") or "",
        "p_description": snippet.get("description") or "",
        "p_tags": snippet.get("tags") or [],
        "p_source": source,
    })
    if not rows or not isinstance(rows[0], dict):
        raise RuntimeError("Metadata cooldown ledger returned no decision.")
    return rows[0]


def _snapshot_allows_publish(snapshot: dict) -> bool:
    """Fail closed unless a prior baseline is unchanged and the full hold elapsed."""
    return bool(
        isinstance(snapshot, dict)
        and snapshot.get("eligible") is True
        and snapshot.get("is_baseline") is False
        and snapshot.get("changed_since_previous") is False
    )


def _touch_worker_run(store, run_id, **values):
    """Best-effort heartbeat updates; telemetry must never interrupt job processing."""
    if not run_id:
        return
    payload = {"heartbeat_at": datetime.now(timezone.utc).isoformat()}
    payload.update({key: value for key, value in values.items() if key in {
        "status", "jobs_claimed", "finished_at", "last_error",
    }})
    try:
        store._request(
            "PATCH",
            "batch_worker_runs",
            params={"id": f"eq.{run_id}"},
            payload=payload,
            prefer="return=minimal",
        )
    except Exception:
        log.warning("Could not refresh the background worker heartbeat.", exc_info=True)


def _dispatch_approved_work_continuation(store, trigger_source: str = "worker_continuation"):
    """Dispatch another worker run when explicitly approved Discord work remains."""
    pending = False
    for table in ("metadata_editor_audits", "channel_strategy_actions"):
        try:
            rows = store._request("GET", table, params={
                "status": "eq.approved",
                "result->>source": "eq.discord",
                "select": "id",
                "limit": "1",
            })
            if rows:
                pending = True
                break
        except Exception:
            log.exception("Could not check the remaining Discord-approved queue in %s.", table)
            return None

    if not pending:
        return None

    try:
        result = store._request(
            "POST",
            "rpc/request_approved_worker_dispatch",
            payload={"p_trigger_source": trigger_source},
        )
        if isinstance(result, list):
            result = result[0] if result else {}
        status = result.get("status") if isinstance(result, dict) else "unknown"
        log.info(
            "Approved-work continuation dispatch status=%s trigger=%s",
            status or "unknown",
            trigger_source,
        )
        return result
    except Exception:
        # Publishing that already completed remains successful; the watchdog
        # will retry a failed continuation dispatch on its next tick.
        log.exception("Could not dispatch the remaining Discord-approved work.")
        return None


def _persist_row(store, job_id: str, owner_key: str, row_record: dict, row: dict):
    proposed = row.get("proposed") or {}
    before = row.get("before") or {}
    digest = row.get("digest") or row.get("approval_digest") or ""
    status = row.get("status") or "failed"
    store._request("PATCH", "batch_job_rows", params={
        "id": f"eq.{row_record['id']}", "job_id": f"eq.{job_id}",
        "owner_key": f"eq.{owner_key}",
    }, payload={
        "status": status if status in {
            "ready", "verified", "invalid", "no_change", "failed", "verification_unavailable"
        } else "failed",
        "video_title": row.get("current_title") or before.get("title"),
        "before_metadata": before,
        "proposed_metadata": proposed,
        "proposal_details": {
            "title_angles": row.get("title_angles") or [],
            "recommended_title": row.get("recommended_title") or proposed.get("title", ""),
            "recommendation_reason": row.get("recommendation_reason") or "",
            "rationale": row.get("rationale") or [],
            "changed_fields": row.get("changed_fields") or [],
            "result_message": row.get("result_message") or "",
            "proposed_title": row.get("proposed_title") or proposed.get("title", ""),
        },
        # Success/result text belongs in proposal_details.result_message, never in errors.
        # Keep this array reserved for actual validation or publication failures.
        "errors": [str(message)[:500] for message in (row.get("errors") or []) if str(message).strip()],
        "approval_digest": digest,
        "attempt_count": int(row_record.get("attempt_count") or 0) + 1,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }, prefer="return=minimal")


def process_one_job(store, cipher, groq_key, gemini_key, worker_run_id=None, worker_id=None):
    worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
    job = store.claim_next_job(worker_id, lease_seconds=900)
    if not job:
        return False

    job_id = job["id"]
    owner_key = job["owner_key"]
    _touch_worker_run(store, worker_run_id)
    log.info("Claimed batch job %s", job_id)
    try:
        creds = _get_owner_credentials(store, owner_key, cipher)
        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
        secrets = {
            "ai": {
                "provider": os.getenv("AI_PROVIDER", "gemini"),
                "allow_model_fallbacks": os.getenv("AI_ALLOW_MODEL_FALLBACKS", "true"),
                "allow_cross_provider_fallback": os.getenv("AI_ALLOW_CROSS_PROVIDER_FALLBACK", "true"),
            },
            "groq": {
                "api_key": groq_key,
                "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-20b"),
                "fallback_models": [
                    model.strip() for model in os.getenv("GROQ_FALLBACK_MODELS", "").split(",")
                    if model.strip()
                ],
            },
            "gemini": {
                "api_key": gemini_key,
                "batch_model": os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite"),
                "batch_fallback_models": [
                    m.strip()
                    for m in os.getenv(
                        "GEMINI_FALLBACK_MODELS",
                        "",
                    ).split(",")
                    if m.strip()
                ],
            },
            "openrouter": {
                "api_key": os.getenv("OPENROUTER_API_KEY", "").strip(),
                "enabled": os.getenv("OPENROUTER_ENABLED", "false"),
                "allow_private_data": os.getenv("OPENROUTER_ALLOW_PRIVATE_DATA", "false"),
            },
        }
        generator = build_batch_metadata_generator(secrets, youtube=youtube)
        records = store._request("GET", "batch_job_rows", params={
            "job_id": f"eq.{job_id}", "owner_key": f"eq.{owner_key}",
            "select": "id,row_number,video_id,video_title,status,input_payload,attempt_count",
            "order": "row_number.asc",
        })
        pending_payloads = [
            record.get("input_payload") or {}
            for record in records
            if record.get("status") in {"queued", "running"}
        ]
        preloaded_snippets, preloaded_fetch_errors = batch_metadata.fetch_owner_verified_snippets(
            youtube, pending_payloads
        )
        log.info(
            "Preloaded YouTube snippets for %s video rows (%s owner-verified, %s rejected)",
            len(pending_payloads),
            len(preloaded_snippets),
            len(preloaded_fetch_errors),
        )

        processed = 0
        failed = 0
        for record in records:
            if record.get("status") not in {"queued", "running"}:
                processed += 1
                if record.get("status") in {"invalid", "failed", "verification_unavailable"}:
                    failed += 1
                _touch_worker_run(store, worker_run_id)
                continue
            payload = record.get("input_payload") or {}
            one_batch = {"rows": [payload]}
            try:
                prepared = batch_metadata.prepare_metadata_batch(
                    youtube,
                    one_batch,
                    secrets=secrets,
                    ai_generator=generator,
                    preloaded_snippets=preloaded_snippets,
                    preloaded_fetch_errors=preloaded_fetch_errors,
                )
                row = (prepared.get("rows") or [{}])[0]
                # The explicit spreadsheet/text batch instruction is the owner's
                # authorization. Publish only after fresh owner/freshness/digest/
                # YouTube validation, and isolate every video from its neighbours.
                if row.get("status") == "ready":
                    batch_metadata.publish_validated_batch_rows(
                        youtube,
                        [row],
                        [row.get("video_id")],
                    )
                _persist_row(store, job_id, owner_key, record, row)
                record["status"] = row.get("status") or "failed"
                if record["status"] in {"invalid", "failed", "verification_unavailable"}:
                    failed += 1
            except Exception as exc:
                failed += 1
                record["status"] = "failed"
                store._request("PATCH", "batch_job_rows", params={
                    "id": f"eq.{record['id']}", "owner_key": f"eq.{owner_key}",
                }, payload={
                    "status": "failed", "errors": [f"{type(exc).__name__}: {str(exc)[:500]}"],
                    "attempt_count": int(record.get("attempt_count") or 0) + 1,
                    "finished_at": datetime.now(timezone.utc).isoformat(),
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }, prefer="return=minimal")
            processed += 1
            store._request("PATCH", "batch_jobs", params={
                "id": f"eq.{job_id}", "owner_key": f"eq.{owner_key}",
            }, payload={
                "processed_count": processed, "failed_count": failed,
                "lease_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, prefer="return=minimal")
            _touch_worker_run(store, worker_run_id)

        # Re-read statuses before finalizing: the owner may have approved
        # already-ready rows while this worker continued staging later rows.
        final_rows = store._request("GET", "batch_job_rows", params={
            "job_id": f"eq.{job_id}", "owner_key": f"eq.{owner_key}",
            "select": "id,status", "order": "row_number.asc",
        })
        final_statuses = [
            str(item.get("status") or "failed")
            for item in (final_rows or records)
        ]
        pending_count = sum(status in {"queued", "running"} for status in final_statuses)
        ready_count = sum(status == "ready" for status in final_statuses)
        processed = len(final_statuses) - pending_count
        failed = sum(status in {"invalid", "failed", "verification_unavailable"} for status in final_statuses)
        if pending_count:
            final_status = "running"
        elif ready_count:
            # A READY row after the auto-publish stage indicates an incomplete
            # worker path. Never silently leave it in a manual-review queue.
            final_status = "failed"
        else:
            final_status = "failed" if failed else "completed"
        store._request("PATCH", "batch_jobs", params={
            "id": f"eq.{job_id}", "owner_key": f"eq.{owner_key}",
        }, payload={
            "status": final_status, "processed_count": processed, "failed_count": failed,
            "worker_id": None, "lease_expires_at": None,
            "finished_at": None if pending_count else datetime.now(timezone.utc).isoformat(),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, prefer="return=minimal")
        log.info("Finished batch job %s: %s (%s/%s)", job_id, final_status, processed, len(final_statuses))
        _touch_worker_run(store, worker_run_id)
    except Exception as exc:
        log.exception("Batch job %s failed", job_id)
        store._request("PATCH", "batch_jobs", params={
            "id": f"eq.{job_id}", "owner_key": f"eq.{owner_key}",
        }, payload={
            "status": "failed", "last_error": f"{type(exc).__name__}: {str(exc)[:1000]}",
            "worker_id": None, "lease_expires_at": None,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }, prefer="return=minimal")
    return True


def main():
    url = os.environ["SUPABASE_URL"]
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    state_secret = os.environ["YOUTUBE_STRATEGIST_STATE_SECRET"]
    groq_key = os.getenv("GROQ_API_KEY", "")
    gemini_key = os.getenv("GEMINI_API_KEY", "")
    store = SupabasePersistentStore.worker_client(url, key)
    cipher = _cipher(state_secret)
    max_jobs = int(os.getenv("WORKER_MAX_JOBS", "10"))
    idle_seconds = int(os.getenv("WORKER_IDLE_SECONDS", "15"))
    worker_id = f"{socket.gethostname()}-{os.getpid()}"
    github_run_id = os.getenv("GITHUB_RUN_ID", "").strip() or None
    trigger_event = os.getenv("GITHUB_EVENT_NAME", "local").strip() or "local"
    started_at = datetime.now(timezone.utc).isoformat()
    worker_run_id = None

    # A heartbeat row makes the real worker activity visible in Metadata Editor
    # and prevents the database watchdog from dispatching duplicate runners.
    try:
        run_rows = store._request(
            "POST",
            "batch_worker_runs",
            payload={
                "worker_id": worker_id,
                "github_run_id": github_run_id,
                "trigger_event": trigger_event,
                "status": "running",
                "jobs_claimed": 0,
                "started_at": started_at,
                "heartbeat_at": started_at,
            },
            prefer="return=representation",
        )
        worker_run_id = run_rows[0].get("id") if run_rows else None
    except Exception:
        # Keep the worker useful during a telemetry-table rollout or transient
        # Supabase outage. The batch lease remains the source of truth.
        log.warning("Could not create the background worker heartbeat row.", exc_info=True)

    processed = 0
    try:
        while processed < max_jobs:
            if process_one_job(
                store, cipher, groq_key, gemini_key,
                worker_run_id=worker_run_id,
                worker_id=worker_id,
            ):
                processed += 1
                _touch_worker_run(store, worker_run_id, jobs_claimed=processed)
            else:
                if processed:
                    break
                time.sleep(idle_seconds)
                # One idle poll is enough for scheduled Actions invocations.
                break

        # Discord approvals enter the same durable metadata audit queue as Streamlit.
        # The background worker remains the only component that performs YouTube writes.
        try:
            approved_count = process_approved_metadata_editor_audits(store, cipher, limit=max_jobs)
            if approved_count:
                log.info("Claimed %s Discord-approved metadata-editor proposal(s).", approved_count)
        except Exception:
            log.exception("Could not process approved metadata-editor proposals.")

        try:
            strategy_count = process_discord_approved_strategy_actions(store, cipher, limit=max_jobs)
            if strategy_count:
                log.info("Claimed %s Discord-approved channel strategy proposal(s).", strategy_count)
        except Exception:
            log.exception("Could not process Discord-approved strategy actions.")

        # A prior update can succeed on YouTube while an exact read-back check
        # fails. Reconcile those durable records using GET-only verification;
        # never resend the video update from this recovery path.
        try:
            reconciled_count = reconcile_discord_metadata_verification_unavailable(
                store, cipher, limit=25
            )
            if reconciled_count:
                log.info(
                    "Reconciled %s Discord metadata update(s) from live YouTube read-back.",
                    reconciled_count,
                )
        except Exception:
            log.exception("Could not reconcile previously unverifiable Discord metadata updates.")
    except Exception as exc:
        _touch_worker_run(
            store,
            worker_run_id,
            status="failed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            last_error=f"{type(exc).__name__}: {str(exc)[:1000]}",
        )
        raise
    else:
        _touch_worker_run(
            store,
            worker_run_id,
            status="completed",
            finished_at=datetime.now(timezone.utc).isoformat(),
            jobs_claimed=processed,
            last_error=None,
        )
        _dispatch_approved_work_continuation(store)


def process_discord_approved_strategy_actions(store, cipher, limit: int = 10) -> int:
    """Publish only strategy actions explicitly approved through the Discord interaction."""
    rows = store._request("GET", "channel_strategy_actions", params={
        "status": "eq.approved",
        "result->>source": "eq.discord",
        "select": "id,owner_key,video_id,video_title,before_metadata,proposed_metadata,approval_digest",
        "order": "created_at.asc",
        "limit": str(max(1, min(int(limit), 25))),
    })
    processed = 0
    for action in rows or []:
        action_id = str(action.get("id") or "")
        owner_key = str(action.get("owner_key") or "")
        if not action_id or not owner_key:
            continue
        # Compare-and-set claim prevents two scheduled workers from publishing the same action.
        claimed = store._request("PATCH", "channel_strategy_actions", params={
            "id": f"eq.{action_id}", "owner_key": f"eq.{owner_key}",
            "status": "eq.approved", "result->>source": "eq.discord",
        }, payload={"status": "auto_publishing", "updated_at": datetime.now(timezone.utc).isoformat()},
           prefer="return=representation")
        if not claimed:
            continue
        processed += 1
        try:
            credentials = _get_owner_credentials(store, owner_key, cipher)
            youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
            result = connector.apply_approved_dashboard_proposal(
                youtube,
                str(action.get("video_id") or ""),
                action.get("before_metadata") or {},
                action.get("proposed_metadata") or {},
                str(action.get("approval_digest") or ""),
                audit_callback=lambda entry: store._request(
                    "PATCH", "channel_strategy_actions",
                    params={"id": f"eq.{action_id}", "owner_key": f"eq.{owner_key}",
                            "status": "eq.auto_publishing"},
                    payload={"audit_log": entry, "updated_at": datetime.now(timezone.utc).isoformat()},
                    prefer="return=minimal",
                ),
            )
            if not isinstance(result, dict) or result.get("result") != "success":
                raise RuntimeError("YouTube did not confirm the approved strategy metadata update.")
            store._request("PATCH", "channel_strategy_actions", params={
                "id": f"eq.{action_id}", "owner_key": f"eq.{owner_key}",
                "status": "eq.auto_publishing",
            }, payload={
                "status": "approved_published",
                "after_metadata": result.get("resource") or {},
                "result": {"source": "discord", "action": "approve",
                           "video_id": action.get("video_id"),
                           "url": f"https://www.youtube.com/watch?v={action.get('video_id')}",
                           "updated_parts": result.get("updated_parts") or [],
                           "verified": True},
                "error": None,
                "executed_at": datetime.now(timezone.utc).isoformat(),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, prefer="return=minimal")
        except Exception as exc:
            if isinstance(exc, connector.MetadataVerificationUnavailableError):
                status = "verification_unavailable"
            elif isinstance(exc, RuntimeError) and "changed after review" in str(exc).casefold():
                status = "skipped"
            else:
                status = "failed"
            store._request("PATCH", "channel_strategy_actions", params={
                "id": f"eq.{action_id}", "owner_key": f"eq.{owner_key}",
                "status": "eq.auto_publishing",
            }, payload={
                "status": status,
                "error": f"{type(exc).__name__}: {str(exc)[:1200]}",
                "result": {"source": "discord", "action": "approve", "verified": False},
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }, prefer="return=minimal")
            log.exception("Discord-approved strategy action %s ended with status %s", action_id, status)
    return processed


def reconcile_discord_metadata_verification_unavailable(store, cipher, limit: int = 25) -> int:
    """Verify prior Discord writes by reading YouTube only; never issue another update."""
    rows = store._request("GET", "metadata_editor_audits", params={
        "status": "eq.verification_unavailable",
        "result->>source": "eq.discord",
        "select": "id,owner_key,video_id,video_title,before_metadata,proposed_metadata,approval_digest,result",
        "order": "updated_at.asc",
        "limit": str(max(1, min(int(limit), 25))),
    })
    reconciled = 0
    for audit in rows or []:
        audit_id = str(audit.get("id") or "")
        owner_key = str(audit.get("owner_key") or "")
        video_id = str(audit.get("video_id") or "")
        if not audit_id or not owner_key or not video_id:
            continue

        store.owner_key = owner_key
        result_before = audit.get("result") if isinstance(audit.get("result"), dict) else {}
        checked_at = datetime.now(timezone.utc).isoformat()
        try:
            credentials = _get_owner_credentials(store, owner_key, cipher)
            youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
            verified = fetch_video_resource(youtube, video_id)
            comparison = compare_approved_resource_readback(
                video_id,
                audit.get("before_metadata") or {},
                audit.get("proposed_metadata") or {},
                str(audit.get("approval_digest") or ""),
                verified,
            )
            if comparison["matches"]:
                completed_result = {
                    **result_before,
                    "result": "success",
                    "source": "discord",
                    "action": "approve",
                    "worker": "verification-reconciler",
                    "verification_reconciled": True,
                    "verified": True,
                    "verification_checked_at": checked_at,
                    "updated_parts": comparison.get("updated_parts") or [],
                    "video_id": video_id,
                    "url": f"https://www.youtube.com/watch?v={video_id}",
                }
                payload = {
                    "status": "approved_published",
                    "after_metadata": verified,
                    "result": completed_result,
                    "error": None,
                    "published_at": checked_at,
                    "updated_at": checked_at,
                }
            else:
                mismatch_fields = comparison.get("mismatched_fields") or []
                completed_result = {
                    **result_before,
                    "source": "discord",
                    "worker": "verification-reconciler",
                    "verification_reconciled": True,
                    "verified": False,
                    "verification_checked_at": checked_at,
                    "verification_mismatches": mismatch_fields,
                }
                payload = {
                    # Keep the row in its fail-closed state until every approved
                    # part can be independently confirmed. No YouTube write occurs.
                    "status": "verification_unavailable",
                    "result": completed_result,
                    "error": (
                        "Live YouTube read-back still differs from the approved "
                        "resource in: " + ", ".join(mismatch_fields[:30])
                    )[:1200],
                    "updated_at": checked_at,
                }

            updated = store._request(
                "PATCH",
                "metadata_editor_audits",
                params={
                    "id": f"eq.{audit_id}",
                    "owner_key": f"eq.{owner_key}",
                    "status": "eq.verification_unavailable",
                    "result->>source": "eq.discord",
                },
                payload=payload,
                prefer="return=representation",
            )
            if not updated:
                log.info(
                    "Skipped reconciliation write for audit %s because its state changed during verification.",
                    audit_id,
                )
                continue
            if comparison["matches"]:
                reconciled += 1
                log.info(
                    "Read-back reconciliation verified prior Discord metadata update for audit %s (%s).",
                    audit_id,
                    video_id,
                )
            else:
                log.warning(
                    "Discord metadata audit %s remains unverifiable; mismatched fields: %s",
                    audit_id,
                    ", ".join(comparison.get("mismatched_fields") or []),
                )
        except Exception as exc:
            # Keep the original status. A failed diagnostic read must never be
            # interpreted as proof that the write succeeded or as permission to retry it.
            store._request(
                "PATCH",
                "metadata_editor_audits",
                params={
                    "id": f"eq.{audit_id}",
                    "owner_key": f"eq.{owner_key}",
                    "status": "eq.verification_unavailable",
                    "result->>source": "eq.discord",
                },
                payload={
                    "result": {
                        **result_before,
                        "source": "discord",
                        "worker": "verification-reconciler",
                        "verification_checked_at": checked_at,
                        "verification_error_type": type(exc).__name__,
                        "verified": False,
                    },
                    "error": (
                        f"Read-only verification retry failed: {type(exc).__name__}: {str(exc)[:900]}"
                    ),
                    "updated_at": checked_at,
                },
                prefer="return=minimal",
            )
            log.exception(
                "Read-only verification reconciliation failed for metadata audit %s.",
                audit_id,
            )
    return reconciled


def process_approved_metadata_editor_audits(store, cipher, limit: int = 10) -> int:
    """Publish only Discord-approved metadata-editor audits."""
    rows = store._request("GET", "metadata_editor_audits", params={
        "status": "eq.approved",
        "result->>source": "eq.discord",
        "select": "id,owner_key,video_id,video_title,before_metadata,proposed_metadata,approval_digest,result",
        "order": "created_at.asc",
        "limit": str(max(1, min(int(limit), 25))),
    })
    processed = 0
    for audit in rows or []:
        audit_id = str(audit.get("id") or "")
        owner_key = str(audit.get("owner_key") or "")
        if not audit_id or not owner_key:
            continue
        store.owner_key = owner_key
        if not store.claim_metadata_editor_audit(audit_id):
            continue
        processed += 1
        try:
            if str((audit.get("result") or {}).get("kind") or "") == "schedule_recommendation":
                validate_schedule_recommendation(audit.get("proposed_metadata") or {})
            credentials = _get_owner_credentials(store, owner_key, cipher)
            youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
            result = apply_approved_resource_proposal(
                youtube,
                str(audit.get("video_id") or ""),
                audit.get("before_metadata") or {},
                audit.get("proposed_metadata") or {},
                str(audit.get("approval_digest") or ""),
            )
            if result.get("result") != "success":
                store.update_metadata_editor_audit(audit_id, {
                    "status": "failed",
                    "result": result,
                    "error": "The approved proposal contained no metadata changes.",
                })
                continue
            prior_result = audit.get("result") or {}
            completed_result = {
                "result": "success",
                "source": "discord",
                "updated_parts": result.get("updated_parts") or [],
                "video_id": audit.get("video_id"),
                "url": f"https://www.youtube.com/watch?v={audit.get('video_id')}",
            }
            if prior_result.get("kind") == "schedule_recommendation":
                completed_result.update({
                    "kind": "schedule_recommendation",
                    "schedule_recommendation": prior_result.get("schedule_recommendation") or {},
                })
            store.update_metadata_editor_audit(audit_id, {
                "status": "approved_published",
                "after_metadata": result.get("resource") or {},
                "result": completed_result,
                "error": None,
                "published_at": datetime.now(timezone.utc).isoformat(),
            })
            log.info("Published Discord-approved metadata audit %s", audit_id)
        except Exception as exc:
            if isinstance(exc, connector.MetadataVerificationUnavailableError):
                status = "verification_unavailable"
            elif (
                str((audit.get("result") or {}).get("kind") or "") == "schedule_recommendation"
                and isinstance(exc, connector.MetadataValidationError)
            ):
                status = "stale"
            elif isinstance(exc, RuntimeError) and "changed after review" in str(exc).casefold():
                status = "stale"
            else:
                status = "failed"
            store.update_metadata_editor_audit(audit_id, {
                "status": status,
                "error": f"{type(exc).__name__}: {str(exc)[:1200]}",
                "result": {"source": "discord", "worker": "background-worker"},
            })
            log.exception("Discord-approved metadata audit %s ended with status %s", audit_id, status)
    return processed



if __name__ == "__main__":
    main()