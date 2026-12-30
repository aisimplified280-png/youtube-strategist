// Discord HTTP interactions for owner-only metadata approvals.
// Deploy with JWT verification disabled: Discord authenticates requests using Ed25519.
const encoder = new TextEncoder();
const EPHEMERAL = 64;
const MAX_CLOCK_SKEW_SECONDS = 300;

// Provided by the Supabase Edge Runtime for background work after interaction acknowledgement.
declare const EdgeRuntime: {
  waitUntil(promise: Promise<unknown>): void;
};

function hexToBytes(value: string, expectedHexLength: number): Uint8Array<ArrayBuffer> {
  if (value.length !== expectedHexLength || !/^[0-9a-f]+$/i.test(value)) {
    throw new Error("Invalid hexadecimal encoding");
  }
  const values = value.match(/.{2}/g)!.map((part) => parseInt(part, 16));
  const bytes = new Uint8Array(new ArrayBuffer(values.length));
  bytes.set(values);
  return bytes;
}

async function verifyDiscordRequest(request: Request, rawBody: string, publicKey: string): Promise<boolean> {
  const signature = request.headers.get("x-signature-ed25519") || "";
  const timestamp = request.headers.get("x-signature-timestamp") || "";
  if (!/^\d{10,}$/.test(timestamp)) return false;
  const age = Math.abs(Math.floor(Date.now() / 1000) - Number(timestamp));
  if (!Number.isFinite(age) || age > MAX_CLOCK_SKEW_SECONDS) return false;
  try {
    const key = await crypto.subtle.importKey(
      "raw",
      hexToBytes(publicKey, 64),
      { name: "Ed25519" },
      false,
      ["verify"],
    );
    return await crypto.subtle.verify(
      { name: "Ed25519" },
      key,
      hexToBytes(signature, 128),
      encoder.encode(timestamp + rawBody),
    );
  } catch {
    return false;
  }
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json; charset=utf-8" },
  });
}

function interactionMessage(content: string, embeds: unknown[] = [], components: unknown[] = [], ephemeral = true) {
  return {
    type: 4,
    data: {
      content,
      embeds,
      components,
      ...(ephemeral ? { flags: EPHEMERAL } : {}),
    },
  };
}

async function resolveSingleActiveOwnerKey(): Promise<string> {
  const params = new URLSearchParams({
    purpose: "eq.youtube",
    revoked: "eq.false",
    select: "owner_key",
    limit: "10",
  });
  const rows = await supabaseRequest(`owner_oauth_credentials?${params.toString()}`);
  const keys = [...new Set((rows || []).map((row: any) => String(row.owner_key || "")).filter(Boolean))];
  // This Discord app is intentionally single-owner. If the database ever contains
  // multiple active YouTube owners, fail closed rather than guessing which channel.
  if (keys.length !== 1) throw new Error("Expected exactly one active YouTube owner credential.");
  return keys[0];
}

function discordUserId(payload: any): string {
  return String(payload?.member?.user?.id || payload?.user?.id || "");
}

async function supabaseRequest(path: string, method = "GET", body?: unknown): Promise<any[]> {
  const base = Deno.env.get("SUPABASE_URL")?.replace(/\/$/, "");
  const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!base || !serviceKey) throw new Error("Supabase server configuration is incomplete.");
  const response = await fetch(`${base}/rest/v1/${path}`, {
    method,
    headers: {
      apikey: serviceKey,
      authorization: `Bearer ${serviceKey}`,
      "content-type": "application/json",
      prefer: method === "PATCH" ? "return=representation" : "return=representation",
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 400);
    throw new Error(`Supabase request failed (${response.status}): ${detail}`);
  }
  return response.status === 204 ? [] : await response.json();
}


// A Discord approval is durable before dispatch is requested. Dispatch failures
// must never turn that approval into an apparent rejection or lose the row;
// the database watchdog retries preserved approved rows independently.
async function dispatchApprovedWorker(): Promise<string> {
  try {
    const raw = await supabaseRequest(
      "rpc/request_approved_worker_dispatch",
      "POST",
      { p_trigger_source: "metadata_approval" },
    ) as any;
    const result = Array.isArray(raw) ? raw[0] : raw;
    const status = String(result?.status || "dispatch_unknown");
    switch (status) {
      case "dispatch_submitted":
        return "The verified publishing worker was dispatched. It will re-check the live metadata before any YouTube write.";
      case "worker_active":
      case "dispatch_pending":
      case "dispatch_accepted":
        return "A background worker is already running or starting and will pick up the approved proposal.";
      case "no_approved_work":
        return "The approval is saved; no queued approved proposal was found for dispatch.";
      case "secret_missing":
      case "dispatch_failed":
      case "dispatch_cooldown":
      case "dispatch_exhausted":
        return `The approval is saved, but worker dispatch needs attention (${status}). The database watchdog will retry where possible.`;
      default:
        return "The approval is saved; dispatch is not yet confirmed. The database watchdog will check again.";
    }
  } catch (error) {
    console.error(
      "Could not request the approved-work worker dispatch:",
      error instanceof Error ? error.message : "unknown error",
    );
    return "The approval is saved; dispatch could not be confirmed. The database watchdog will retry the preserved approval.";
  }
}

