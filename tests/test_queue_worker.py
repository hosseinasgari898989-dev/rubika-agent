from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.brain import queue_worker
from agent.brain.cloud_state import CloudStateError


def make_item(platform: str, external_id: str, title: str) -> dict:
    return {
        "id": f"{platform}:{external_id}",
        "platform": platform,
        "external_id": external_id,
        "canonical_url": f"https://www.tiktok.com/@creator/video/{external_id}",
        "source_key": "@creator",
        "title": title,
        "caption": "Poppy Playtime edit",
        "published_at": None,
        "media_type": "video",
        "freshness_verified": 1,
        "method": "unit_test",
        "metadata_json": "{}",
        "status": "queued",
        "attempt_count": 0,
    }


class FakeCloud:
    def __init__(self, *args, **kwargs):
        self.owner_reviews = []
        self.items = [
            make_item("tiktok", "7616247520657771796", "First failed candidate"),
            make_item("tiktok", "7616247520657771797", "Success 1"),
            make_item("tiktok", "7616247520657771798", "Success 2"),
            make_item("tiktok", "7616247520657771799", "Success 3"),
            make_item("tiktok", "7616247520657771800", "Success 4"),
            make_item("tiktok", "7616247520657771801", "Remain queued"),
        ]

    def get_publishing_control(self):
        return {"paused": False, "reason_fa": "توقف اضطراری فعال نیست."}

    def get_console_tiktok_sources(self):
        return []

    def get_automation_queue(self, *, status="queued", limit=100, offset=0):
        rows = [dict(item) for item in self.items if item["status"] == status]
        return {"ok": True, "items": rows[offset:offset + limit]}

    def update_automation_queue_item(self, item_id, status, *, error_code=None):
        item = next(item for item in self.items if item["id"] == item_id)
        item["status"] = status
        item["last_error_code"] = error_code
        return {"ok": True, "id": item_id, "status": status}

    def mark_tiktok_owner_review(
        self, item_id, *, reason, has_audio, music_probability=None, has_music=None
    ):
        item = next(item for item in self.items if item["id"] == item_id)
        item["status"] = "failed"
        item["last_error_code"] = "needs_owner_review"
        item["metadata_json"] = json.dumps({
            "owner_review": {
                "state": "pending",
                "reason": reason,
                "original_reason": reason,
                "music_probability": music_probability,
                "has_audio": has_audio,
                "has_music": has_music,
            }
        })
        self.owner_reviews.append({
            "id": item_id, "reason": reason, "music_probability": music_probability,
            "has_audio": has_audio, "has_music": has_music,
        })
        return {"ok": True}

    def get_automation_queue_summary(self):
        result = {}
        for item in self.items:
            result[item["status"]] = result.get(item["status"], 0) + 1
        for key in ("queued", "processing", "sent", "failed", "uncertain", "skipped"):
            result.setdefault(key, 0)
        result["sent_today"] = result["sent"]
        result["usage_day"] = "2026-10-14"
        return result


