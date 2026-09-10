import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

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


if __name__ == "__main__":
    unittest.main()