function safeText(value: unknown, max = 180): string {
  return String(value ?? "").replace(/[\r\n\t]+/g, " ").slice(0, max);
}

function displayMetadata(value: any, field: "title" | "description" | "tags"): string {
  if (field === "tags") {
    const tags = Array.isArray(value?.tags) ? value.tags : [];
    return tags.length ? tags.join(", ") : "(no tags)";
  }
  const raw = String(value?.[field] ?? "");
  return raw.trim() || (field === "description" ? "(empty description)" : "(empty title)");
}

function clipEmbed(value: string, max = 700): string {
  if (value.length <= max) return value;
  return value.slice(0, max - 18) + "\n… [truncated]";
}

function formatScheduleTime(value: unknown): string {
  const raw = String(value || "");
  const parsed = new Date(raw);
  if (!raw || Number.isNaN(parsed.getTime())) return safeText(raw || "Unavailable", 80);
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    dateStyle: "medium",
    timeStyle: "short",
  }).format(parsed) + " IST";
}

function proposalEmbed(row: any) {
  const before = row.before_metadata || {};
  const after = row.proposed_metadata || {};
  const result = row.result || {};
  const scheduleRecommendation = result.schedule_recommendation || {};
  const isScheduleChange = result.kind === "schedule_recommendation";
  const fields: any[] = [];

  if (isScheduleChange) {
    const currentTime = before?.status?.publishAt || scheduleRecommendation.current_publish_at;
    const proposedTime = after?.status?.publishAt || scheduleRecommendation.recommended_publish_at;
    fields.push({ name: "CURRENT PUBLISH SCHEDULE", value: formatScheduleTime(currentTime), inline: false });
    fields.push({ name: "PROPOSED PUBLISH SCHEDULE", value: formatScheduleTime(proposedTime), inline: false });
    const scheduleEvidence = scheduleRecommendation.evidence || {};
    fields.push({
      name: "OBSERVED FIRST-7D COMPARISON",
      value: clipEmbed(
        `Current slot: ${scheduleEvidence.current_slot_median_first_7d_views ?? "N/A"} median views from ${scheduleEvidence.current_slot_videos ?? 0} videos\n` +
        `Proposed slot: ${scheduleEvidence.recommended_slot_median_first_7d_views ?? "N/A"} median views from ${scheduleEvidence.recommended_slot_videos ?? 0} videos\n` +
        `Observed difference: ${scheduleEvidence.observed_median_view_difference_percent ?? "N/A"}%`,
        700,
      ),
      inline: false,
    });
    fields.push({
      name: "IMPORTANT",
      value: "This is an observed early-performance association, not a prediction. Nothing changes until you approve this individual schedule proposal.",
      inline: false,
    });
  } else {
    for (const [key, label] of [["title", "TITLE"], ["description", "DESCRIPTION"], ["tags", "TAGS"]] as const) {
      const oldValue = displayMetadata(before, key);
      const newValue = displayMetadata(after, key);
      if (oldValue === newValue) continue;
      fields.push({ name: `BEFORE — ${label}`, value: clipEmbed(oldValue), inline: false });
      fields.push({ name: `PROPOSED — ${label}`, value: clipEmbed(newValue), inline: false });
    }
    if (!fields.length) {
      fields.push({ name: "Metadata", value: "No title, description or tag difference was found in the stored proposal. Review it in YouTube Strategist before taking action.", inline: false });
    }
  }

  const evidence = row.evidence || {};
  const confidence = evidence.confidence;
  const rationale = scheduleRecommendation.rationale || evidence.rationale || evidence.factual_evidence || row.reason || "No additional rationale was recorded.";
  fields.push({ name: "WHY THIS CHANGE", value: clipEmbed(String(rationale), 700), inline: false });
  if (confidence !== null && confidence !== undefined && confidence !== "") {
    const score = Number(confidence);
    fields.push({ name: "MODEL CONFIDENCE", value: Number.isFinite(score) ? `${Math.round(score <= 1 ? score * 100 : score)}%` : safeText(confidence, 40), inline: true });
  }
  const changed = Array.isArray(evidence.changed_fields) ? evidence.changed_fields : (Array.isArray(row.updated_parts) ? row.updated_parts : []);
  if (changed.length) fields.push({ name: "FIELDS CHANGED", value: changed.map((v: string) => safeText(v, 40)).join(", "), inline: true });
  return {
    title: safeText(row.video_title || "Untitled video", 240),
    url: `https://www.youtube.com/watch?v=${encodeURIComponent(String(row.video_id || ""))}`,
    description: [
      `**Source:** ${row.source === "strategy" ? "Channel Strategist" : isScheduleChange ? "Schedule Optimizer" : "Metadata Editor"}`,
      `**Video ID:** ${safeText(row.video_id, 20)}`,
      `**Review reason:** ${safeText(scheduleRecommendation.rationale || row.reason || evidence.rationale || "Owner review requested.", 500)}`,
    ].join("\n"),
    fields,
    color: isScheduleChange ? 15105570 : 3447003,
  };
}

