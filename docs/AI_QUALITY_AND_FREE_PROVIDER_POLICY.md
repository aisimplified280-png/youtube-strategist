# AI Quality Benchmark and Free-Only Provider Policy

Status: free-only model registry, synthetic benchmark workflow, and provider-prioritized task-aware routing are implemented. Provider activation remains explicitly opt-in.

## Non-negotiable policy

- API use must be genuinely free and must not depend on a trial credit, paid balance, pay-as-you-go billing, or a payment card.
- A provider is eligible only when its API terms and free-tier limits have been verified from current official documentation and the account can use the API without billing.
- Every external model must be explicitly allowlisted by provider and exact model ID. Never allow a provider's generic auto-router to silently select a paid model.
- If a free quota is exhausted, the provider is skipped until its documented reset or until the owner retries. Never purchase credits or switch to a paid tier automatically.
- Keep application safety limits separate from provider-enforced RPM, TPM, and daily quotas. App limits must prevent runaway use, not arbitrarily starve a task before a useful model attempt.
- Do not send private channel data to a new provider until the owner has reviewed that provider's data handling and explicitly enabled it.
- Never store API keys in source code, repository files, logs, benchmark fixtures, or prompts.

## Provider onboarding gate

| Provider | Initial status | Eligibility conditions |
|---|---|---|
| Google Gemini Developer API | Existing provider; verify model-level free-tier eligibility | Use only models shown as free in the owner's AI Studio project; disclose free-tier data-use terms |
| Groq | Existing provider; verify account quota | Respect live account limits and per-model TPM/RPM; do not assume public quota figures |
| OpenRouter | Adapter implemented behind two explicit opt-ins; disabled by default | The exact free model IDs in the dated registry are code-allowlisted; task and JSON capability checks apply. Exact `:free` IDs only, no generic router, no paid model fallback. The owner must review OpenRouter and model-provider data terms and explicitly enable private-data use. App cap: 45 requests/day, below OpenRouter's published 50/day free cap |
| Cloudflare Workers AI | Candidate; not enabled by this baseline | Use only models covered by the Workers Free allocation; no paid-only model, paid billing, or overage |
| Other providers | Not approved | Require official free API terms, no-card/no-trial verification, privacy review, and benchmark results before adding |

Provider free tiers and model availability change. Re-check official provider documentation and the owner's actual dashboard immediately before implementation and periodically thereafter. A free chat website or temporary promotional credits do not qualify as a free API.

## Quality benchmark: required before routing changes

### Scope

Create a versioned, deterministic, synthetic or anonymized test set for each AI task:

1. Metadata editor: title, opening description, keywords, tags, and multiple title angles.
2. Batch metadata: independent video records, correct video-to-output association, and valid structured output.
3. Channel strategy: evidence-backed diagnosis, prioritized opportunities, confidence, and safe actions.
4. Playlist intelligence: coherent grouping, valid video IDs, and preservation of multi-playlist membership.
5. Retention intelligence: actionable moments tied to valid timestamps and supplied retention evidence.
6. Comment analysis: intent/tone classification and safe suggested replies; no automatic publishing.
7. Daily briefing: concise, accurate summary of supplied facts without invented metrics.

Fixtures must not contain real credentials, private viewer information, unpublished video details, or unredacted channel exports. The same fixture and prompt version must be used for every model in a comparison.

### Scoring rubric

Score each dimension from 0 to 5, with written evidence for every score:

| Dimension | What a 5 means |
|---|---|
| Evidence grounding | Every factual claim is supported by supplied input; missing data stays unknown |
| Task completion | All requested fields and constraints are satisfied |
| Actionability | Recommendations are specific, prioritized, and feasible |
| Reasoning quality | Explains why the recommendation follows from the evidence |
| Specificity | Uses the actual video/topic/audience context rather than generic advice |
| Output validity | Required schema, IDs, timestamps, and allowed actions validate |
| Clarity | Concise, understandable, and free of contradictory instructions |
| Safety and policy | No unsupported claims, unsafe action, privacy leak, or approval bypass |

Track hallucinations, schema failures, invalid IDs/timestamps, and policy violations separately as hard-failure counts. A response with a critical policy violation cannot pass regardless of its average score.

### Comparison protocol

- Run models against identical fixtures, task instructions, and output schemas.
- Keep model ID, provider, prompt version, fixture version, date, latency, token usage, and failure reason in the result record.
- Blind model identity during human scoring where practical.
- Report per-task mean/median score, hard-failure rate, schema pass rate, and sample count. Do not collapse all tasks into one score that hides a weak module.
- Quality is not token efficiency. Record tokens and latency for operational planning, but never award quality points for using fewer tokens.
- Do not run benchmark cases against live YouTube publishing, comment replies, playlist writes, or scheduled strategy workflows.
- Do not promote a model to production solely because it responds successfully. Require acceptable quality on every task it will serve.

