import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.youtube_reporting_cache import (
    clear_reporting_job_cache,
    find_active_reporting_job,
    list_reporting_items,
    remember_reporting_job,
)


class FakeRequest:
    def __init__(self, callback):
        self.callback = callback

    def execute(self):
        return self.callback()


class FakeJobs:
    def __init__(self, parent):
        self.parent = parent

    def list(self, **kwargs):
        self.parent.calls.append(dict(kwargs))
        return FakeRequest(lambda: self.parent.pages.pop(0))


class FakeReporting:
    def __init__(self, pages):
        self.pages = list(pages)
        self.calls = []
        self._jobs = FakeJobs(self)

    def jobs(self):
        return self._jobs


class ReportingJobCacheTests(unittest.TestCase):
    def setUp(self):
        clear_reporting_job_cache()

    def tearDown(self):
        clear_reporting_job_cache()

    def test_activity_and_reach_share_one_jobs_list_request(self):
        reporting = FakeReporting([{
            "jobs": [
                {"id": "activity-job", "reportTypeId": "channel_basic_a3"},
                {"id": "reach-job", "reportTypeId": "channel_reach_basic_a1"},
            ]
        }])

        activity = find_active_reporting_job(reporting, "channel_basic_a3")
        reach = find_active_reporting_job(reporting, "channel_reach_basic_a1")

        self.assertEqual(activity["id"], "activity-job")
        self.assertEqual(reach["id"], "reach-job")
        self.assertEqual(len(reporting.calls), 1)
        self.assertEqual(reporting.calls[0]["pageSize"], 50)

    def test_newly_created_job_is_remembered_without_relisting(self):
        reporting = FakeReporting([{"jobs": []}])

        self.assertIsNone(find_active_reporting_job(reporting, "channel_reach_basic_a1"))
        created_job = {
            "id": "created-reach-job",
            "reportTypeId": "channel_reach_basic_a1",
        }
        remember_reporting_job(reporting, created_job)

        cached = find_active_reporting_job(reporting, "channel_reach_basic_a1")

        self.assertEqual(cached["id"], "created-reach-job")
        self.assertEqual(len(reporting.calls), 1)


    def test_expired_job_is_not_returned(self):
        reporting = FakeReporting([{
            "jobs": [{
                "id": "expired",
                "reportTypeId": "channel_basic_a3",
                "expireTime": "2020-01-01T00:00:00Z",
            }]
        }])

        self.assertIsNone(find_active_reporting_job(reporting, "channel_basic_a3"))
        self.assertEqual(len(reporting.calls), 1)

    def test_bounded_pagination_finds_job_on_second_page(self):
        reporting = FakeReporting([
            {"jobs": [], "nextPageToken": "page-2"},
            {"jobs": [{"id": "reach-job", "reportTypeId": "channel_reach_basic_a1"}]},
        ])

        job = find_active_reporting_job(reporting, "channel_reach_basic_a1")

        self.assertEqual(job["id"], "reach-job")
        self.assertEqual(len(reporting.calls), 2)
        self.assertEqual(reporting.calls[1]["pageToken"], "page-2")

    def test_same_reporting_query_is_shared_between_callers(self):
        reporting = FakeReporting([{
            "reports": [{"id": "report-1"}, {"id": "report-2"}]
        }])
        resource = reporting.jobs()

        first = list_reporting_items(
            resource, "reports", cache_owner=reporting,
            cache_namespace="activity", jobId="job-1", startTimeAtOrAfter="2026-12-01",
        )
        second = list_reporting_items(
            resource, "reports", cache_owner=reporting,
            cache_namespace="activity", jobId="job-1", startTimeAtOrAfter="2026-12-01",
        )

        self.assertEqual(first, second)
        self.assertEqual(len(reporting.calls), 1)

    def test_different_report_windows_are_not_mixed(self):
        reporting = FakeReporting([
            {"reports": [{"id": "report-dec-1"}]},
            {"reports": [{"id": "report-dec-2"}]},
        ])
        resource = reporting.jobs()

        first = list_reporting_items(
            resource, "reports", cache_owner=reporting,
            cache_namespace="reach", jobId="reach-job", startTimeAtOrAfter="2026-12-01",
        )
        second = list_reporting_items(
            resource, "reports", cache_owner=reporting,
            cache_namespace="reach", jobId="reach-job", startTimeAtOrAfter="2026-12-02",
        )

        self.assertNotEqual(first, second)
        self.assertEqual(len(reporting.calls), 2)

    def test_transient_429_retries_once_then_caches_success(self):
        error = RuntimeError("rate limited")
        error.resp = SimpleNamespace(status=429)
        reporting = FakeReporting([
            {"reports": [{"id": "report-after-retry"}]},
        ])
        resource = reporting.jobs()
        request = Mock()
        request.execute.side_effect = [error, {"reports": [{"id": "report-after-retry"}]}]
        resource.list = Mock(return_value=request)

        with patch("core.youtube_reporting_cache.time.sleep"):
            first = list_reporting_items(
                resource, "reports", cache_owner=reporting,
                cache_namespace="reach", jobId="reach-job",
            )
            second = list_reporting_items(
                resource, "reports", cache_owner=reporting,
                cache_namespace="reach", jobId="reach-job",
            )

        self.assertEqual(first, second)
        self.assertEqual(resource.list.call_count, 2)

    def test_429_is_cached_briefly_to_prevent_repeated_bursts(self):
        error = RuntimeError("quota exceeded")
        error.resp = SimpleNamespace(status=429)
        reporting = FakeReporting([])
        reporting.jobs().list = Mock(side_effect=error)

        with patch("core.youtube_reporting_cache.time.sleep"):
            with self.assertRaises(RuntimeError):
                find_active_reporting_job(reporting, "channel_basic_a3")
            with self.assertRaises(RuntimeError):
                find_active_reporting_job(reporting, "channel_reach_basic_a1")

        self.assertEqual(reporting.jobs().list.call_count, 2)


if __name__ == "__main__":
    unittest.main()