async function sendFollowup(applicationId: string, token: string, body: unknown) {
  // Discord returns 429 with retry_after when the interaction webhook is rate limited.
  // Retry only that explicit response; never retry ambiguous POST failures that could duplicate a card.
  for (let attempt = 0; attempt < 4; attempt++) {
    const response = await fetch(`https://discord.com/api/v10/webhooks/${applicationId}/${token}?wait=true`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ ...(body as any), flags: EPHEMERAL }),
    });
    if (response.ok) return;
    if (response.status === 429 && attempt < 3) {
      const payload = await response.json().catch(() => ({}));
      const retryAfter = Number(payload?.retry_after ?? response.headers.get("retry-after") ?? 0.5);
      await new Promise((resolve) => setTimeout(resolve, Math.max(250, Math.min(5000, retryAfter * 1000))));
      continue;
    }
    const detail = (await response.text()).slice(0, 300);
    throw new Error(`Discord follow-up failed (${response.status}): ${detail}`);
  }
  throw new Error("Discord follow-up remained rate limited after retries.");
}

async function editOriginalResponse(applicationId: string, token: string, body: unknown) {
  const response = await fetch(
    `https://discord.com/api/v10/webhooks/${applicationId}/${token}/messages/@original`,
    {
      method: "PATCH",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    },
  );
  if (!response.ok) {
    const detail = (await response.text()).slice(0, 300);
    throw new Error(`Discord interaction update failed (${response.status}): ${detail}`);
  }
}

async function pruneApprovalBatches(ownerKey: string) {
  const now = new Date();
  const nowIso = now.toISOString();
  const retentionCutoff = new Date(now.getTime() - 30 * 24 * 60 * 60 * 1000).toISOString();
  const expiredParams = new URLSearchParams({
    owner_key: `eq.${ownerKey}`,
    status: "eq.pending",
    expires_at: `lte.${nowIso}`,
  });
  const retainedParams = new URLSearchParams({
    owner_key: `eq.${ownerKey}`,
    status: "in.(completed,expired)",
    updated_at: `lt.${retentionCutoff}`,
  });
  // Best-effort hygiene only: a cleanup failure must never block an owner review.
  await Promise.allSettled([
    supabaseRequest(`discord_approval_batches?${expiredParams.toString()}`, "PATCH", {
      status: "expired",
      updated_at: nowIso,
    }),
    supabaseRequest(`discord_approval_batches?${retainedParams.toString()}`, "DELETE"),
  ]);
}

