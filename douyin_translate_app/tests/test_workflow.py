import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from douyin_translate_app.job_store import WorkflowJobStore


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


if __name__ == "__main__":
    unittest.main()