class QueueWorkerTests(unittest.TestCase):
    def setUp(self):
        environment = patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "fixture-test-channel",
            "RUBIKA_MAIN_CHANNEL_GUID": "",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "",
        })
        environment.start()
        self.addCleanup(environment.stop)
        pin = patch.object(
            queue_worker.test_channel,
            "is_test_channel_guid",
            side_effect=lambda value: str(value or "").strip() == "fixture-test-channel",
        )
        pin.start()
        self.addCleanup(pin.stop)

    def test_test_destination_remains_available_when_main_gate_is_closed(self):
        self.assertIsNone(queue_worker.tiktok_destination_guard_error())

    def test_main_destination_requires_exact_open_gate_and_secret_match(self):
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "main-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "main-guid",
        }):
            self.assertEqual(queue_worker.tiktok_destination_guard_error(), "tiktok_production_gate_closed")
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "main-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "main-guid",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "open",
        }):
            self.assertIsNone(queue_worker.tiktok_destination_guard_error())
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "other-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "main-guid",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "open",
        }):
            self.assertEqual(queue_worker.tiktok_destination_guard_error(), "tiktok_production_destination_mismatch")
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "main-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "main-guid",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "unreadable",
        }):
            self.assertEqual(queue_worker.tiktok_destination_guard_error(), "tiktok_production_gate_closed")
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "main-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "open",
        }):
            self.assertEqual(queue_worker.tiktok_destination_guard_error(), "tiktok_production_destination_invalid")

    def test_unauthorized_main_target_blocks_before_worker_or_d1_access(self):
        with patch.dict("os.environ", {
            "RUBIKA_CHANNEL_GUID": "main-guid",
            "RUBIKA_MAIN_CHANNEL_GUID": "main-guid",
            "RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE": "",
        }):
            with (
                patch.object(queue_worker, "CloudState") as cloud_factory,
                patch.object(queue_worker, "run_one") as run_one,
            ):
                report = queue_worker.run_daily(send_delay_seconds=0)
        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["stop_reason"], "tiktok_production_gate_closed")
        self.assertEqual(report["attempted_count"], 0)
        self.assertEqual(report["sent_count"], 0)
        cloud_factory.assert_not_called()
        run_one.assert_not_called()

    def test_workflow_keeps_shared_test_secret_and_defaults_main_gate_closed(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github" / "workflows" / "daily-queue-processor.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("RUBIKA_CHANNEL_GUID: ${{ secrets.RUBIKA_CHANNEL_GUID }}", workflow)
        self.assertIn("RUBIKA_MAIN_CHANNEL_GUID: ${{ secrets.RUBIKA_MAIN_CHANNEL_GUID }}", workflow)
        self.assertIn("RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE: ${{ vars.RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE || '' }}", workflow)
        self.assertIn('if [[ "$RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE" == "open" && "${{ inputs.force_test_channel }}" != "true" ]]; then', workflow)
        self.assertNotIn('if [[ "$GITHUB_EVENT_NAME" == "schedule" && "$RUBIKA_AGENT_TIKTOK_EDIT_QUEUE_PRODUCTION_GATE" == "open" ]]; then', workflow)
        self.assertIn(
            '      force_test_channel:\n'
            '        description: "Send this manual or chained run to the fixed TEST channel even when the TikTok production gate is open"\n'
            '        required: false\n'
            '        type: boolean\n'
            '        default: false',
            workflow,
        )
        self.assertIn('if [[ "$actual_hash" != "0c939688dd5536447389134ba514e9353a6ef97214de3c4f848adb53e1cd4ab8" ]]; then', workflow)
        self.assertIn('if [[ "$main_hash" == "$actual_hash" ]]; then', workflow)
        self.assertIn('echo "::error::MAIN destination must differ from the pinned TEST channel."', workflow)
        self.assertIn("RUBIKA_CHANNEL_GUID: ${{ secrets.RUBIKA_CHANNEL_GUID }}", workflow.split("Verify Rubika bot and TEST destination without sending a message", 1)[1])
        self.assertIn("RUBIKA_CHANNEL_GUID=%s", workflow)
        self.assertIn('>> "$GITHUB_ENV"', workflow)
        self.assertIn("مقصد این اجرا طبق gate مستقل تعیین شده است.", workflow)
        self.assertNotIn("فقط مقصد تست", workflow)


    def test_emergency_pause_blocks_queue_before_any_claim_or_publish(self):
        cloud = FakeCloud()
        cloud.get_publishing_control = lambda: (_ for _ in ()).throw(CloudStateError("publishing_paused"))
        original_states = [item["status"] for item in cloud.items]

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one") as run_one,
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(report["status"], "blocked")
        self.assertEqual(report["stop_reason"], "publishing_paused")
        self.assertEqual(report["attempted_count"], 0)
        self.assertEqual(report["sent_count"], 0)
        self.assertEqual([item["status"] for item in cloud.items], original_states)
        run_one.assert_not_called()

    def test_failure_sanitizer_keeps_only_allowlisted_music_verdict_fields(self):
        result = queue_worker._safe_failure_diagnostics({
            "music_probability": 0.61,
            "has_audio_stream": True,
            "has_music": True,
            "music_decision_reason": "edit_signal_not_found_by_brain",
            "provider_body": "never expose",
        })
        self.assertEqual(result["music_probability"], 0.61)
        self.assertIs(result["has_audio_stream"], True)
        self.assertIs(result["has_music"], True)
        self.assertNotIn("music_decision_reason", result)

        ambiguous = queue_worker._safe_failure_diagnostics({
            "music_probability": 0.61,
            "has_audio_stream": True,
            "has_music": None,
            "music_decision_reason": "music_probability_ambiguous",
        })
        self.assertIsNone(ambiguous["has_music"])
        self.assertEqual(ambiguous["music_decision_reason"], "music_probability_ambiguous")

        malicious = queue_worker._safe_failure_diagnostics({
            "music_probability": 0.61,
            "has_audio_stream": True,
            "has_music": True,
            "music_decision_reason": "https://provider.invalid/?token=hidden",
        })
        self.assertNotIn("music_decision_reason", malicious)
        self.assertNotIn("provider_body", json.dumps(result))
        self.assertNotIn("never expose", json.dumps(result))

    def test_processes_more_than_four_successes_across_queue_pages(self):
        cloud = FakeCloud()
        cloud.items = [
            make_item("tiktok", str(7700000000000000000 + index), f"Success {index}")
            for index in range(107)
        ]

        def fake_run_one(report_path, platform, output_report, **kwargs):
            payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
            row = payload["candidates"][platform][0]
            return {
                "ok": True, "status": "sent",
                "platform": platform, "external_id": row["id"],
                "title": row["title"], "publishing": True,
            }

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(report["sent_count"], 107)
        self.assertEqual(report["attempted_count"], 107)
        self.assertEqual(report["queue_counts"]["queued"], 0)
        self.assertEqual(report["queue_counts"]["sent"], 107)
        self.assertEqual(report["status"], "sent")

    def test_report_keeps_music_diagnostics_for_pass_ambiguous_no_audio_and_error(self):
        outcomes = [
            {
                "ok": True, "status": "sent", "music_probability": 0.91,
                "has_audio_stream": True,
            },
            {
                "ok": False, "status": "staging_failed",
                "reason": "music_probability_ambiguous",
                "music_probability": 0.42, "has_audio_stream": True,
            },
            {
                "ok": False, "status": "staging_failed", "reason": "no_audio",
                "music_probability": None, "has_audio_stream": False,
            },
            RuntimeError("mocked pipeline error"),
        ]
        cloud = FakeCloud()
        cloud.items = cloud.items[:4]
        calls = {"count": 0}
        def fake_run_one(*_args, **_kwargs):
            index = calls["count"]
            calls["count"] += 1
            outcome = outcomes[index]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(calls["count"], 4)
        self.assertEqual(len(report["results"]), 4)
        passed, ambiguous, no_audio, errored = report["results"]
        for row in report["results"]:
            self.assertIn("music_probability", row)
            self.assertIn("has_audio_stream", row)
        self.assertEqual(passed["music_probability"], 0.91)
        self.assertIs(type(passed["music_probability"]), float)
        self.assertIs(passed["has_audio_stream"], True)
        self.assertEqual(ambiguous["music_probability"], 0.42)
        self.assertIs(type(ambiguous["music_probability"]), float)
        self.assertIs(ambiguous["has_audio_stream"], True)
        self.assertIsNone(no_audio["music_probability"])
        self.assertIs(no_audio["has_audio_stream"], False)
        self.assertIsNone(errored["music_probability"])
        self.assertIsNone(errored["has_audio_stream"])

    def test_owner_approved_review_uses_existing_publish_path_once(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:1]
        cloud.items[0]["metadata_json"] = json.dumps({
            "owner_review": {
                "state": "approved",
                "owner_override": True,
                "owner_override_reason": "edit_signal_not_found_by_brain",
            }
        })
        calls = []

        def fake_run_one(report_path, platform, output_report, **_kwargs):
            payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
            calls.append(payload["queue_context"])
            return {
                "ok": True,
                "status": "sent",
                "platform": platform,
                "external_id": payload["candidates"][platform][0]["id"],
                "title": "Owner-approved TikTok edit",
            }

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "send_tiktok_owner_review_notifications", return_value={"sent": True, "sent_count": 0}),
        ):
            first = queue_worker.run_daily(send_delay_seconds=0)
            second = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(first["sent_count"], 1)
        self.assertEqual(first["results"][0]["status"], "sent")
        self.assertEqual(cloud.items[0]["status"], "sent")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], {
            "id": "tiktok:7616247520657771796",
            "owner_review_state": "approved",
            "owner_override": True,
            "owner_override_reason": "edit_signal_not_found_by_brain",
            "owner_release": False,
        })
        self.assertEqual(second["attempted_count"], 0)
        self.assertEqual(second["queue_counts"]["sent"], 1)

    def test_routes_both_safe_tiktok_review_reasons_without_reviewing_low_resolution(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:3]
        outcomes = [
            {
                "ok": False, "status": "staging_failed",
                "reason": "music_probability_ambiguous",
                "music_decision_reason": "music_probability_ambiguous",
                "music_probability": 0.42, "has_audio_stream": True, "has_music": None,
            },
            {
                "ok": False, "status": "staging_failed",
                "reason": "edit_signal_not_found_by_brain",
                "music_probability": 0.91, "has_audio_stream": True, "has_music": True,
            },
            {
                "ok": False, "status": "staging_failed",
                "reason": "source_below_policy_minimum_resolution",
                "music_probability": 0.91, "has_audio_stream": True, "has_music": True,
            },
        ]
        calls = {"count": 0}

        def fake_run_one(*_args, **_kwargs):
            outcome = outcomes[calls["count"]]
            calls["count"] += 1
            return outcome

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "send_tiktok_owner_review_notifications", return_value={"sent": True, "sent_count": 0}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(calls["count"], 3)
        self.assertEqual(
            [item["reason"] for item in cloud.owner_reviews],
            ["music_probability_ambiguous", "edit_signal_not_found_by_brain"],
        )
        self.assertEqual(report["owner_review_count"], 2)
        self.assertEqual(cloud.items[0]["status"], "failed")
        self.assertEqual(cloud.items[1]["status"], "failed")
        self.assertEqual(cloud.items[2]["status"], "failed")
        self.assertEqual(
            cloud.items[2]["last_error_code"], "source_below_policy_minimum_resolution"
        )
        self.assertIsNone(cloud.owner_reviews[0]["has_music"])
        self.assertIs(cloud.owner_reviews[1]["has_music"], True)

    def test_music_not_detected_failure_is_routed_to_owner_review(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:1]
        outcome = {
            "ok": False,
            "status": "staging_failed",
            "reason": "music_not_detected",
            "music_probability": 0.0619,
            "has_audio_stream": True,
            "has_music": False,
        }
        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", return_value=outcome),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "send_tiktok_owner_review_notifications", return_value={"sent": True, "sent_count": 0}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(report["owner_review_count"], 1)
        self.assertEqual([item["reason"] for item in cloud.owner_reviews], ["music_not_detected"])
        self.assertIs(cloud.owner_reviews[0]["has_audio"], True)
        self.assertIs(cloud.owner_reviews[0]["has_music"], False)
        self.assertEqual(cloud.owner_reviews[0]["music_probability"], 0.0619)

    def test_failure_report_preserves_sanitized_staging_diagnostics(self):
        def fake_run_one(*args, **kwargs):
            return {
                "ok": False,
                "status": "staging_failed",
                "reason": "cloud_sync_failed",
                "failure_details": [
                    {"item": "tiktok:12345", "reason": "download_timeout"},
                    {"item": "bad/path?token=hidden", "reason": "media_validation_failed"},
                ],
                "cloud_sync_errors": [
                    "tiktok:12345:control_api_http_500_item_upsert_failed",
                    "provider response contained https://private.invalid/?token=hidden",
                ],
                "stage": {"found_count": 1, "authorized_count": 1, "staged_count": 0},
                "provider_body": "secret token must not appear",
            }

        with (
            patch.object(queue_worker, "CloudState", FakeCloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        result = report["results"][0]
        self.assertEqual(result["reason"], "cloud_sync_failed")
        self.assertEqual(result["failure_details"][0]["reason"], "download_timeout")
        self.assertEqual(result["failure_details"][1]["item"], "unknown")
        self.assertEqual(result["cloud_sync_errors"][0], "tiktok:12345:control_api_http_500_item_upsert_failed")
        self.assertEqual(result["cloud_sync_errors"][1], "cloud_sync_error")
        self.assertEqual(result["found_count"], 1)
        self.assertEqual(result["authorized_count"], 1)
        self.assertEqual(result["staged_count"], 0)
        self.assertNotIn("provider_body", result)
        self.assertNotIn("private.invalid", json.dumps(result))
        self.assertNotIn("hidden", json.dumps(result))

    def test_cloud_state_http_error_details_reach_queue_report_without_secrets(self):
        def fail_with_cloud_error(*args, **kwargs):
            raise CloudStateError(
                "control_api_http_400_edit_approval_requires_visual_content_and_music_checks",
                status_code=400,
                endpoint_path="/api/brain/items/upsert?token=hidden&channel=private",
            )

        with (
            patch.object(queue_worker, "CloudState", FakeCloud),
            patch.object(queue_worker, "run_one", side_effect=fail_with_cloud_error),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        result = report["results"][0]
        self.assertEqual(
            result["reason"],
            "control_api_http_400_edit_approval_requires_visual_content_and_music_checks",
        )
        self.assertEqual(result["cloud_state_error"], {
            "status_code": 400,
            "endpoint_path": "/api/brain/items/upsert",
            "code": "control_api_http_400_edit_approval_requires_visual_content_and_music_checks",
        })
        serialized = json.dumps(report)
        self.assertNotIn("hidden", serialized)
        self.assertNotIn("private", serialized)
        self.assertNotIn("token", serialized)
        self.assertNotIn("response_body", serialized)

    def test_existing_daily_sent_count_does_not_block_more_tiktok_sends(self):
        cloud = FakeCloud()
        for item in cloud.items[:4]:
            item["status"] = "sent"

        def fake_run_one(report_path, platform, output_report, **kwargs):
            payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
            row = payload["candidates"][platform][0]
            return {"ok": True, "status": "sent", "title": row["title"]}

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one) as mocked_run,
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(mocked_run.call_count, 2)
        self.assertEqual(report["daily_sent_before"], 4)
        self.assertEqual(report["sent_count"], 2)
        self.assertEqual(report["queue_counts"]["sent_today"], 6)

    def test_time_budget_stops_between_items_and_leaves_rest_queued(self):
        cloud = FakeCloud()
        elapsed = [0.0]

        def fake_run_one(report_path, platform, output_report, **kwargs):
            elapsed[0] += 2.0
            return {"ok": True, "status": "sent", "title": "First"}

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(
                time_budget_seconds=1, send_delay_seconds=0,
                clock=lambda: elapsed[0], sleeper=lambda _seconds: None,
            )

        self.assertEqual(report["sent_count"], 1)
        self.assertEqual(report["status"], "time_budget_exhausted")
        self.assertTrue(report["ok"])
        self.assertEqual(cloud.items[0]["status"], "sent")
        self.assertEqual(cloud.items[1]["status"], "queued")
        self.assertEqual(cloud.items[2]["status"], "queued")

    def test_configurable_delay_is_applied_between_successful_sends(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:2]
        sleeps = []

        def fake_run_one(report_path, platform, output_report, **kwargs):
            return {"ok": True, "status": "sent", "title": "Sent"}

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(
                send_delay_seconds=4,
                sleeper=lambda seconds: sleeps.append(seconds),
            )

        self.assertEqual(report["sent_count"], 2)
        self.assertEqual(sleeps, [4])
        self.assertGreaterEqual(report["results"][1]["timings"]["delay_ms"], 0)
        self.assertGreaterEqual(report["timings"]["items"]["delay_ms"], 0)

    def test_rate_limit_requeues_current_item_and_stops_remaining_work(self):
        cloud = FakeCloud()
        calls = []

        def fake_run_one(*_args, **_kwargs):
            calls.append(True)
            return {
                "ok": False, "status": "rate_limited",
                "reason": "rubika_rate_limited",
            }

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(len(calls), 1)
        self.assertEqual(report["status"], "rate_limited")
        self.assertTrue(report["ok"])
        self.assertEqual(cloud.items[0]["status"], "queued")
        self.assertEqual(cloud.items[1]["status"], "queued")
        self.assertEqual(report["attempted_count"], 1)

    def test_worker_main_sends_unlimited_queue_notification_without_name_error(self):
        messages = []
        report = {
            "ok": True,
            "status": "sent",
            "sent_count": 1,
            "failed_count": 0,
            "skipped_count": 0,
            "attempted_count": 1,
            "queue_counts": {"queued": 3, "processing": 0, "sent": 1, "failed": 0,
                             "uncertain": 0, "skipped": 0, "sent_today": 1},
            "inventory_text": "📦 وضعیت صف: در انتظار 3",
            "errors": [],
        }
        with tempfile.TemporaryDirectory() as folder:
            report_path = Path(folder) / "report.json"
            with (
                patch("sys.argv", ["queue_worker", "--time-budget-seconds", "7200", "--send-delay-seconds", "0", "--report", str(report_path)]),
                patch.object(queue_worker, "run_daily", return_value=report),
                patch.object(queue_worker, "send_owner_notification",
                             side_effect=lambda message: (messages.append(message) or {"sent": True})),
            ):
                exit_code = queue_worker.main()

            saved = json.loads(report_path.read_text(encoding="utf-8"))

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(messages), 1)
        self.assertIn("بدون سقف روزانه", messages[0])
        self.assertTrue(saved["final_notification_sent"])

    def test_unsatisfied_delivery_goal_is_not_reported_as_ok(self):
        def fail_staging(*args, **kwargs):
            return {"ok": False, "status": "staging_failed", "reason": "download_failed"}

        cloud = FakeCloud()
        cloud.items = cloud.items[:1]
        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fail_staging),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(report["sent_count"], 0)
        self.assertEqual(report["failed_count"], 1)
        self.assertEqual(report["status"], "failed")
        self.assertFalse(report["ok"])

    def test_uncertain_delivery_stops_run_before_attempting_another_video(self):
        cloud = FakeCloud()
        calls = []

        def fake_run_one(report_path, platform, output_report, **kwargs):
            payload = json.loads(Path(report_path).read_text(encoding="utf-8"))
            row = payload["candidates"][platform][0]
            calls.append(row["id"])
            if len(calls) == 1:
                return {
                    "ok": False,
                    "status": "uncertain",
                    "reason": "delivery_receipt_missing",
                    "delivery": {"status": "uncertain"},
                }
            return {
                "ok": True,
                "status": "sent",
                "platform": platform,
                "external_id": row["id"],
                "title": row["title"],
            }

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(len(calls), 1)
        self.assertEqual(report["attempted_count"], 1)
        self.assertEqual(report["sent_count"], 0)
        self.assertEqual(report["failed_count"], 1)
        self.assertEqual(report["results"][0]["status"], "uncertain")
        self.assertEqual(cloud.items[0]["status"], "uncertain")
        self.assertEqual(cloud.items[1]["status"], "queued")
        self.assertFalse(report["ok"])

    def test_owner_digest_rate_limit_stops_after_the_confirmed_media_send(self):
        cloud = FakeCloud()
        calls = []

        def fake_run_one(*_args, **_kwargs):
            calls.append(True)
            return {"ok": True, "status": "sent", "title": "Sent"}

        def rate_limited_notice(_message):
            return {
                "sent": False,
                "reason": "rubika_digest_edit_rejected",
                "diagnostic": {"status": "ERROR", "code": 429},
            }

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", side_effect=rate_limited_notice),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(len(calls), 1)
        self.assertEqual(report["sent_count"], 1)
        self.assertEqual(report["status"], "rate_limited")
        self.assertTrue(report["ok"])
        self.assertEqual(cloud.items[0]["status"], "sent")
        self.assertEqual(cloud.items[1]["status"], "queued")

    def test_paused_youtube_item_remains_queued_for_later(self):
        cloud = FakeCloud()
        cloud.items = [make_item("youtube", "abcdefghijk", "YouTube must remain queued")]
        cloud.items[0]["canonical_url"] = "https://www.youtube.com/shorts/abcdefghijk"
        cloud.items[0]["freshness_verified"] = 0

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one") as mocked_run,
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        mocked_run.assert_not_called()
        self.assertEqual(cloud.items[0]["status"], "queued")
        self.assertEqual(report["queue_counts"]["queued"], 1)
        self.assertEqual(report["results"][0]["status"], "deferred")
        self.assertEqual(report["results"][0]["queue_state"], "left_queued")



    def test_timing_report_keeps_only_safe_per_item_counts_and_durations(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:1]

        def fake_run_one(_report_path, _platform, _output_report, **kwargs):
            kwargs["timings"].update({
                "download_calls": 1,
                "download_ms": 12.5,
                "checks_calls": 3,
                "checks_ms": 8.25,
                "rubika_calls": 1,
                "rubika_ms": 20.0,
                "worker_ai_calls": 1,
                "worker_ai_ms": 9.0,
                "mega_calls": 2,
                "mega_ms": 5.0,
                "worker_api_calls": 4,
                "worker_api_ms": 6.0,
                "token": "never-store-this",
                "channel_id": "never-store-this-either",
                "message_text": "private",
            })
            return {"ok": True, "status": "sent", "title": "sample"}

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        timing = report["results"][0]["timings"]
        self.assertEqual(timing["download_calls"], 1)
        self.assertEqual(timing["download_ms"], 12.5)
        self.assertEqual(timing["checks_calls"], 3)
        self.assertEqual(timing["send_ms"], 20.0)
        self.assertEqual(timing["worker_ai_calls"], 1)
        self.assertEqual(timing["mega_calls"], 2)
        self.assertEqual(timing["worker_api_calls"], 4)
        self.assertIn("timings", report)
        self.assertEqual(report["timings"]["items_measured"], 1)
        encoded = json.dumps(report["timings"])
        self.assertNotIn("never-store-this", encoded)
        self.assertNotIn("private", encoded)
        self.assertEqual(set(timing), set(queue_worker._TIMING_FIELDS))



    def test_console_source_read_failure_does_not_abort_existing_queue_processing(self):
        class SourceReadFailureCloud(FakeCloud):
            def get_console_tiktok_sources(self):
                raise TimeoutError("private details must not enter the report")

        cloud = SourceReadFailureCloud()
        def fake_run_one(*_args, **_kwargs):
            return {"ok": True, "status": "sent", "title": "Sent through existing queue"}

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one) as mocked_run,
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)

        self.assertEqual(mocked_run.call_count, 6)
        self.assertEqual(report["sent_count"], 6)
        self.assertEqual(report["tiktok_source_overlay_status"],
                         "console_sources_unavailable_using_legacy_six")
        self.assertIs(report["tiktok_account_removals_applied"], False)
        self.assertNotIn("private details", json.dumps(report))


    def _run_with_outcomes(self, cloud, outcomes):
        calls = []

        def fake_run_one(*_args, **_kwargs):
            calls.append(True)
            return dict(outcomes[len(calls) - 1])

        with (
            patch.object(queue_worker, "CloudState", return_value=cloud),
            patch.object(queue_worker, "run_one", side_effect=fake_run_one),
            patch.object(queue_worker, "_mega_inventory", return_value={"available": False}),
            patch.object(queue_worker, "send_owner_notification", return_value={"sent": True}),
            patch.object(queue_worker, "send_tiktok_owner_review_notifications", return_value={"sent": True, "sent_count": 0}),
        ):
            report = queue_worker.run_daily(send_delay_seconds=0)
        return report, len(calls)

    def test_upload_outage_stops_after_two_and_keeps_items_queued(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:5]
        outage = {"ok": False, "status": "failed",
                  "delivery": {"status": "failed", "error": "not_sent_ConnectionError"}}
        report, calls = self._run_with_outcomes(cloud, [outage] * 5)
        self.assertEqual(calls, 2)
        self.assertEqual([item["status"] for item in cloud.items], ["queued"] * 5)
        self.assertEqual(report["failed_count"], 0)
        self.assertEqual(report["stop_reason"], "rubika_upload_unavailable")
        self.assertFalse(report["ok"])

    def test_single_not_sent_item_does_not_block_the_queue(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:4]
        outage = {"ok": False, "status": "failed",
                  "delivery": {"status": "failed", "error": "not_sent_ConnectionError"}}
        sent = {"ok": True, "status": "sent", "title": "Sent"}
        report, calls = self._run_with_outcomes(cloud, [outage, sent, outage, sent])
        self.assertEqual(calls, 4)
        self.assertEqual([item["status"] for item in cloud.items], ["queued", "sent", "queued", "sent"])
        self.assertNotIn("stop_reason", report)

    def test_third_counted_not_sent_try_fails_the_item(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:2]
        cloud.items[0]["last_error_code"] = "not_sent_connectionerror_try2"
        outage = {"ok": False, "status": "failed",
                  "delivery": {"status": "failed", "error": "not_sent_ConnectionError"}}
        sent = {"ok": True, "status": "sent", "title": "Sent"}
        with patch.object(cloud, "update_automation_queue_item",
                          wraps=cloud.update_automation_queue_item) as update:
            report, _ = self._run_with_outcomes(cloud, [sent, outage])
        self.assertEqual([item["status"] for item in cloud.items], ["failed", "sent"])
        update.assert_any_call(cloud.items[0]["id"], "failed",
                               error_code="not_sent_ConnectionError_try3")
        self.assertIn("not_sent_retry_limit", [row["error"] for row in report["errors"]])

    def test_not_sent_try_is_not_counted_during_an_outage(self):
        cloud = FakeCloud()
        cloud.items = cloud.items[:1]
        cloud.items[0]["last_error_code"] = "not_sent_connectionerror_try2"
        outage = {"ok": False, "status": "failed",
                  "delivery": {"status": "failed", "error": "not_sent_ConnectionError"}}
        self._run_with_outcomes(cloud, [outage])
        self.assertEqual(cloud.items[0]["status"], "queued")


if __name__ == "__main__":
    unittest.main()