async function sendApprovalReview(payload: any, ownerKey: string) {
  await pruneApprovalBatches(ownerKey);
  const common = { owner_key: `eq.${ownerKey}`, status: "eq.pending_review", order: "created_at.asc", limit: "5" };
  const [editorRows, strategyRows] = await Promise.all([
    supabaseRequest(`metadata_editor_audits?${new URLSearchParams({
      ...common, select: "id,video_id,video_title,before_metadata,proposed_metadata,updated_parts,approval_digest,created_at,result",
    }).toString()}`),
    supabaseRequest(`channel_strategy_actions?${new URLSearchParams({
      ...common, select: "id,video_id,video_title,before_metadata,proposed_metadata,approval_digest,created_at,evidence,reason,classification",
    }).toString()}`),
  ]);
  const rows = [
    ...(editorRows || []).map((row: any) => ({ ...row, source: "meta" })),
    ...(strategyRows || []).map((row: any) => ({ ...row, source: "strategy" })),
  ].sort((a: any, b: any) => String(a.created_at || "").localeCompare(String(b.created_at || ""))).slice(0, 5);
  const applicationId = String(payload.application_id || "");
  const token = String(payload.token || "");
  if (!applicationId || !token) throw new Error("Discord interaction follow-up credentials are missing.");
  if (!rows.length) {
    await sendFollowup(applicationId, token, { content: "There are no pending metadata proposals. Your review queue is clear." });
    return;
  }

  const bulkRows = rows.filter((row: any) => !(
    row.source === "meta" && row.result?.kind === "schedule_recommendation"
  ));
  const refs = bulkRows.map((row: any) => ({
    source: row.source,
    id: String(row.id),
    digest: String(row.approval_digest || ""),
    result: row.result || {},
  }));
  let batchId = "";
  if (bulkRows.length) {
    const batchRows = await supabaseRequest("discord_approval_batches", "POST", {
      owner_key: ownerKey,
      proposal_refs: refs,
      status: "pending",
      expires_at: new Date(Date.now() + 15 * 60 * 1000).toISOString(),
    });
    batchId = String(batchRows?.[0]?.id || "");
    if (!batchId) throw new Error("Could not create the approval snapshot for this Discord review.");
  }

  const cardSends = rows.map((row: any) => {
    const digest = String(row.approval_digest || "");
    const customPrefix = `${row.source}:`;
    return sendFollowup(applicationId, token, {
      embeds: [proposalEmbed(row)],
      components: [{
        type: 1,
        components: [
          { type: 2, style: 3, label: "Approve & Publish", custom_id: `${customPrefix}approve:${row.id}:${digest.slice(0, 16)}` },
          { type: 2, style: 4, label: "Reject", custom_id: `${customPrefix}reject:${row.id}:${digest.slice(0, 16)}` },
        ],
      }],
    });
  });
  const bulkSend = bulkRows.length
    ? sendFollowup(applicationId, token, {
        content: `Bulk review: **${bulkRows.length} metadata proposal(s)** shown above. Schedule changes are excluded and must be approved individually. This batch expires in 15 minutes.`,
        components: [{
          type: 1,
          components: [{ type: 2, style: 3, label: `Approve All ${bulkRows.length}`, custom_id: `batch:approve_all:${batchId}` }],
        }],
      })
    : Promise.resolve();
  // The initial interaction has already been acknowledged. Send review cards concurrently
  // to avoid serial network round-trips while sendFollowup handles explicit Discord 429s.
  const delivery = await Promise.allSettled([...cardSends, bulkSend]);
  const failedDelivery = delivery.find((item) => item.status === "rejected");
  if (failedDelivery?.status === "rejected") throw failedDelivery.reason;
}

async function listApprovals() {
  return { type: 5, data: { flags: EPHEMERAL } };
}
async function approveAllBatch(payload: any, ownerKey: string, actorId: string) {
  const customId = String(payload?.data?.custom_id || "");
  const match = /^batch:approve_all:([0-9a-f-]{36})$/i.exec(customId);
  if (!match) return { type: 7, data: { content: "This bulk approval button is invalid.", components: [] } };
  const batchId = match[1];
  const rows = await supabaseRequest(`discord_approval_batches?${new URLSearchParams({
    id: `eq.${batchId}`, owner_key: `eq.${ownerKey}`, status: "eq.pending",
    expires_at: `gt.${new Date().toISOString()}`, select: "id,proposal_refs", limit: "1",
  }).toString()}`);
  const batch = rows[0];
  if (!batch) return { type: 7, data: { content: "This review batch has expired or was already used. Run /approvals again.", components: [] } };
  const refs = Array.isArray(batch.proposal_refs) ? batch.proposal_refs : [];
  const decisions = await Promise.all(refs.map(async (ref: any) => {
    const table = ref.source === "strategy"
      ? "channel_strategy_actions"
      : ref.source === "meta" ? "metadata_editor_audits" : "";
    if (!table || !ref.id || !ref.digest) return false;
    const now = new Date().toISOString();
    const patchParams = new URLSearchParams({
      id: `eq.${ref.id}`,
      owner_key: `eq.${ownerKey}`,
      status: "eq.pending_review",
      approval_digest: `eq.${ref.digest}`,
    });
    // Conditional PATCH is the compare-and-set: only a still-pending proposal with
    // the exact digest shown to the owner can be approved. A preflight GET is redundant.
    const result = await supabaseRequest(`${table}?${patchParams.toString()}`, "PATCH", {
      status: "approved",
      ...(table === "metadata_editor_audits" ? { approved_by: ownerKey, approved_at: now, error: null } : {}),
      result: {
        ...(ref.result || {}),
        source: "discord", action: "approve", discord_user_id: actorId,
        discord_interaction_id: String(payload.id || ""), bulk_batch_id: batchId, decided_at: now,
      },
      updated_at: now,
    });
    return result.length > 0;
  }));
  const approved = decisions.filter(Boolean).length;
  const skipped = decisions.length - approved;
  await supabaseRequest(`discord_approval_batches?id=eq.${batchId}&owner_key=eq.${ownerKey}&status=eq.pending`, "PATCH", {
    status: "completed", completed_at: new Date().toISOString(), updated_at: new Date().toISOString(),
  });
  const dispatchNote = approved > 0 ? await dispatchApprovedWorker() : "";
  return { type: 7, data: { content: `Bulk approval complete: **${approved}** proposal(s) approved; **${skipped}** skipped because they were no longer pending or had changed. No unlisted proposals were approved.${dispatchNote ? `\\n\\n${dispatchNote}` : ""}`, components: [] } };
}