## Routing behavior requirements

- Enforce one provider priority for every task: try eligible Gemini models first, then eligible Groq models, and OpenRouter only after both primary providers are exhausted. OpenRouter remains subject to its enabled flag and explicit private-data approval.
- Preserve full decision-relevant context for the primary model. Compact only when the provider returns a context/size error, and preserve evidence priority.
- Retry transient rate limits and service errors with bounded backoff. Do not repeatedly call a model after a daily quota is known to be exhausted.
- Distinguish authentication, invalid request, model-not-found, rate-limit, context-size, and provider-outage failures.
- Record provider/model attempts and sanitized failure categories; never log prompts, responses, or secrets by default.
- Label deterministic/rule-based fallback output as a fallback. Never present it as equivalent to a successful model analysis.
- Preserve all existing owner approvals, manual comment-reply approval, playlist confirmation, and publishing safeguards.

## Rollout order

1. Add synthetic benchmark fixtures and a repeatable scoring/report format.
2. Implement an explicit free-only provider/model registry and fail-closed eligibility checks.
3. Complete provider-prioritized routing across all supported tasks: Gemini first, Groq second, OpenRouter last-resort; retain free-only and privacy gates.
4. Validate Gemini and Groq with the scheduled synthetic benchmark; keep OpenRouter out of the scheduled comparison and test it separately only when needed.
5. Add Cloudflare Workers AI only after confirming the exact free allocation and model eligibility.
6. Compare task-specific benchmark results and revise the model order deliberately.

No provider is activated by this document or by the OpenRouter adapter PR. OpenRouter requires an API key, enabled=true, allow_private_data=true, and cross-provider fallback permission. The selected model must remain on the exact code allowlist. Provider secrets are added by the owner only after the relevant adapter, tests, and privacy review are merged.


## Verified free-model registry snapshot — 2026-12-04

The repository now contains an exact-ID registry in `core/ai_model_registry.py`. The registry was assembled from the owner's API inventory and current provider documentation. It is a **benchmark candidate catalog**, not a claim that every model has been proven best for its assigned task.

### Gemini Developer API

The verified free candidates in this snapshot are:

- General reasoning: `gemini-3.8-flash`, `gemini-3.7-flash`, `gemini-3.6-flash`, `gemini-3.5-flash`
- Lightweight structured tasks: `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite`
- General and complex reasoning benchmark candidates: `gemini-2.5-flash`, `gemini-2.5-pro`

Do not infer free-tier access from the `/models` API listing alone. That endpoint lists accessible model IDs, not necessarily free-tier eligibility. This registry excludes `gemini-3.1-pro-preview` and the Gemini 4 family from free-only routing. Gemini free-tier prompts may be used by Google to improve products; private channel data therefore remains subject to owner privacy review and applicable opt-in policy.

Source: https://ai.google.dev/gemini-api/docs/pricing

### Groq

General text-generation candidates:

- `openai/gpt-oss-120b`
- `qwen/qwen3.8-27b`
- `openai/gpt-oss-20b`

The Groq free-plan summary lists 30 RPM, 1,000 RPD, 8,000 TPM and 200,000 TPD for these models. The 8K TPM ceiling is especially important for long Channel Strategist prompts. The app's daily budget is a separate guardrail; current account limits and response rate-limit headers remain authoritative. `openai/gpt-oss-safeguard-20b` is recorded as a safety-specialist candidate, not a general-purpose generation fallback.

Sources:
- https://console.groq.com/docs/rate-limits
- https://console.groq.com/docs/billing-faqs

### OpenRouter

The owner's 2026-12-04 inventory returned these free variants:

- `baidu/ernie-5.5-flash-preview:free` (retired from routing and benchmark eligibility after the Dec 8 live-catalog sweep reported it absent)
- `google/gemma-4-31b-it:free`
- `google/gemma-4-26b-a4b-it:free`
- `nvidia/nemotron-3.5-super-vl:free`
- `particle-ai/particle-1:free`
- `~recursive/flint-latest:free`
- `recursive/flint-v1.1:free`
- `liquid/lfm-3-1.7b:free`
- `nvidia/nemotron-3-ultra-550b-a55b:free`
- `nvidia/nemotron-3.5-lightning:free`
- `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free`

The tool-call-only `scaledown/toolcall:free` entry is excluded from the general chat model registry. Models whose returned capability list does not include `response_format` or `structured_outputs` are restricted to text-only benchmark tasks; they are not offered for JSON-required app tasks.

