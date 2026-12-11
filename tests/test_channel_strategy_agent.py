"""Safety tests for the scheduled channel strategist."""

import json
import unittest
from unittest.mock import Mock, patch

import requests
from datetime import date, datetime, timezone

import core.channel_strategy_agent as strategy_agent

from core.channel_strategy_agent import (
    classify_metadata_change, _complete_reach_value, _benchmarkable_video_rows,
    _aggregate_video_analytics_rows, _youtube_analytics_today,
    _extract_gemini_candidate_text, _dict_list, _string_list,
    DEFAULT_STRATEGY_MODEL, DEFAULT_STRATEGY_FALLBACKS,
    DEFAULT_GROQ_STRATEGY_MODEL, DEFAULT_GROQ_STRATEGY_FALLBACKS,
)
from youtube_analytics_connector import rank_channel_video_opportunities


class ChannelStrategyClassificationTests(unittest.TestCase):
    def test_title_case_and_whitespace_is_minor(self):
        classification, _, changed = classify_metadata_change(
            {"title": "Build AI Agents in Python!", "description": "Same", "tags": []},
            {"title": "  BUILD AI AGENTS IN PYTHON!  ", "description": "Same", "tags": []},
        )
        self.assertEqual(classification, "minor")
        self.assertEqual(changed, ["title"])

    def test_title_punctuation_change_is_major(self):
        classification, _, _ = classify_metadata_change(
            {"title": "GPT-4.1 for Python!", "description": "Same", "tags": []},
            {"title": "GPT 4 1 for Python", "description": "Same", "tags": []},
        )
        self.assertEqual(classification, "major")
    def test_title_word_rewrite_is_major(self):
        classification, _, changed = classify_metadata_change(
            {"title": "Build AI Agents in Python", "description": "Same", "tags": []},
            {"title": "Create Better AI Agents with Python", "description": "Same", "tags": []},
        )
        self.assertEqual(classification, "major")
        self.assertEqual(changed, ["title"])

    def test_emoji_change_is_major_even_when_words_match(self):
        classification, _, _ = classify_metadata_change(
            {"title": "Build AI Agents 🚀", "description": "Same", "tags": []},
            {"title": "Build AI Agents 🔥", "description": "Same", "tags": []},
        )
        self.assertEqual(classification, "major")

    def test_number_change_is_major(self):
        classification, _, _ = classify_metadata_change(
            {"title": "5 AI tools for students", "description": "Same", "tags": []},
            {"title": "7 AI tools for students", "description": "Same", "tags": []},
        )
        self.assertEqual(classification, "major")

    def test_tag_reordering_and_case_only_changes_are_no_change(self):
        classification, reason, changed = classify_metadata_change(
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI", "Gemini"]},
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["gemini", " ai "]},
            source_text="AI tools Learn Gemini",
        )
        self.assertEqual(classification, "none")
        self.assertEqual(changed, [])
        self.assertIn("identical", reason.lower())

    def test_two_source_grounded_added_tags_are_minor(self):
        classification, _, changed = classify_metadata_change(
            {"title": "AI tools", "description": "Learn Gemini and Python workflows", "tags": ["AI"]},
            {"title": "AI tools", "description": "Learn Gemini and Python workflows", "tags": ["AI", "Gemini", "Python"]},
            source_text="AI tools Learn Gemini and Python workflows",
        )
        self.assertEqual(classification, "minor")
        self.assertEqual(changed, ["tags"])

    def test_unsupported_tag_addition_is_major(self):
        classification, _, _ = classify_metadata_change(
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI"]},
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI", "Guaranteed income"]},
            source_text="AI tools Learn Gemini",
        )
        self.assertEqual(classification, "major")

    def test_tag_removal_is_major(self):
        classification, _, _ = classify_metadata_change(
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI", "Gemini"]},
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI"]},
            source_text="AI tools Learn Gemini",
        )
        self.assertEqual(classification, "major")

    def test_combined_field_change_is_major(self):
        classification, _, _ = classify_metadata_change(
            {"title": "AI tools!", "description": "Learn Gemini", "tags": ["AI"]},
            {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI", "Gemini"]},
            source_text="AI tools Learn Gemini",
        )
        self.assertEqual(classification, "major")

    def test_only_confirmed_standard_videos_enter_peer_benchmarks(self):
        rows = [
            {"video_id": "long0000001", "duration_seconds": 240, "creator_content_type": "VIDEO_ON_DEMAND", "format_group": "Standard videos"},
            {"video_id": "short000001", "duration_seconds": 45, "creator_content_type": "SHORTS", "format_group": "Shorts"},
            {"video_id": "unknown00001", "duration_seconds": 160, "creator_content_type": "UNSPECIFIED", "format_group": "Format unconfirmed"},
        ]
        benchmarkable = _benchmarkable_video_rows(rows)
        self.assertEqual([row["video_id"] for row in benchmarkable], ["long0000001"])
    def test_analytics_reporting_date_uses_pacific_time_not_runner_utc(self):
        # 04:55 UTC on Nov 15 is still Nov 14 in Pacific Time.
        now = datetime(2026, 11, 15, 4, 55, tzinfo=timezone.utc)
        self.assertEqual(_youtube_analytics_today(now), date(2026, 11, 14))

    def test_complete_reach_data_is_available_to_ranking(self):
        status = "Loaded daily reach reports for all 28 selected days. CTR is impression-weighted across those reports."
        self.assertEqual(_complete_reach_value(status, 1250), 1250)
        self.assertEqual(_complete_reach_value(status, 0.037), 0.037)

    def test_partial_reach_data_with_at_least_90_percent_coverage_is_usable(self):
        status = "Partial reach coverage: reports are available for 26 of 28 selected days."
        self.assertEqual(_complete_reach_value(status, 1250), 1250)
        self.assertEqual(_complete_reach_value(status, 0.037), 0.037)

    def test_partial_reach_data_below_90_percent_coverage_is_not_used(self):
        status = "Partial reach coverage: reports are available for 22 of 28 selected days."
        self.assertIsNone(_complete_reach_value(status, 1250))
        self.assertIsNone(_complete_reach_value(status, 0.037))

    def test_creator_content_type_metrics_are_aggregated_without_losing_format(self):
        rows = [
            {"creatorContentType": "SHORTS", "views": 60, "estimatedMinutesWatched": 30, "averageViewDuration": 30, "averageViewPercentage": 50, "likes": 4},
            {"creatorContentType": "SHORTS", "views": 40, "estimatedMinutesWatched": 20, "averageViewDuration": 30, "averageViewPercentage": 75, "likes": 2},
        ]
        metrics, content_type = _aggregate_video_analytics_rows(rows)
        self.assertEqual(content_type, "SHORTS")
        self.assertEqual(metrics["views"], 100)
        self.assertEqual(metrics["likes"], 6)
        self.assertAlmostEqual(metrics["averageViewPercentage"], 60.0)

    def test_mixed_creator_content_types_remain_unconfirmed(self):
        rows = [
            {"creatorContentType": "SHORTS", "views": 60},
            {"creatorContentType": "VIDEO_ON_DEMAND", "views": 40},
        ]
        metrics, content_type = _aggregate_video_analytics_rows(rows)
        self.assertEqual(content_type, "MIXED")
        self.assertEqual(metrics["views"], 100)

    def test_under_three_minute_uploads_can_be_ranked_in_their_own_duration_group(self):
        period = "2026-10-16..2026-11-12"
        rows = [
            {"video_id": "short000001", "format_group": "Under-3-minute uploads (format unconfirmed)", "ctr_period": period, "ctr_percent": 1.2, "impressions": 250, "views": 300, "average_view_percentage": 40},
            {"video_id": "short000002", "format_group": "Under-3-minute uploads (format unconfirmed)", "ctr_period": period, "ctr_percent": 5.0, "impressions": 250, "views": 300, "average_view_percentage": 60},
            {"video_id": "short000003", "format_group": "Under-3-minute uploads (format unconfirmed)", "ctr_period": period, "ctr_percent": 5.5, "impressions": 250, "views": 300, "average_view_percentage": 55},
            {"video_id": "short000004", "format_group": "Under-3-minute uploads (format unconfirmed)", "ctr_period": period, "ctr_percent": 4.8, "impressions": 250, "views": 300, "average_view_percentage": 58},
        ]
        ranked = rank_channel_video_opportunities(rows, limit=10, derived_metrics_allowed=True)
        self.assertEqual([item["video_id"] for item in ranked], ["short000001"])
        self.assertTrue(ranked[0]["reasons"][0].startswith("Thumbnail CTR is "))

    def test_missing_reach_metric_stays_unavailable_even_with_complete_coverage(self):
        status = "Loaded daily reach reports for all 28 selected days."
        self.assertIsNone(_complete_reach_value(status, None))

    def test_identical_metadata_is_no_change(self):
        current = {"title": "AI tools", "description": "Learn Gemini", "tags": ["AI"]}
        self.assertEqual(classify_metadata_change(current, current)[0], "none")

class GrowthEvidencePromptTests(unittest.TestCase):
    def test_growth_evidence_is_included_in_compact_strategy_package(self):
        snapshot = {
            "growth_evidence": {
                "status": "available",
                "period": {"current_start": "2026-11-01", "current_end": "2026-11-28"},
                "video_scope_count": 1,
                "videos": [{
                    "video_id": "video000001",
                    "title": "AI tools tutorial",
                    "creator_content_type": "VIDEO_ON_DEMAND",
                    "reports": {
                        "search_terms": {
                            "status": "available",
                            "rows": [{"insightTrafficSourceDetail": "gemini ai tools", "views": 12}],
                            "note": "Some search terms may be suppressed.",
                        },
                    },
                }],
                "channel": {},
            },
        }
        compact = strategy_agent._build_compact_strategy_evidence(
            snapshot,
            opportunity_count=2,
            unscored_count=0,
            description_chars=80,
            trend_count=0,
        )
        self.assertEqual(compact["growth_evidence"]["video_scope_count"], 1)
        self.assertEqual(
            compact["growth_evidence"]["videos"][0]["reports"]["search_terms"]["rows"][0]["insightTrafficSourceDetail"],
            "gemini ai tools",
        )

    def test_growth_evidence_cannot_authorize_metadata_or_custom_scoring(self):
        instructions = strategy_agent._strategy_prompt_instructions(
            cadence="daily",
            min_confidence_auto_publish=0.60,
            learning_feedback="",
            provider="gemini",
            include_growth_evidence=True,
        )
        self.assertIn("never expands eligible video IDs", instructions)
        self.assertIn("Do not calculate custom ratios, cohorts, or scores", instructions)


class GeminiStructuredResponseTests(unittest.TestCase):
    def test_extracts_visible_json_text_and_skips_thought_parts(self):
        payload = {
            "candidates": [{
                "finishReason": "STOP",
                "content": {"parts": [
                    {"text": "internal thought", "thought": True},
                    {"text": '{"executive_summary":"ok"}'},
                ]},
            }]
        }
        self.assertEqual(
            _extract_gemini_candidate_text(payload),
            '{"executive_summary":"ok"}',
        )

    def test_truncated_output_has_actionable_max_tokens_error(self):
        payload = {
            "candidates": [{
                "finishReason": "MAX_TOKENS",
                "content": {"parts": [{"text": '{"executive_summary":'}]},
            }]
        }
        with self.assertRaisesRegex(ValueError, "MAX_TOKENS"):
            _extract_gemini_candidate_text(payload)

    def test_missing_candidate_text_is_reported(self):
        with self.assertRaisesRegex(ValueError, "no candidates"):
            _extract_gemini_candidate_text({"candidates": []})

    def test_non_stop_finish_reason_is_reported(self):
        payload = {
            "candidates": [{
                "finishReason": "SAFETY",
                "content": {"parts": []},
            }]
        }
        with self.assertRaisesRegex(ValueError, "SAFETY"):
            _extract_gemini_candidate_text(payload)

    def test_malformed_model_arrays_are_normalized_safely(self):
        self.assertEqual(_dict_list(None, 5), [])
        self.assertEqual(_dict_list([{"a": 1}, None, "bad"], 5), [{"a": 1}])
        self.assertEqual(_dict_list([{"n": i} for i in range(8)], 3), [{"n": 0}, {"n": 1}, {"n": 2}])
        self.assertEqual(_string_list(None, 5), [])
        self.assertEqual(_string_list([" AI ", None, 7, "", "Gemini"], 5), ["AI", "Gemini"])

    def test_stream_reader_collects_chunks_until_stop_and_reports_first_chunk(self):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"candidates":[{"content":{"parts":[{"text":"{\\\"executive_summary\\\":"}]}}]}',
            'data: {"candidates":[{"content":{"parts":[{"text":"\\\"ok\\\"}"}]}}]}',
            'data: {"candidates":[{"finishReason":"STOP"}]}',
        ]
        progress = []
        with patch.object(strategy_agent.time, "monotonic", side_effect=[10.0, 10.2, 10.4, 10.5, 10.6]):
            text, metadata = strategy_agent._consume_gemini_stream(
                response, progress_callback=progress.append,
                model="gemini-3.6-flash", attempt=1, started_at=10.0,
            )
        self.assertEqual(text, '{"executive_summary":"ok"}')
        self.assertEqual(metadata["finish_reason"], "STOP")
        self.assertEqual(progress[0]["phase"], "streaming")
        self.assertEqual(progress[-1]["phase"], "stream_complete")
        self.assertEqual(progress[-1]["chars_received"], len(text))

    def test_stream_reader_rejects_missing_terminal_finish_reason(self):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"candidates":[{"content":{"parts":[{"text":"partial"}]}}]}',
        ]
        with self.assertRaisesRegex(ValueError, "before a final STOP"):
            strategy_agent._consume_gemini_stream(response)

    def test_strategy_generation_retries_read_timeouts_once_to_limit_budget_waste(self):
        report = {
            "executive_summary": "ok",
            "patterns": [],
            "growth_actions": [],
            "content_ideas": [],
            "metadata_candidates": [],
        }
        response = Mock()
        response.status_code = 200
        response.iter_lines.return_value = [
            "data: " + json.dumps({"candidates": [{
                "content": {"parts": [{"text": json.dumps(report)}]}
            }]}),
            'data: {"candidates":[{"finishReason":"STOP"}]}',
        ]
        response.close = Mock()
        with (
            patch.object(
                strategy_agent, "_list_available_strategy_models",
                return_value={"gemini-3.8-flash"},
            ),
            patch.object(
                strategy_agent.requests, "post",
                side_effect=[
                    requests.ReadTimeout("first timeout"),
                    response,
                ],
            ) as post,
            patch.object(strategy_agent.time, "sleep") as sleep,
        ):
            result, used_model = strategy_agent.generate_strategy_report(
                {}, "test-api-key"
            )

        self.assertEqual(result["executive_summary"], "ok")
        self.assertEqual(used_model, "gemini-3.8-flash")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(
            [call.kwargs["timeout"] for call in post.call_args_list],
            [(15, 150), (15, 150)],
        )
        self.assertTrue(all(call.kwargs["stream"] for call in post.call_args_list))
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [1])
        self.assertEqual(
            post.call_args_list[0].kwargs["json"]["generationConfig"]["maxOutputTokens"],
            2200,
        )