async function decideMetadata(payload: any, ownerKey: string, actorId: string) {
  const customId = String(payload?.data?.custom_id || "");
  const match = /^(meta|strategy):(approve|reject):([0-9a-f-]{36}):([0-9a-f]{16})$/i.exec(customId);
  if (!match) return { type: 7, data: { content: "This approval button is invalid or expired.", components: [] } };
  const [, source, decision, auditId, digestPrefix] = match;
  const table = source === "strategy" ? "channel_strategy_actions" : "metadata_editor_audits";
  const select = "id,video_id,video_title,approval_digest,result";
  const params = new URLSearchParams({
    id: `eq.${auditId}`, owner_key: `eq.${ownerKey}`,
    status: "eq.pending_review", select, limit: "1",
  });
  const rows = await supabaseRequest(`${table}?${params.toString()}`);
  const audit = rows[0];
  if (!audit || !String(audit.approval_digest || "").startsWith(digestPrefix)) {
    return { type: 7, data: { content: "This proposal is no longer pending or has changed. Run /approvals again to refresh.", components: [] } };
  }
  const now = new Date().toISOString();
  const updateParams = new URLSearchParams({
    id: `eq.${auditId}`, owner_key: `eq.${ownerKey}`,
    status: "eq.pending_review", approval_digest: `eq.${audit.approval_digest}`,
  });
  const result = await supabaseRequest(`${table}?${updateParams.toString()}`, "PATCH", {
    status: decision === "approve" ? "approved" : "rejected",
    ...(source === "meta" ? {
      approved_by: decision === "approve" ? ownerKey : null,
      approved_at: decision === "approve" ? now : null,
      error: null,
    } : {}),
    result: source === "meta"
      ? {
          ...(audit.result || {}),
          source: "discord", action: decision, discord_user_id: actorId,
          discord_interaction_id: String(payload.id || ""), decided_at: now,
        }
      : {
          source: "discord", action: decision, discord_user_id: actorId,
          discord_interaction_id: String(payload.id || ""), decided_at: now,
        },
    updated_at: now,
  });
  if (!result.length) {
    return { type: 7, data: { content: "Another action already changed this proposal. No duplicate action was applied.", components: [] } };
  }
  const title = safeText(audit.video_title || audit.video_id || "Metadata proposal", 160);
  const dispatchNote = decision === "approve" ? await dispatchApprovedWorker() : "";
  const content = decision === "approve"
    ? `Approved: **${title}**. ${dispatchNote}`
    : `Rejected: **${title}**. No YouTube changes were made.`;
  return { type: 7, data: { content, embeds: [], components: [] } };
}


const STRATEGIST_APP_URL = "https://youtube-strategist-gvysp46objgfmgmdemckwe.streamlit.app/";

type OwnerAttentionSnapshot = {
  runs: any[];
  strategyPending: any[];
  metadataPending: any[];
  commentPending: any[];
  strategyIssues: any[];
  metadataIssues: any[];
  commentIssues: any[];
};

function queueCount(rows: any[]): string {
  return (rows || []).length >= 100 ? "100+" : String((rows || []).length);
}

