from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent.brain.delivery import deliver_with_retry
from agent.brain.e2e_from_report import _release_ledger_entry, _select_candidates, _tiktok_publish_checks_pass
from agent.brain.inspector import inspect_media, sha256_file
from agent.brain.models import Candidate, InspectionResult
from agent.brain.normalizer import NormalizeError, normalize_video_square_1080
from agent.brain.official import evaluate_official_media
from agent.brain.pipeline import stage_edit_batch
from agent.brain.policy import (
    evaluate_edit_candidate,
    format_official_mob_caption,
    precheck_edit_candidate,
)


class BrainModelPolicyTests(unittest.TestCase):
    def candidate(self, **changes):
        values = dict(
            platform="tiktok",
            canonical_url="https://www.tiktok.com/@meloaep_/video/7616247520657771796",
            external_id="7616247520657771796",
            title="Huggy Wuggy Poppy Playtime fan edit",
            caption="#PoppyPlaytime #edit",
            source_key="meloaep_",
            media_type="video",
            source_tier="unknown",
        )
        values.update(changes)
        return Candidate(**values)

    def inspection(self, **changes):
        values = dict(
            ok=True, media_type="video", sha256="a" * 64, size_bytes=1_000_000,
            mime_type="video/mp4", width=1080, height=1920, duration_seconds=12.5,
            has_audio=True, video_codec="h264", audio_codec="aac",
        )
        values.update(changes)
        return InspectionResult(**values)

    def moderation(self, **changes):
        values = {"has_music": True}
        values.update(changes)
        return values

    def test_metadata_cannot_replace_content_moderation(self):
        result = evaluate_edit_candidate(self.candidate(), self.inspection())
        self.assertEqual(result.decision, "needs_review")
        self.assertTrue(result.requires_review)
        self.assertIn("music_detection_review_required", result.warnings)

    def test_good_candidate_with_explicit_moderation_is_eligible(self):
        result = evaluate_edit_candidate(
            self.candidate(), self.inspection(), moderation=self.moderation()
        )
        self.assertEqual(result.decision, "eligible")
        self.assertTrue(result.eligible)

    def test_tiktok_final_gate_passes_with_keyword_audio_and_music_without_visual_field(self):
        self.assertTrue(_tiktok_publish_checks_pass(
            self.candidate(),
            {"has_audio": True},
            {"has_music": True, "music_probability": 0.70},
        ))

    def test_tiktok_final_gate_rejects_missing_caption_and_hashtag_keyword(self):
        candidate = self.candidate(title="Unrelated gameplay", caption="#gaming", hashtags=("#edit",))
        self.assertFalse(_tiktok_publish_checks_pass(
            candidate, {"has_audio": True}, {"has_music": True},
        ))

    def test_tiktok_final_gate_rejects_missing_audio_stream(self):
        self.assertFalse(_tiktok_publish_checks_pass(
            self.candidate(),
            {"has_audio": False},
            {"has_music": False, "music_detection_method": "python_no_audio_stream"},
        ))

    def test_tiktok_final_gate_rejects_ambiguous_music(self):
        self.assertFalse(_tiktok_publish_checks_pass(
            self.candidate(),
            {"has_audio": True},
            {"music_probability": 0.55, "music_decision_reason": "music_probability_ambiguous"},
        ))

    def test_owner_no_music_override_removes_only_the_music_rejection(self):
        candidate = self.candidate(source_policy={
            "owner_override": True,
            "owner_override_reason": "music_not_detected",
        })
        approved = evaluate_edit_candidate(
            candidate, self.inspection(), moderation=self.moderation(has_music=False),
        )
        self.assertNotIn("music_not_detected", approved.reasons)
        self.assertTrue(approved.eligible, approved.reasons)

        ordinary = evaluate_edit_candidate(
            self.candidate(), self.inspection(), moderation=self.moderation(has_music=False),
        )
        self.assertIn("music_not_detected", ordinary.reasons)

    def test_tiktok_final_gate_accepts_no_music_only_with_owner_override(self):
        candidate = self.candidate(source_policy={
            "owner_override": True,
            "owner_override_reason": "music_not_detected",
        })
        self.assertTrue(_tiktok_publish_checks_pass(
            candidate, {"has_audio": True}, {"has_music": False},
        ))
        self.assertFalse(_tiktok_publish_checks_pass(
            self.candidate(), {"has_audio": True}, {"has_music": False},
        ))

    def test_tiktok_final_gate_rejects_low_music_probability(self):
        self.assertFalse(_tiktok_publish_checks_pass(
            self.candidate(),
            {"has_audio": True},
            {"has_music": False, "music_probability": 0.10},
        ))

    def test_tiktok_final_gate_rejects_missing_keyword_result_fail_closed(self):
        with patch("agent.brain.e2e_from_report.has_required_any_keyword", return_value=None):
            self.assertFalse(_tiktok_publish_checks_pass(
                self.candidate(), {"has_audio": True}, {"has_music": True},
            ))

    def test_duplicate_external_id_is_rejected(self):
        result = evaluate_edit_candidate(
            self.candidate(), self.inspection(), seen_external_ids={"7616247520657771796"},
            moderation=self.moderation(),
        )
        self.assertIn("duplicate_external_id", result.reasons)
        self.assertEqual(result.decision, "rejected")

    def test_duplicate_hash_is_rejected(self):
        result = evaluate_edit_candidate(
            self.candidate(), self.inspection(), seen_hashes={"a" * 64},
            moderation=self.moderation(),
        )
        self.assertIn("duplicate_file_hash", result.reasons)

    def test_selected_tiktok_source_is_not_rejected_by_extra_negative_text_gate(self):
        result = evaluate_edit_candidate(
            self.candidate(title="Worst game ever - Poppy Playtime edit"),
            self.inspection(), moderation=self.moderation(),
        )
        self.assertTrue(result.eligible, result.reasons)
        self.assertTrue(result.checks["python_text_insult_signal"])
        self.assertNotIn("negative_or_insulting_text_signal", result.reasons)

    def test_non_tiktok_metadata_keeps_existing_negative_text_filter(self):
        result = evaluate_edit_candidate(
            self.candidate(
                platform="instagram",
                canonical_url="https://www.instagram.com/reel/AbCdEf_1234/",
                title="Poppy Playtime sucks - worst game ever",
            ),
            self.inspection(), moderation=self.moderation(),
        )
        self.assertIn("negative_or_insulting_text_signal", result.reasons)

    def test_missing_edit_marker_is_routed_to_owner_review_without_ai_edit_questions(self):
        candidate = self.candidate(
            title="Poppy Playtime character montage",
            caption="Huggy Wuggy and Catnap #playtime",
        )
        result = evaluate_edit_candidate(
            candidate, self.inspection(), moderation=self.moderation()
        )
        self.assertEqual(result.decision, "rejected")
        self.assertIn("edit_signal_not_found_by_brain", result.reasons)
        self.assertNotIn("is_edit", result.checks)
        self.assertNotIn("high_effort", result.checks)

    def test_compound_poppy_edit_hashtag_is_detected_in_caption(self):
        candidate = self.candidate(
            title="Yesterday was the anniversary of Poppy Playtime",
            caption="#poppyplaytime #poppyplaytimeedit #smyxae",
            source_key="smyxae",
            source_policy={
                "require_poppy_relevance_check": True,
                "require_edit_signal_check": True,
                "require_brain_quality_check": False,
                "minimum_source_short_side": 480,
                "output_format": "square_1080x1080",
            },
        )
        self.assertNotIn(
            "edit_signal_not_found_by_brain",
            precheck_edit_candidate(candidate),
        )
        result = evaluate_edit_candidate(
            candidate,
            self.inspection(),
            moderation=self.moderation(),
        )
        self.assertNotIn("is_edit", result.checks)
        self.assertEqual(result.decision, "eligible", result.reasons)

    def test_missing_poppy_metadata_is_rejected_locally(self):
        result = evaluate_edit_candidate(
            self.candidate(title="Unrelated gameplay", caption="#gaming"),
            self.inspection(), moderation=self.moderation(),
        )
        self.assertIn("required_keyword_missing", result.reasons)

    def test_no_music_is_not_eligible(self):
        result = evaluate_edit_candidate(
            self.candidate(), self.inspection(), moderation=self.moderation(has_music=False)
        )
        self.assertIn("music_not_detected", result.reasons)

    def test_image_or_audio_does_not_enter_edit_video_track(self):
        candidate = self.candidate(media_type="image")
        result = evaluate_edit_candidate(candidate, self.inspection(), moderation=self.moderation())
        self.assertIn("edit_track_requires_video", result.reasons)

    def test_official_caption_keeps_original_and_translation(self):
        caption = format_official_mob_caption("Official announcement", "اطلاعیه رسمی")
        self.assertEqual(
            caption,
            "ماب انترتینمنت پستی منتشر کرد و گفت:\nOfficial announcement\n\nترجمه متن:\nاطلاعیه رسمی",
        )

    def test_empty_official_caption_does_not_invent_text(self):
        self.assertIsNone(format_official_mob_caption(None, None))

    def test_candidate_rejects_non_https_urls(self):
        with self.assertRaises(ValueError):
            self.candidate(canonical_url="http://www.tiktok.com/@creator/video/123")

    def test_official_media_track_does_not_apply_edit_filters(self):
        candidate = self.candidate(
            platform="mob_official", canonical_url="https://www.mobentertainment.com/news",
            external_id="mob-1", title="Official news", media_type="image", source_tier="official",
        )
        result = evaluate_official_media(
            candidate,
            InspectionResult(True, "image", "b" * 64, 100_000, "image/jpeg", 1600, 900),
        )
        self.assertEqual(result.decision, "eligible")
        self.assertEqual(result.checks["track"], "official_mob_news")