class GeminiGroqFallbackTests(unittest.TestCase):
    @staticmethod
    def _gemini_http_error(status_code):
        response = Mock()
        response.status_code = status_code
        response.json.return_value = {
            "error": {"status": "NOT_FOUND", "message": "configured model unavailable"}
        }
        response.text = "configured model unavailable"
        response.close = Mock()
        return response

    @staticmethod
    def _gemini_success(report):
        response = Mock()
        response.status_code = 200
        response.iter_lines.return_value = [
            "data: " + json.dumps({
                "candidates": [{"content": {"parts": [{"text": json.dumps(report)}]}}],
            }),
            'data: {"candidates":[{"finishReason":"STOP"}]}',
        ]
        response.close = Mock()
        return response

    @staticmethod
    def _groq_success(report):
        response = Mock()
        response.status_code = 200
        response.iter_lines.return_value = [
            "data: " + json.dumps({
                "choices": [{"delta": {"content": json.dumps(report)}, "finish_reason": None}]
            }),
            'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]
        response.close = Mock()
        return response

    def setUp(self):
        self.report = {
            "executive_summary": "Recovered using the Groq fallback.",
            "patterns": [],
            "growth_actions": [],
            "content_ideas": [],
            "metadata_candidates": [],
        }

    def test_ranked_route_does_not_apply_the_legacy_groq_2500_token_prompt_cap(self):
        videos = [
            {
                "video_id": f"video_{index}",
                "title": f"AI tutorial {index}",
                "views": 10000 - index * 100,
                "average_view_percentage": 42.5,
                "subscribers_gained": 12 - index,
                "opportunity_score": 100 - index,
                "reasons": ["CTR below same-format peers", "Subscriber conversion opportunity"],
                "current_metadata": {
                    "title": f"AI tutorial {index}",
                    "description": f"Source description {index}. " * 160,
                    "tags": [f"tag-{tag}" for tag in range(25)],
                },
            }
            for index in range(25)
        ]
        snapshot = {
            "cadence": "daily",
            "benchmarks": {"median_ctr_percent": 4.0, "median_average_view_percentage": 40.0},
            "metrics_period": {"current_start": "2026-10-01", "current_end": "2026-10-28"},
            "catalogue": {"uploads_found": 311, "videos_with_analytics": 114},
            "channel_metrics": {"views": 12000, "subscribersGained": 30},
            "previous_channel_metrics": {"views": 10000, "subscribersGained": 24},
            "period_deltas_percent": {"views": 20.0},
            "traffic_sources": [{"source": "YT_SEARCH", "views": 200}] * 20,
            "daily_trend": [{"day": f"day-{i}", "views": i} for i in range(90)],
            "channel_intelligence": {
                "timing_by_weekday": [{"weekday": "Monday", "views": i} for i in range(60)],
                "title_features": {"long_values": ["data"] * 60},
            },
            "top_videos_by_views": videos[:10],
            "top_videos_by_subscriber_conversion": videos[:10],
            "opportunities": videos,
            "unscored_short_duration_uploads": videos,
        }
        captured = {}

        class FakeRankedRouter:
            def __init__(self, config, task):
                self.task = task

            def generate(self, prompt, *, response_validator=None, progress_callback=None):
                captured["prompt"] = prompt
                raw_text = json.dumps(self_report)
                if response_validator:
                    response_validator(raw_text)
                return raw_text, "Groq", DEFAULT_GROQ_STRATEGY_MODEL

        self_report = self.report
        with patch("core.llm.LLMRouter", FakeRankedRouter):
            result, model_used = strategy_agent.generate_strategy_report(
                snapshot,
                "gemini-key",
                groq_api_key="groq-key",
                model_order=[
                    ("groq", DEFAULT_GROQ_STRATEGY_MODEL),
                    ("gemini", DEFAULT_STRATEGY_MODEL),
                ],
            )

        prompt_tokens = strategy_agent._estimate_strategy_input_tokens(captured["prompt"])
        self.assertGreater(prompt_tokens, 2500)
        self.assertLessEqual(prompt_tokens, 5600)
        self.assertIn("Return JSON with exactly these top-level keys", captured["prompt"])
        self.assertEqual(model_used, f"groq:{DEFAULT_GROQ_STRATEGY_MODEL}")
        self.assertEqual(result["executive_summary"], self.report["executive_summary"])

    def test_gemini_models_are_attempted_in_the_configured_order_before_groq(self):
        responses = [
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._groq_success(self.report),
        ]
        progress = []
        with (
            patch.object(strategy_agent.requests, "post", side_effect=responses) as post,
            patch.object(strategy_agent.time, "sleep"),
        ):
            result, model_used = strategy_agent.generate_strategy_report(
                {}, "gemini-key",
                model=DEFAULT_STRATEGY_MODEL,
                fallback_models=list(DEFAULT_STRATEGY_FALLBACKS),
                groq_api_key="groq-key",
                groq_model=DEFAULT_GROQ_STRATEGY_MODEL,
                groq_fallback_models=list(DEFAULT_GROQ_STRATEGY_FALLBACKS),
                progress_callback=progress.append,
            )

        expected_gemini_order = [DEFAULT_STRATEGY_MODEL, *DEFAULT_STRATEGY_FALLBACKS]
        actual_gemini_order = [
            call.args[0].split("/models/", 1)[1].split(":", 1)[0]
            for call in post.call_args_list[:len(expected_gemini_order)]
        ]
        self.assertEqual(actual_gemini_order, expected_gemini_order)
        self.assertEqual(post.call_count, len(expected_gemini_order) + 1)
        self.assertEqual(model_used, f"groq:{DEFAULT_GROQ_STRATEGY_MODEL}")
        self.assertEqual(result["executive_summary"], self.report["executive_summary"])

        groq_payload = post.call_args_list[len(expected_gemini_order)].kwargs["json"]
        self.assertEqual(groq_payload["model"], DEFAULT_GROQ_STRATEGY_MODEL)
        self.assertEqual(groq_payload["reasoning_effort"], "low")
        self.assertFalse(groq_payload["include_reasoning"])
        self.assertEqual(groq_payload["response_format"], {"type": "json_object"})
        self.assertTrue(groq_payload["stream"])
        self.assertTrue(any(event.get("provider") == "groq" for event in progress))

    def test_last_configured_gemini_fallback_wins_and_groq_is_not_called(self):
        responses = [
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._gemini_success(self.report),
        ]
        with patch.object(strategy_agent.requests, "post", side_effect=responses) as post:
            result, model_used = strategy_agent.generate_strategy_report(
                {}, "gemini-key",
                model=DEFAULT_STRATEGY_MODEL,
                fallback_models=list(DEFAULT_STRATEGY_FALLBACKS),
                groq_api_key="groq-key",
            )

        self.assertEqual(model_used, DEFAULT_STRATEGY_FALLBACKS[-1])
        self.assertEqual(result["executive_summary"], self.report["executive_summary"])
        self.assertEqual(post.call_count, 3)
        self.assertNotIn("groq", post.call_args_list[-1].args[0])

    def test_gemini_authentication_error_does_not_switch_to_groq(self):
        response = self._gemini_http_error(401)
        with patch.object(strategy_agent.requests, "post", return_value=response) as post:
            with self.assertRaisesRegex(RuntimeError, "authentication failed"):
                strategy_agent.generate_strategy_report(
                    {}, "bad-gemini-key",
                    fallback_models=list(DEFAULT_STRATEGY_FALLBACKS),
                    groq_api_key="groq-key",
                )
        post.assert_called_once()

    def test_groq_fallback_uses_compacted_prompt_and_matching_budget_reservation(self):
        from core.ai_usage import AIUsageBudgetError

        opportunities = [
            {
                "video_id": f"video_{index}",
                "title": f"AI tutorial {index}",
                "views": 1000 - index,
                "opportunity_score": 100 - index,
                "current_metadata": {
                    "title": f"AI tutorial {index}",
                    "description": (f"Source description {index}. " * 180),
                    "tags": [f"tag-{tag}" for tag in range(20)],
                },
            }
            for index in range(25)
        ]
        snapshot = {
            "cadence": "daily",
            "derived_metrics_allowed": True,
            "opportunities": opportunities,
            "top_videos_by_views": opportunities[:5],
            "top_videos_by_subscriber_conversion": opportunities[:5],
            "unscored_short_duration_uploads": [],
            "daily_trend": [{"day": f"2026-11-{index:02d}", "views": index} for index in range(1, 29)],
            "channel_metrics": {"views": 12000, "subscribersGained": 30},
            "previous_channel_metrics": {"views": 10000, "subscribersGained": 24},
            "period_deltas_percent": {"views": 20.0},
            "channel_intelligence": {"timing_by_weekday": [{"weekday": "Monday"}] * 20},
        }
        budget = Mock()
        budget.reserve.side_effect = [
            AIUsageBudgetError("Gemini daily token budget reached"),
            {"provider": "groq", "reserved_tokens": 4500},
        ]
        with (
            patch.object(strategy_agent, "_strategy_usage_budget", return_value=budget),
            patch.object(
                strategy_agent.requests, "post",
                return_value=self._groq_success(self.report),
            ) as post,
        ):
            result, model_used = strategy_agent.generate_strategy_report(
                snapshot, "gemini-key", groq_api_key="groq-key"
            )

        groq_prompt = post.call_args.kwargs["json"]["messages"][0]["content"]
        reserved_prompt = budget.reserve.call_args_list[1].args[2]
        self.assertEqual(groq_prompt, reserved_prompt)
        self.assertEqual(budget.reserve.call_args_list[1].args[3], 2000)
        self.assertEqual(post.call_args.kwargs["json"]["max_completion_tokens"], 2000)
        self.assertLessEqual(strategy_agent._estimate_strategy_input_tokens(groq_prompt), 2500)
        self.assertNotIn("Source description 0. " * 30, groq_prompt)
        self.assertIn('"video_id":"video_0"', groq_prompt)
        self.assertIn('"video_id":"video_3"', groq_prompt)
        self.assertNotIn('"video_id":"video_4"', groq_prompt)
        self.assertIn("Source description 0.", groq_prompt)
        self.assertEqual(model_used, f"groq:{DEFAULT_GROQ_STRATEGY_MODEL}")
        self.assertEqual(result["executive_summary"], self.report["executive_summary"])

    def test_groq_120b_unavailable_advances_to_20b(self):
        responses = [
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._gemini_http_error(404),
            self._groq_success(self.report),
        ]
        with patch.object(strategy_agent.requests, "post", side_effect=responses) as post:
            result, model_used = strategy_agent.generate_strategy_report(
                {}, "gemini-key",
                model=DEFAULT_STRATEGY_MODEL,
                fallback_models=list(DEFAULT_STRATEGY_FALLBACKS),
                groq_api_key="groq-key",
                groq_model=DEFAULT_GROQ_STRATEGY_MODEL,
                groq_fallback_models=list(DEFAULT_GROQ_STRATEGY_FALLBACKS),
            )
        self.assertEqual(post.call_count, 5)
        self.assertEqual(post.call_args_list[3].kwargs["json"]["model"], DEFAULT_GROQ_STRATEGY_MODEL)
        self.assertEqual(post.call_args_list[4].kwargs["json"]["model"], DEFAULT_GROQ_STRATEGY_FALLBACKS[0])
        self.assertEqual(model_used, f"groq:{DEFAULT_GROQ_STRATEGY_FALLBACKS[0]}")
        self.assertEqual(result["executive_summary"], self.report["executive_summary"])

    def test_groq_stream_rejects_missing_terminal_stop(self):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"choices":[{"delta":{"content":"partial JSON"},"finish_reason":null}]}',
            "data: [DONE]",
        ]
        with self.assertRaisesRegex(ValueError, "before a final stop"):
            strategy_agent._consume_groq_stream(response)

    def test_groq_stream_requires_final_stop_and_discards_reasoning_field(self):
        response = Mock()
        response.iter_lines.return_value = [
            'data: {"choices":[{"delta":{"reasoning":"not shown","content":"{\\"executive_summary\\":"},"finish_reason":null}]}',
            'data: {"choices":[{"delta":{"content":"\\"ok\\"}"},"finish_reason":"stop"}]}',
            "data: [DONE]",
        ]
        progress = []
        text, metadata = strategy_agent._consume_groq_stream(
            response,
            progress_callback=progress.append,
            model=DEFAULT_GROQ_STRATEGY_MODEL,
            started_at=10.0,
        )
        self.assertEqual(text, '{"executive_summary":"ok"}')
        self.assertEqual(metadata["finish_reason"], "stop")
        self.assertTrue(all(event.get("provider") == "groq" for event in progress))


    def test_gemini_and_groq_strategy_prompts_are_bounded_independently(self):
        videos = [
            {
                "video_id": f"video_{index}",
                "title": f"AI tutorial {index}",
                "url": f"https://youtube.com/watch?v=video_{index}",
                "views": 10000 - index * 100,
                "average_view_percentage": 42.5,
                "subscribers_gained": 12 - index,
                "opportunity_score": 100 - index,
                "reasons": ["CTR below same-format peers", "Subscriber conversion opportunity"],
                "current_metadata": {
                    "title": f"AI tutorial {index}",
                    "description": f"Source description {index}. " * 160,
                    "tags": [f"tag-{tag}" for tag in range(25)],
                },
            }
            for index in range(25)
        ]
        snapshot = {
            "cadence": "daily",
            "benchmarks": {"median_ctr_percent": 4.0, "median_average_view_percentage": 40.0},
            "metrics_period": {"current_start": "2026-10-01", "current_end": "2026-10-28"},
            "catalogue": {"uploads_found": 311, "videos_with_analytics": 114},
            "channel_metrics": {"views": 12000, "subscribersGained": 30},
            "previous_channel_metrics": {"views": 10000, "subscribersGained": 24},
            "period_deltas_percent": {"views": 20.0},
            "traffic_sources": [{"source": "YT_SEARCH", "views": 200}] * 20,
            "daily_trend": [{"day": f"day-{i}", "views": i} for i in range(90)],
            "channel_intelligence": {
                "timing_by_weekday": [{"weekday": "Monday", "views": i} for i in range(60)],
                "title_features": {"long_values": ["data"] * 60},
            },
            "top_videos_by_views": videos[:10],
            "top_videos_by_subscriber_conversion": videos[:10],
            "opportunities": videos,
            "unscored_short_duration_uploads": videos,
        }

        gemini_prompt = strategy_agent._build_compact_strategy_prompt(
            snapshot,
            cadence="daily",
            learning_feedback="Large learning context " * 500,
            min_confidence_auto_publish=0.75,
            provider="gemini",
        )
        groq_prompt = strategy_agent._build_groq_fallback_prompt(
            gemini_prompt,
            snapshot,
            min_confidence_auto_publish=0.75,
            learning_feedback="Large learning context " * 500,
        )

        self.assertLessEqual(strategy_agent._estimate_strategy_input_tokens(gemini_prompt), 5600)
        self.assertLessEqual(strategy_agent._estimate_strategy_input_tokens(groq_prompt), 2500)
        self.assertLess(len(groq_prompt), len(gemini_prompt))
        self.assertIn("factual_evidence", gemini_prompt)
        self.assertIn("factual_evidence", groq_prompt)
        self.assertIn("metadata-quality", gemini_prompt.lower())
        self.assertIn("video_0", groq_prompt)
        self.assertIn("current_metadata", groq_prompt)