async function loadOwnerAttentionSnapshot(ownerKey: string): Promise<OwnerAttentionSnapshot> {
  const now = Date.now();
  const thirtyDaysAgo = new Date(now - 30 * 24 * 60 * 60 * 1000).toISOString();
  const owner = { owner_key: `eq.${ownerKey}` };
  const [runs, strategyPending, metadataPending, commentPending, strategyIssues, metadataIssues, commentIssues] =
    await Promise.all([
      supabaseRequest(`channel_strategy_runs?${new URLSearchParams({
        ...owner, select: "cadence,status,started_at,finished_at,result,error",
        order: "started_at.desc", limit: "3",
      }).toString()}`),
      supabaseRequest(`channel_strategy_actions?${new URLSearchParams({
        ...owner, status: "eq.pending_review",
        select: "id,video_id,video_title,reason,created_at",
        order: "created_at.asc", limit: "100",
      }).toString()}`),
      supabaseRequest(`metadata_editor_audits?${new URLSearchParams({
        ...owner, status: "eq.pending_review",
        select: "id,video_id,video_title,updated_parts,result,created_at",
        order: "created_at.asc", limit: "100",
      }).toString()}`),
      supabaseRequest(`comment_reply_drafts?${new URLSearchParams({
        ...owner, status: "eq.pending_review",
        select: "id,video_id,video_title,comment_author_display_name,comment_text_snapshot,created_at",
        order: "created_at.asc", limit: "100",
      }).toString()}`),
      supabaseRequest(`channel_strategy_actions?${new URLSearchParams({
        ...owner, status: "in.(failed,verification_unavailable,skipped)",
        updated_at: `gte.${thirtyDaysAgo}`,
        select: "id,video_id,video_title,status,error,updated_at",
        order: "updated_at.desc", limit: "100",
      }).toString()}`),
      supabaseRequest(`metadata_editor_audits?${new URLSearchParams({
        ...owner, status: "in.(failed,stale,verification_unavailable)",
        updated_at: `gte.${thirtyDaysAgo}`,
        select: "id,video_id,video_title,status,error,updated_at",
        order: "updated_at.desc", limit: "100",
      }).toString()}`),
      supabaseRequest(`comment_reply_drafts?${new URLSearchParams({
        ...owner, status: "in.(failed,verification_unavailable,held_for_review,likely_spam)",
        updated_at: `gte.${thirtyDaysAgo}`,
        select: "id,video_id,video_title,comment_author_display_name,status,error,updated_at",
        order: "updated_at.desc", limit: "100",
      }).toString()}`),
    ]);
  return {
    runs: runs || [],
    strategyPending: strategyPending || [],
    metadataPending: metadataPending || [],
    commentPending: commentPending || [],
    strategyIssues: strategyIssues || [],
    metadataIssues: metadataIssues || [],
    commentIssues: commentIssues || [],
  };
}

function queueSection(rows: any[], formatter: (row: any) => string, empty: string): string {
  if (!rows?.length) return empty;
  return rows.slice(0, 5).map((row) => `• ${formatter(row)}`).join("\n") +
    (rows.length > 5 ? `\n• Plus ${rows.length - 5} more.` : "");
}

function videoLabel(row: any): string {
  const title = safeText(row.video_title || row.video_id || "YouTube item", 100);
  const id = String(row.video_id || "");
  return id.length === 11 ? `[${title}](https://www.youtube.com/watch?v=${encodeURIComponent(id)})` : title;
}

function buildStatusEmbed(snapshot: OwnerAttentionSnapshot) {
  const schedulePending = snapshot.metadataPending.filter((row) => row.result?.kind === "schedule_recommendation");
  const metadataPending = snapshot.metadataPending.filter((row) => row.result?.kind !== "schedule_recommendation");
  const issueCount = snapshot.strategyIssues.length + snapshot.metadataIssues.length + snapshot.commentIssues.length;
  const runLines = snapshot.runs.length
    ? snapshot.runs.map((row) =>
        `• ${safeText(row.cadence || "strategy", 20)} — ${safeText(row.status || "unknown", 35)} · ${formatScheduleTime(row.started_at)}`
      ).join("\n")
    : "No Strategist runs have been recorded.";
  return {
    title: "AI Simplified Lab · Channel status",
    description: "Read-only snapshot of the owner review queues and recent monitoring runs.",
    color: issueCount ? 15105570 : 3447003,
    fields: [
      {
        name: "Waiting for review",
        value:
          `Channel Strategist: **${queueCount(snapshot.strategyPending)}**\n` +
          `Metadata Editor: **${queueCount(metadataPending)}**\n` +
          `Schedule recommendations: **${queueCount(schedulePending)}**\n` +
          `Comment replies: **${queueCount(snapshot.commentPending)}**`,
        inline: false,
      },
      {
        name: "Recent issues · last 30 days",
        value:
          `Strategy: **${queueCount(snapshot.strategyIssues)}** · ` +
          `Metadata: **${queueCount(snapshot.metadataIssues)}** · ` +
          `Comments: **${queueCount(snapshot.commentIssues)}**`,
        inline: false,
      },
      { name: "Latest Strategist runs", value: clipEmbed(runLines, 1000), inline: false },
    ],
    url: STRATEGIST_APP_URL,
  };
}

