import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient

import douyin_translate_app.app as app_module
from douyin_translate_app.content_store import DouyinItem

from douyin_translate_app.job_store import WorkflowJobStore
from douyin_translate_app.workflow import (
    NoSpeechDetected,
    WorkflowServices,
    run_workflow,
)


class FakeWorkflowServices:
    def __init__(
        self,
        *,
        speech=True,
        original_path="source.mp4",
        dubbed_path="dubbed.mp4",
        music=None,
        failure=None,
    ):
        self.calls = []
        self.speech = speech
        self.original_path = original_path
        self.dubbed_path = dubbed_path
        self.music = music or []
        self.failure = failure

    def capture(self, share_text):
        self.calls.append("capture")
        return {"video_id": "video-1", "video_path": self.original_path}

    def translate_speech(self, video_id):
        self.calls.append("speech")
        if isinstance(self.speech, Exception):
            raise self.speech
        if self.failure:
            raise self.failure
        return {"speech_detected": bool(self.speech)}

    def translate_caption(self, video_id):
        self.calls.append("caption")
        return {"caption": "English caption"}

    def dub(self, video_id):
        self.calls.append("dub")
        return {"media_path": self.dubbed_path}

    def get_item(self, video_id):
        self.calls.append("item")
        return {
            "video_id": video_id,
            "video_path": self.original_path,
            "caption_en": "English caption",
        }

    def recommend_music(self, item):
        self.calls.append("music")
        return self.music

    def services(self):
        return WorkflowServices(
            capture=self.capture,
            translate_speech=self.translate_speech,
            translate_caption=self.translate_caption,
            dub=self.dub,
            get_item=self.get_item,
            recommend_music=self.recommend_music,
        )


class WorkflowJobStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.store = WorkflowJobStore(self.root / "jobs.sqlite3")

    def tearDown(self):
        self.temporary.cleanup()

    def test_job_store_persists_and_lists_newest_first(self):
        first = self.store.create("https://v.douyin.com/first/", "smart")
        second = self.store.create("https://v.douyin.com/second/", "original")

        reopened = WorkflowJobStore(self.root / "jobs.sqlite3")

        self.assertEqual(reopened.get(first["job_id"])["mode"], "smart")
        self.assertEqual(reopened.list()[0]["job_id"], second["job_id"])

    def test_job_store_updates_json_result(self):
        job = self.store.create("share text", "trending")

        updated = self.store.update(
            job["job_id"],
            status="ready",
            stage="publish",
            progress=100,
            result={"video_id": "123", "music_recommendations": [{"title": "Song"}]},
        )

        self.assertEqual(updated["status"], "ready")
        self.assertEqual(updated["result"]["video_id"], "123")
        self.assertEqual(self.store.get(job["job_id"])["result"]["music_recommendations"][0]["title"], "Song")

    def test_job_store_marks_only_running_jobs_interrupted(self):
        running = self.store.create("one", "smart")
        ready = self.store.create("two", "original")
        self.store.update(running["job_id"], status="running")
        self.store.update(ready["job_id"], status="ready")

        self.assertEqual(self.store.mark_running_interrupted(), 1)

        interrupted = self.store.get(running["job_id"])
        self.assertEqual(interrupted["status"], "interrupted")
        self.assertEqual(interrupted["stage"], "interrupted")
        self.assertEqual(self.store.get(ready["job_id"])["status"], "ready")

    def test_job_store_rejects_unknown_fields(self):
        job = self.store.create("one", "smart")

        with self.assertRaisesRegex(ValueError, "字段"):
            self.store.update(job["job_id"], arbitrary="value")

    def test_job_store_returns_none_for_unknown_job(self):
        self.assertIsNone(self.store.get("missing"))


class WorkflowOrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.store = WorkflowJobStore(Path(self.temporary.name) / "jobs.sqlite3")

    def tearDown(self):
        self.temporary.cleanup()

    def create_job(self, mode):
        return self.store.create("https://v.douyin.com/example/", mode)["job_id"]

    def test_smart_workflow_dubs_when_speech_exists(self):
        fake = FakeWorkflowServices(speech=True, dubbed_path="dubbed.mp4")

        result = run_workflow(self.store, self.create_job("smart"), fake.services())

        self.assertEqual(result["effective_mode"], "dubbed")
        self.assertEqual(result["media_path"], "dubbed.mp4")
        self.assertTrue(result["speech_detected"])
        self.assertEqual(fake.calls, ["capture", "speech", "dub", "item"])
        self.assertEqual(self.store.list()[0]["status"], "ready")

    def test_smart_workflow_keeps_original_when_no_speech(self):
        fake = FakeWorkflowServices(
            speech=NoSpeechDetected("未检测到口播"), original_path="source.mp4"
        )

        result = run_workflow(self.store, self.create_job("smart"), fake.services())

        self.assertEqual(result["effective_mode"], "original")
        self.assertEqual(result["media_path"], "source.mp4")
        self.assertFalse(result["speech_detected"])
        self.assertEqual(fake.calls, ["capture", "speech", "caption", "item"])

    def test_original_mode_never_runs_asr_or_dubbing(self):
        fake = FakeWorkflowServices(original_path="source.mp4")

        result = run_workflow(self.store, self.create_job("original"), fake.services())

        self.assertEqual(result["effective_mode"], "original")
        self.assertEqual(fake.calls, ["capture", "caption", "item"])

    def test_trending_mode_keeps_three_music_recommendations(self):
        fake = FakeWorkflowServices(music=[{"title": str(i)} for i in range(5)])

        result = run_workflow(self.store, self.create_job("trending"), fake.services())

        self.assertEqual(len(result["music_recommendations"]), 3)
        self.assertEqual(fake.calls, ["capture", "speech", "dub", "item", "music"])

    def test_failure_is_persisted_with_current_stage(self):
        fake = FakeWorkflowServices(failure=RuntimeError("ASR offline"))
        job_id = self.create_job("smart")

        with self.assertRaisesRegex(RuntimeError, "ASR offline"):
            run_workflow(self.store, job_id, fake.services())

        job = self.store.get(job_id)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["stage"], "speech")
        self.assertIn("ASR offline", job["error"])

    def test_cancelled_during_capture_never_runs_later_stages(self):
        fake = FakeWorkflowServices()
        job_id = self.create_job("smart")
        original_capture = fake.capture

        def capture_then_cancel(share_text):
            result = original_capture(share_text)
            self.store.update(
                job_id,
                status="cancelled",
                stage="cancelled",
                message="任务已取消",
            )
            return result

        services = fake.services()
        services = WorkflowServices(
            capture=capture_then_cancel,
            translate_speech=services.translate_speech,
            translate_caption=services.translate_caption,
            dub=services.dub,
            get_item=services.get_item,
            recommend_music=services.recommend_music,
        )

        result = run_workflow(self.store, job_id, services)

        self.assertEqual(result, {})
        self.assertEqual(self.store.get(job_id)["status"], "cancelled")
        self.assertEqual(fake.calls, ["capture"])


class WorkflowApiTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.store = WorkflowJobStore(Path(self.temporary.name) / "api-jobs.sqlite3")
        self.store_patch = patch.object(app_module, "WORKFLOW_STORE", self.store)
        self.credentials_patch = patch.object(
            app_module, "_admin_credentials", return_value=("admin", "test-password")
        )
        self.launcher_patch = patch.object(app_module, "_start_workflow_thread")
        self.launcher = self.launcher_patch.start()
        self.credentials_patch.start()
        self.store_patch.start()
        self.client = TestClient(app_module.app)
        self.auth = ("admin", "test-password")

    def tearDown(self):
        self.store_patch.stop()
        self.credentials_patch.stop()
        self.launcher_patch.stop()
        self.temporary.cleanup()

    def test_create_workflow_persists_and_returns_immediately(self):
        response = self.client.post(
            "/api/workflows",
            json={"share_text": "https://v.douyin.com/example/", "mode": "smart"},
            auth=self.auth,
        )

        self.assertEqual(response.status_code, 200)
        job = response.json()["job"]
        self.assertEqual(job["status"], "queued")
        self.assertEqual(self.store.get(job["job_id"])["mode"], "smart")
        self.launcher.assert_called_once_with(job["job_id"])

    def test_create_workflow_rejects_invalid_mode(self):
        response = self.client.post(
            "/api/workflows",
            json={"share_text": "link", "mode": "manual-everything"},
            auth=self.auth,
        )

        self.assertEqual(response.status_code, 422)
        self.launcher.assert_not_called()

    def test_workflow_detail_returns_404_for_unknown_job(self):
        response = self.client.get("/api/workflows/missing", auth=self.auth)

        self.assertEqual(response.status_code, 404)

    def test_workflow_list_is_persisted_newest_first(self):
        first = self.store.create("one", "smart")
        second = self.store.create("two", "original")

        response = self.client.get("/api/workflows", auth=self.auth)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["jobs"][0]["job_id"], second["job_id"])
        self.assertEqual(response.json()["jobs"][1]["job_id"], first["job_id"])

    def test_retry_resets_failed_job_and_restarts_runner(self):
        job = self.store.create("one", "smart")
        self.store.update(job["job_id"], status="failed", error="network")

        response = self.client.post(
            f"/api/workflows/{job['job_id']}/retry", auth=self.auth
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["job"]["status"], "queued")
        self.assertEqual(response.json()["job"]["error"], "")
        self.launcher.assert_called_once_with(job["job_id"])

    def test_cancel_marks_active_job_cancelled(self):
        job = self.store.create("one", "smart")
        self.store.update(job["job_id"], status="running")

        response = self.client.post(
            f"/api/workflows/{job['job_id']}/cancel", auth=self.auth
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["job"]["status"], "cancelled")

    def test_speech_adapter_maps_known_no_speech_response(self):
        with patch.object(
            app_module,
            "_translate_one",
            side_effect=HTTPException(status_code=400, detail="未检测到清晰口播"),
        ):
            with self.assertRaises(NoSpeechDetected):
                app_module._workflow_translate_speech("video-1")

    def test_caption_adapter_excludes_spoken_transcript(self):
        item = DouyinItem(
            video_id="video-1",
            caption_zh="上海一日游",
            transcript_zh="这是视频里的中文口播",
        )
        translated = {
            "caption_en": "One day in Shanghai",
            "transcript_en": "",
            "hashtags": ["#Shanghai"],
            "tiktok_caption": "One day in Shanghai\n\n#Shanghai",
        }
        with patch.object(app_module, "_library_item", return_value=item), patch.object(
            app_module, "translate_item", return_value=translated
        ) as translate, patch.object(app_module, "save_translation") as save:
            result = app_module._workflow_translate_caption("video-1")

        translated_item = translate.call_args.args[0]
        self.assertEqual(translated_item.transcript_zh, "")
        self.assertEqual(item.transcript_zh, "这是视频里的中文口播")
        self.assertEqual(result["caption"], translated["tiktok_caption"])
        save.assert_called_once_with(item, translated)

    def test_new_studio_exposes_one_primary_start_action(self):
        html = app_module.STUDIO_V2_HTML.read_text(encoding="utf-8")

        self.assertEqual(html.count('id="startWorkflow"'), 1)
        self.assertIn('value="smart"', html)
        self.assertIn('value="original"', html)
        self.assertIn('value="trending"', html)
        self.assertNotIn("SELF_ONLY", html)
        self.assertNotIn("download_workers", html)
        self.assertIn("/api/workflows", app_module.STUDIO_JS.read_text(encoding="utf-8"))

    def test_mobile_css_has_single_column_breakpoint(self):
        css = app_module.STUDIO_CSS.read_text(encoding="utf-8")

        self.assertIn("@media (max-width: 760px)", css)
        self.assertIn("position: sticky", css)
        self.assertIn("grid-template-columns: 1fr", css)

    def test_new_and_legacy_studio_routes_are_both_available(self):
        modern = self.client.get("/studio", auth=self.auth)
        legacy = self.client.get("/studio/legacy", auth=self.auth)

        self.assertEqual(modern.status_code, 200)
        self.assertIn("一键完成", modern.text)
        self.assertEqual(legacy.status_code, 200)
        self.assertIn('id="captureVideo"', legacy.text)


if __name__ == "__main__":
    unittest.main()