class RankedPromptBudgetRegressionTests(unittest.TestCase):
    def test_large_nested_optional_context_is_bounded_without_losing_ranked_opportunities(self):
        huge_text = "audience insight " * 500
        snapshot = {
            "cadence": "daily",
            "channel_metrics": {"views": 12000, "subscribersGained": 30},
            "previous_channel_metrics": {"views": 10000, "subscribersGained": 24},
            "opportunities": [
                {
                    "video_id": "trustedvideo1",
                    "title": "AI tools tutorial",
                    "creator_content_type": "VIDEO_ON_DEMAND",
                    "views": 1200,
                    "subscribers_gained": 8,
                    "impressions": 5000,
                    "ctr_percent": 2.4,
                    "average_view_percentage": 42.0,
                    "current_metadata": {
                        "title": "AI tools tutorial",
                        "description": "A grounded description of useful AI tools.",
                        "tags": ["AI tools", "tutorial"],
                    },
                }
            ],
            "channel_intelligence": {
                f"signal_{index}": [{"summary": huge_text, "detail": huge_text} for _ in range(20)]
                for index in range(30)
            },
            "rag_metadata_context": huge_text * 10,
            "growth_evidence": {
                "status": "available",
                "channel": {
                    "audience_demographics": {
                        "status": "available",
                        "rows": [{"ageGroup": "18-24", "gender": "female", "viewerPercentage": 42.0}],
                    }
                },
                "videos": [],
            },
        }

        prompt = strategy_agent._build_compact_strategy_prompt(
            snapshot,
            cadence="daily",
            learning_feedback=huge_text,
            provider="ranked",
        )

        self.assertLessEqual(strategy_agent._estimate_strategy_input_tokens(prompt), 5600)
        self.assertIn("trustedvideo1", prompt)
        self.assertIn('"subscribers_gained":8', prompt)
        self.assertIn("creator_content_type", prompt)


if __name__ == "__main__":
    unittest.main()