function buildAttentionEmbed(snapshot: OwnerAttentionSnapshot) {
  const scheduleRows = snapshot.metadataPending.filter((row) => row.result?.kind === "schedule_recommendation");
  const metadataRows = snapshot.metadataPending.filter((row) => row.result?.kind !== "schedule_recommendation");
  const failures = [
    ...snapshot.strategyIssues.map((row) => ({ ...row, source_label: "Strategy" })),
    ...snapshot.metadataIssues.map((row) => ({ ...row, source_label: "Metadata" })),
    ...snapshot.commentIssues.map((row) => ({ ...row, source_label: "Comment reply" })),
  ];
  const total = snapshot.strategyPending.length + metadataRows.length + scheduleRows.length +
    snapshot.commentPending.length + failures.length;
  if (!total) {
    return {
      title: "YouTube Strategist · Nothing needs attention",
      description: "Your saved review queues are clear, and no recent publishing issues were found.",
      color: 3066993,
      url: STRATEGIST_APP_URL,
    };
  }
  const strategyText = queueSection(snapshot.strategyPending, (row) =>
    `${videoLabel(row)} — ${safeText(row.reason || "Review requested.", 120)}`,
  "No Channel Strategist proposals are waiting.");
  const metadataText = queueSection(metadataRows, (row) =>
    `${videoLabel(row)} — ${safeText((row.updated_parts || []).join(", ") || "Metadata changes", 90)}`,
  "No full-metadata drafts are waiting.");
  const scheduleText = queueSection(scheduleRows, (row) =>
    `${videoLabel(row)} — individual schedule review required`,
  "No schedule changes are waiting.");
  const commentText = queueSection(snapshot.commentPending, (row) =>
    `${safeText(row.video_title || row.video_id || "Video", 70)} · ${safeText(row.comment_author_display_name || "Viewer", 45)}: ${safeText(row.comment_text_snapshot || "New comment", 130)}`,
  "No recent comment replies are waiting.");
  const failureText = queueSection(failures, (row) =>
    `[${safeText(row.source_label, 30)}] ${safeText(row.video_title || row.video_id || "Item", 70)} — ${safeText(row.status || "issue", 40)}. Open the workspace for details.`,
  "No recent publishing issues were found.");
  return {
    title: `YouTube Strategist · ${total} attention item(s)`,
    description: "Read-only summary. Use /approvals for metadata approval buttons; comment replies remain manually approved in Comments Inbox.",
    color: failures.length ? 15158332 : 15105570,
    fields: [
      { name: `Channel Strategist · ${snapshot.strategyPending.length}`, value: clipEmbed(strategyText, 850), inline: false },
      { name: `Metadata Editor · ${metadataRows.length}`, value: clipEmbed(metadataText, 850), inline: false },
      { name: `Schedule recommendations · ${scheduleRows.length}`, value: clipEmbed(scheduleText, 850), inline: false },
      { name: `Comment replies · ${snapshot.commentPending.length}`, value: clipEmbed(commentText, 850), inline: false },
      { name: `Recent issues · ${failures.length}`, value: clipEmbed(failureText, 850), inline: false },
    ],
    url: STRATEGIST_APP_URL,
  };
}

async function renderOwnerReadOnlyCommand(payload: any, ownerKey: string, command: "status" | "attention") {
  const applicationId = String(payload.application_id || "");
  const token = String(payload.token || "");
  if (!applicationId || !token) throw new Error("Discord interaction credentials are missing.");
  const snapshot = await loadOwnerAttentionSnapshot(ownerKey);
  const embed = command === "status" ? buildStatusEmbed(snapshot) : buildAttentionEmbed(snapshot);
  await editOriginalResponse(applicationId, token, {
    content: "",
    embeds: [embed],
    components: [{
      type: 1,
      components: [{ type: 2, style: 5, label: "Open YouTube Strategist", url: STRATEGIST_APP_URL }],
    }],
    allowed_mentions: { parse: [] },
  });
}