class InspectorTests(unittest.TestCase):
    def test_image_file_is_verified_and_hashed(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.png"
            Image.new("RGB", (1080, 1080), (10, 20, 30)).save(path)
            result = inspect_media(path)
            self.assertTrue(result.ok)
            self.assertEqual(result.media_type, "image")
            self.assertEqual(result.width, 1080)
            self.assertEqual(result.height, 1080)
            self.assertEqual(result.sha256, sha256_file(path))

    def test_audio_media_requires_audio_stream(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp3"
            path.write_bytes(b"test")
            probe = {
                "streams": [{"codec_type": "audio", "codec_name": "mp3"}],
                "format": {"duration": "4.5"},
            }
            completed = subprocess.CompletedProcess([], 0, json.dumps(probe), "")
            with patch("agent.brain.inspector.subprocess.run", return_value=completed):
                result = inspect_media(path)
            self.assertTrue(result.ok)
            self.assertEqual(result.media_type, "audio")
            self.assertEqual(result.duration_seconds, 4.5)

    def test_invalid_video_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sample.mp4"
            path.write_bytes(b"not a video")
            completed = subprocess.CompletedProcess([], 1, "", "invalid")
            with patch("agent.brain.inspector.subprocess.run", return_value=completed):
                result = inspect_media(path)
            self.assertFalse(result.ok)
            self.assertIn("media_probe_failed", result.errors)


class PipelineTests(unittest.TestCase):
    def _candidate(self, platform, external_id):
        host = {
            "tiktok": "www.tiktok.com",
            "youtube": "www.youtube.com",
            "instagram": "www.instagram.com",
        }[platform]
        return Candidate(
            platform=platform,
            canonical_url=f"https://{host}/test/{external_id}",
            external_id=external_id,
            title="Poppy Playtime Huggy Wuggy edit",
            caption="#PoppyPlaytime #edit",
            source_key="meloaep_" if platform == "tiktok" else "@test",
            media_type="video",
        )

    @staticmethod
    def _moderation(_candidate, _path):
        return {"has_music": True}

    def test_pipeline_requires_every_source_count_before_batch_is_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            def download(candidate):
                path = Path(folder) / (candidate.platform + "-" + candidate.external_id + ".mp4")
                path.write_bytes((candidate.platform + candidate.external_id).encode())
                return path

            def inspect(path, kind=None):
                raw = Path(path).read_bytes()
                return InspectionResult(
                    True, "video", hashlib.sha256(raw).hexdigest(), 100_000, "video/mp4",
                    1080, 1080, 3.0, True, "h264", "aac",
                )

            result = stage_edit_batch(
                [self._candidate("tiktok", "t1"), self._candidate("youtube", "y1")],
                required_counts={"tiktok": 1, "youtube": 1},
                download=download, moderate=self._moderation,
                output_dir=Path(folder) / "normalized", inspector=inspect,
            )
            self.assertEqual(result.status, "ready")
            self.assertTrue(result.ready_for_review)
            self.assertFalse(result.ready_to_publish)
            self.assertEqual(len(result.staged), 2)

    def test_python_rejects_irrelevant_metadata_before_download(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self._candidate("tiktok", "unrelated")
            candidate = Candidate(
                platform=candidate.platform,
                canonical_url=candidate.canonical_url,
                external_id=candidate.external_id,
                title="Unrelated gameplay",
                caption="#gaming",
                source_key=candidate.source_key,
                media_type="video",
            )
            result = stage_edit_batch(
                [candidate], required_counts={"tiktok": 1},
                download=lambda _candidate: self.fail("irrelevant candidate must not download"),
                moderate=self._moderation,
                output_dir=Path(folder) / "normalized",
            )
        self.assertEqual(result.status, "partial")
        self.assertEqual(result.skipped[0]["reason"], "required_keyword_missing")

    def test_pipeline_skips_music_model_when_video_has_no_audio(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self._candidate("tiktok", "silent")
            def download(_candidate):
                path = Path(folder) / "silent.mp4"
                path.write_bytes(b"silent video")
                return path
            def inspect(_path, _kind=None):
                raw = b"silent video"
                return InspectionResult(
                    True, "video", hashlib.sha256(raw).hexdigest(), 100_000,
                    "video/mp4", 1080, 1080, 3.0, False, "h264", None,
                )
            result = stage_edit_batch(
                [candidate], required_counts={"tiktok": 1},
                download=download,
                moderate=lambda *_: self.fail("must not call AI without audio"),
                output_dir=Path(folder) / "normalized",
                inspector=inspect,
            )
        self.assertEqual(result.skipped[0]["reason"], "no_audio")
        self.assertIsNone(result.skipped[0]["music_probability"])
        self.assertIs(result.skipped[0]["has_audio_stream"], False)

    def test_pipeline_keeps_numeric_probability_for_ambiguous_music(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self._candidate("tiktok", "ambiguous")
            def download(_candidate):
                path = Path(folder) / "ambiguous.mp4"
                path.write_bytes(b"ambiguous video")
                return path
            def inspect(path, _kind=None):
                raw = Path(path).read_bytes()
                return InspectionResult(
                    True, "video", hashlib.sha256(raw).hexdigest(), 100_000,
                    "video/mp4", 1080, 1080, 3.0, True, "h264", "aac",
                )
            result = stage_edit_batch(
                [candidate], required_counts={"tiktok": 1},
                download=download,
                moderate=lambda *_: {
                    "music_probability": 0.42,
                    "music_decision_reason": "music_probability_ambiguous",
                },
                output_dir=Path(folder) / "normalized",
                inspector=inspect,
            )
        row = result.skipped[0]
        self.assertEqual(row["reason"], "music_probability_ambiguous")
        self.assertEqual(row["music_probability"], 0.42)
        self.assertIs(type(row["music_probability"]), float)
        self.assertIs(row["has_audio_stream"], True)

    def test_pipeline_error_keeps_known_audio_stream_and_null_probability(self):
        with tempfile.TemporaryDirectory() as folder:
            candidate = self._candidate("tiktok", "moderation-error")
            def download(_candidate):
                path = Path(folder) / "moderation-error.mp4"
                path.write_bytes(b"moderation error video")
                return path
            def inspect(path, _kind=None):
                raw = Path(path).read_bytes()
                return InspectionResult(
                    True, "video", hashlib.sha256(raw).hexdigest(), 100_000,
                    "video/mp4", 1080, 1080, 3.0, True, "h264", "aac",
                )
            def fail_moderation(*_args):
                raise RuntimeError("mock provider failure")
            result = stage_edit_batch(
                [candidate], required_counts={"tiktok": 1},
                download=download, moderate=fail_moderation,
                output_dir=Path(folder) / "normalized",
                inspector=inspect,
            )
        row = result.skipped[0]
        self.assertEqual(row["reason"], "pipeline_error_RuntimeError")
        self.assertIsNone(row["music_probability"])
        self.assertIs(row["has_audio_stream"], True)

    def test_partial_batch_never_reports_ready(self):
        with tempfile.TemporaryDirectory() as folder:
            def download(candidate):
                path = Path(folder) / "only-tiktok.mp4"
                path.write_bytes(b"one candidate")
                return path

            def inspect(path, kind=None):
                raw = Path(path).read_bytes()
                return InspectionResult(
                    True, "video", hashlib.sha256(raw).hexdigest(), 100_000, "video/mp4",
                    1080, 1080, 3.0, True, "h264", "aac",
                )

            result = stage_edit_batch(
                [self._candidate("tiktok", "t1")],
                required_counts={"tiktok": 1, "youtube": 1},
                download=download, moderate=self._moderation,
                output_dir=Path(folder) / "normalized", inspector=inspect,
            )
            self.assertEqual(result.status, "partial")
            self.assertFalse(result.ready_to_publish)


class DeliveryStateMachineTests(unittest.TestCase):
    def test_success_deletes_local_and_retains_remote_staging_copy(self):
        events = []
        result = deliver_with_retry(
            item_id="tiktok:7616247520657771796",
            send=lambda: {"status": "OK", "message_id": "m1"},
            record_attempt=lambda n, status, code: events.append((n, status, code)),
            delete_local=lambda: events.append(("local", "deleted")),
            sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["cleanup"], "local_complete_remote_retained")
        self.assertIn(("local", "deleted"), events)
        self.assertNotIn(("remote", "deleted"), events)

    def test_failed_local_cleanup_keeps_remote_copy(self):
        result = deliver_with_retry(
            item_id="tiktok:7616247520657771796",
            send=lambda: {"status": "OK", "message_id": "cleanup-test-message"},
            record_attempt=lambda *_: None,
            delete_local=lambda: (_ for _ in ()).throw(OSError()),
            sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "sent")
        self.assertEqual(result["cleanup"], "pending")

    def test_retries_definite_rejections_three_times_then_stops(self):
        events = []
        calls = []
        result = deliver_with_retry(
            item_id="instagram:abc",
            send=lambda: (calls.append(1) or {"status": "ERROR"}),
            record_attempt=lambda n, status, code: events.append((n, status, code)),
            delete_local=lambda: self.fail("must retain failed media"),
            max_attempts=3, sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(len(calls), 3)
        self.assertFalse(any(event[1] == "sent" for event in events))

    def test_ambiguous_response_stops_without_retry_or_delete(self):
        calls = []
        result = deliver_with_retry(
            item_id="tiktok:123",
            send=lambda: (calls.append(1) or {}),
            record_attempt=lambda *_: None,
            delete_local=lambda: self.fail("must retain uncertain media"),
            sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(calls), 1)

    def test_transport_exception_is_uncertain_and_never_retried(self):
        calls = []
        result = deliver_with_retry(
            item_id="tiktok:123",
            send=lambda: (calls.append(1) or (_ for _ in ()).throw(TimeoutError())),
            record_attempt=lambda *_: None,
            delete_local=lambda: self.fail("must retain uncertain media"),
            sleeper=lambda _: None,
        )
        self.assertEqual(result["status"], "uncertain")
        self.assertEqual(len(calls), 1)

    def test_attempt_count_cannot_exceed_three(self):
        with self.assertRaises(ValueError):
            deliver_with_retry(
                item_id="x", send=lambda: {"status": "ERROR"},
                record_attempt=lambda *_: None, delete_local=lambda: None,
                max_attempts=4,
            )


class NormalizerGuardTests(unittest.TestCase):
    def test_720_square_source_can_be_upscaled_to_square_1080_without_cropping(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            destination = Path(folder) / "delivery.mp4"
            source.write_bytes(b"fake 720 square source")

            source_info = InspectionResult(
                True, "video", "a" * 64, 500_000, "video/mp4",
                720, 720, 17.5, True, "h264", "aac",
            )
            output_info = InspectionResult(
                True, "video", "b" * 64, 800_000, "video/mp4",
                1080, 1080, 17.5, True, "h264", "aac",
            )

            def fake_inspect(path, kind=None, **kwargs):
                return source_info if Path(path) == source else output_info

            def fake_ffmpeg(command, **kwargs):
                self.assertIn("pad=1080:1080:(ow-iw)/2:(oh-ih)/2:color=black", " ".join(command))
                self.assertIn("flags=lanczos", " ".join(command))
                Path(command[-1]).write_bytes(b"fake normalized square output")
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch("agent.brain.normalizer.inspect_media", side_effect=fake_inspect), patch("agent.brain.normalizer.allow_upscale", return_value=True):
                with patch("agent.brain.normalizer.subprocess.run", side_effect=fake_ffmpeg):
                    result = normalize_video_square_1080(source, destination)

            self.assertEqual((result["width"], result["height"]), (1080, 1080))
            self.assertFalse(result["source_native_1080"])
            self.assertTrue(result["upscaled"])

    def test_normalizer_refuses_same_source_and_destination(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "video.mp4"
            file.write_bytes(b"not a real video")
            with self.assertRaises(NormalizeError):
                normalize_video_square_1080(file, file)


class E2ECandidateSelectionTests(unittest.TestCase):
    def test_candidate_limit_and_offset_are_respected(self):
        rows = [
            {
                "id": video_id,
                "url": f"https://www.tiktok.com/@meloaep_/video/{video_id}",
                "title": f"Poppy Playtime fan edit {video_id}",
                "caption": "#PoppyPlaytime #edit",
                "author": "meloaep_",
            }
            for video_id in ("7616247520657771796", "7616247520657771797", "7616247520657771798")
        ]
        with tempfile.TemporaryDirectory() as folder:
            report = Path(folder) / "discovery.json"
            report.write_text(
                json.dumps({"candidates": {"tiktok": rows}}),
                encoding="utf-8",
            )
            selected = _select_candidates(
                report, "tiktok", set(), set(), limit=1, offset=1
            )
        self.assertEqual([candidate.external_id for candidate in selected], ["7616247520657771797"])




class OwnerReleaseLedgerTests(unittest.TestCase):
    def _report(self, folder, item_id, owner_release):
        path = Path(folder) / "report.json"
        path.write_text(json.dumps({
            "queue_context": {"id": item_id, "owner_release": owner_release},
        }), encoding="utf-8")
        return path

    def test_explicit_owner_release_unlocks_uncertain_and_sending_rows(self):
        for status in ("uncertain", "sending"):
            with self.subTest(status=status), tempfile.TemporaryDirectory() as folder:
                item_id = "tiktok:owner-release-" + status
                items = {item_id: {"status": status}}
                report_path = self._report(folder, item_id, True)
                self.assertTrue(_release_ledger_entry(report_path, items))
                self.assertEqual(items[item_id]["status"], "ready")

    def test_without_explicit_owner_release_or_for_sent_rows_nothing_is_unlocked(self):
        with tempfile.TemporaryDirectory() as folder:
            item_id = "tiktok:owner-release-no-confirmation"
            items = {item_id: {"status": "uncertain"}}
            report_path = self._report(folder, item_id, False)
            self.assertFalse(_release_ledger_entry(report_path, items))
            self.assertEqual(items[item_id]["status"], "uncertain")

        with tempfile.TemporaryDirectory() as folder:
            item_id = "tiktok:owner-release-already-sent"
            items = {item_id: {"status": "sent"}}
            report_path = self._report(folder, item_id, True)
            self.assertFalse(_release_ledger_entry(report_path, items))
            self.assertEqual(items[item_id]["status"], "sent")

if __name__ == "__main__":
    unittest.main()