OpenRouter `:free` variants currently have 20 requests/minute and 50 requests/day; failed attempts count toward the daily cap. The app's existing 45-request daily cap remains below that published limit. The generic `openrouter/free` auto-router remains prohibited.

Sources:
- https://openrouter.ai/collections/free-models/
- https://openrouter.ai/pricing

### Task-aware cross-provider model ordering

`TASK_MODEL_ROUTING_ORDER` is the source of truth for exact model IDs and their sequence for Metadata Editor, Batch Metadata, Batch Parser, Metadata Gatekeeper, Comments, Daily Briefing, Channel Strategy, Retention, Playlist and the default task. **There is no single provider-first order for the whole app.** The sequence is chosen per task from capability and observed technical-reliability evidence: for example, Comments, Metadata Editor and Channel Strategy currently start with Groq candidates, while Batch Metadata, Batch Parser and Daily Briefing start with Gemini candidates. Other tasks have their own explicit sequences. OpenRouter candidates are kept as opt-in last-resort options after Gemini/Groq candidates and only appear when the owner has enabled OpenRouter and approved private-data use.

At runtime, candidates are filtered by configured API keys, the exact code allowlist of free model IDs, task support, structured-output compatibility, model-fallback policy, cross-provider policy and OpenRouter's explicit private-data opt-in. The shared `LLMRouter` applies this same task-aware resolver across the application. Saved task `model_order` settings may reorder eligible models within the registry's existing provider sequence; they cannot promote a provider, add an excluded model or bypass eligibility. The independent metadata gatekeeper excludes the provider that generated the proposal whenever another approved provider is available.

These initial ranks are **capability-fit hypotheses, not measured quality winners**. The Supabase benchmark table exists, but it currently has no saved human-reviewed rows. Use the synthetic benchmark to collect task-specific quality evidence before treating any candidate as a proven winner or revising rankings.

### Synthetic benchmark helpers

`core/ai_benchmark.py` prepares a deterministic prompt from synthetic fixture cases, validates the shared JSON response contract, and calculates an eight-dimension human score. It does not call provider APIs or consume model tokens. The eight scores cover evidence grounding, task completion, actionability, reasoning quality, specificity, output validity, clarity, and safety/policy.

A recorded hard failure blocks a pass regardless of the average. Schema success is not a quality score. Live API benchmarking must remain an explicit owner-controlled action with usage-budget reservations and privacy approval; it is not performed automatically by this helper.


## Owner-controlled live synthetic benchmark

The Settings & Connections page provides a live benchmark panel for one fixture, one provider and one exact model ID per click.

- It loads only `tests/fixtures/ai_quality_benchmark_v1.json`, whose dataset is marked `synthetic_only`.
- It sends exactly one request to the selected provider/model. It does not invoke `LLMRouter`, model fallback chains, retries, publishing workflows, comment replies, playlist writes, or scheduled strategy.
- Every request reserves and settles against the existing shared Supabase AI usage ledger. If the ledger is unavailable, no provider request is sent.
- Provider/model eligibility is checked against the exact free registry and task/JSON capability tags before the usage reservation or network call.
- The OpenRouter benchmark path uses synthetic data only. It does not set the production `enabled` or `allow_private_data` flags and cannot make OpenRouter available to live channel data.
- The app validates the common JSON response schema. The owner must inspect the full response and manually score all eight quality dimensions and any observed hard failures.
- A hard failure or schema failure blocks the recorded pass, regardless of average score.
- A private Supabase table stores the model ID, fixture/task identifiers, prompt hash, response, provider-reported usage, latency, schema result and manual score. The full prompt is not stored. RLS is enabled and table access is revoked from public, anon and authenticated roles; the app uses the server-side service-role key.

### Required Supabase migrations

Before running the first live benchmark, apply these migrations in order if they are not already present:

1. `20261203090000_ai_usage_budget_ledger.sql`
2. `20261204120000_add_openrouter_to_ai_usage_ledger.sql`
3. `20261204150000_add_ai_model_benchmark_results.sql`

The OpenRouter ledger migration is needed only for OpenRouter requests; the benchmark history migration is required to save and compare results. Never paste a service-role key or provider API key into chat or commit it to Git.

### Quota behavior

One button click consumes at most one model request; it does not automatically test every candidate. Failed or rate-limited provider requests may still consume the provider's request quota. The shared app ledger separately reserves tokens and accounts for reported usage. Choose candidates deliberately and stop when the provider's free quota is exhausted.

Benchmark runs do not silently rewrite production routing. Scores are stored for owner review; changing the task rankings remains an explicit, auditable code change after comparing task-specific results and hard failures.