Deno.serve(async (request: Request) => {
  if (request.method !== "POST") return jsonResponse({ error: "Method not allowed" }, 405);
  const rawBody = await request.text();
  const publicKey = Deno.env.get("DISCORD_APPLICATION_PUBLIC_KEY") || "";
  if (!publicKey || !(await verifyDiscordRequest(request, rawBody, publicKey))) {
    return jsonResponse({ error: "Invalid Discord request signature." }, 401);
  }

  let payload: any;
  try {
    payload = JSON.parse(rawBody);
  } catch {
    return jsonResponse({ error: "Invalid JSON payload." }, 400);
  }

  // Discord endpoint verification handshake.
  if (payload?.type === 1) return jsonResponse({ type: 1 });

  const ownerId = Deno.env.get("DISCORD_OWNER_USER_ID") || "";
  const actorId = discordUserId(payload);
  if (!ownerId || !actorId || actorId !== ownerId) {
    if (payload?.type === 3) {
      return jsonResponse({ type: 4, data: { content: "You are not authorised to use this approval control.", flags: EPHEMERAL } });
    }
    return jsonResponse(interactionMessage("You are not authorised to use this bot."));
  }

  // Acknowledge /approvals before any Supabase lookup. Discord's interaction
  // deadline is short; the review itself runs in the Edge Function background task.
  if (payload?.type === 2 && String(payload?.data?.name || "") === "approvals") {
    const applicationId = String(payload.application_id || "");
    const token = String(payload.token || "");
    const deferred = jsonResponse(await listApprovals());
    EdgeRuntime.waitUntil((async () => {
      try {
        const ownerKey = await resolveSingleActiveOwnerKey();
        await sendApprovalReview(payload, ownerKey);
      } catch (error) {
        console.error("Could not build Discord approval review:", error instanceof Error ? error.message : "unknown error");
        if (applicationId && token) {
          try {
            await sendFollowup(applicationId, token, {
              content: "The review cards could not be loaded safely. Please retry /approvals or use the Streamlit review queue.",
            });
          } catch {
            // The interaction token may have expired; do not expose internal details.
          }
        }
      }
    })());
    return deferred;
  }

  // Read-only owner commands are deferred before any Supabase lookup.
  const readOnlyCommand = String(payload?.data?.name || "");
  if (payload?.type === 2 && (readOnlyCommand === "status" || readOnlyCommand === "attention")) {
    const applicationId = String(payload.application_id || "");
    const token = String(payload.token || "");
    const deferred = jsonResponse({ type: 5, data: { flags: EPHEMERAL } });
    EdgeRuntime.waitUntil((async () => {
      try {
        const ownerKey = await resolveSingleActiveOwnerKey();
        await renderOwnerReadOnlyCommand(payload, ownerKey, readOnlyCommand as "status" | "attention");
      } catch (error) {
        console.error("Could not build Discord owner status:", error instanceof Error ? error.message : "unknown error");
        if (applicationId && token) {
          try {
            await editOriginalResponse(applicationId, token, {
              content: "The owner status could not be loaded safely. Please retry the command or open YouTube Strategist.",
              embeds: [], components: [], allowed_mentions: { parse: [] },
            });
          } catch {
            // The interaction token may have expired.
          }
        }
      }
    })());
    return deferred;
  }

  // Acknowledge button clicks immediately by deferring the message update. Owner
  // resolution and the compare-and-set decision then run off the request path.
  if (payload?.type === 3) {
    const applicationId = String(payload.application_id || "");
    const token = String(payload.token || "");
    if (!applicationId || !token) {
      return jsonResponse({ type: 4, data: { content: "Discord interaction credentials are unavailable. Please retry.", flags: EPHEMERAL } });
    }
    const customId = String(payload?.data?.custom_id || "");
    const deferred = jsonResponse({ type: 6 });
    EdgeRuntime.waitUntil((async () => {
      try {
        const ownerKey = await resolveSingleActiveOwnerKey();
        const result = customId.startsWith("batch:approve_all:")
          ? await approveAllBatch(payload, ownerKey, actorId)
          : await decideMetadata(payload, ownerKey, actorId);
        await editOriginalResponse(applicationId, token, result?.data || {
          content: "The decision was processed. Refresh /approvals for the latest queue.",
          components: [],
        });
      } catch (error) {
        console.error("Discord approval action failed:", error instanceof Error ? error.message : "unknown error");
        try {
          await editOriginalResponse(applicationId, token, {
            content: "The approval action could not be completed safely. Run /approvals again or use the Streamlit review queue.",
            components: [],
          });
        } catch {
          // The interaction token may have expired.
        }
      }
    })());
    return deferred;
  }

  return jsonResponse(interactionMessage("Unsupported command. Use /approvals, /status, or /attention."));
});