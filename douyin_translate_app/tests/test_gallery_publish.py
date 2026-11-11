import io
import json
import tempfile
import subprocess
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

import av
from fastapi.testclient import TestClient

from douyin_translate_app import app as web, tiktok_client, tiktok_store
from douyin_translate_app.job_store import WorkflowJobStore
from douyin_translate_app.tests import test_gallery as fixtures
VID = fixtures.VID


class PhotoClientTests(unittest.TestCase):
    def test_photo_payload_preserves_order_cover_and_music(self):
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"publish_id": "photo-123"}, "error": {"code": "ok"}}
        sent = []
        def send(url, **kwargs):
            sent.append((url, kwargs["json"]))
            return response
        with patch.object(tiktok_client.requests, "post", side_effect=send):
            result = tiktok_client.initialize_photo_post(
                "fixture", photo_urls=["https://fixture.example/b.jpg", "https://fixture.example/a.jpg"],
                cover_index=1, title="Shanghai", description="Photo story", privacy_level="SELF_ONLY",
                disable_comment=True, auto_add_music=True, is_aigc=False,
                brand_content_toggle=False, brand_organic_toggle=False)
        self.assertEqual(result["publish_id"], "photo-123")
        self.assertTrue(sent[0][0].endswith("/content/init/"))
        payload = sent[0][1]
        self.assertEqual(payload["media_type"], "PHOTO")
        self.assertEqual(payload["post_mode"], "DIRECT_POST")
        self.assertEqual(payload["source_info"], {
            "source": "PULL_FROM_URL", "photo_cover_index": 1,
            "photo_images": ["https://fixture.example/b.jpg", "https://fixture.example/a.jpg"]})
        self.assertTrue(payload["post_info"]["auto_add_music"])
        self.assertNotIn("disable_duet", payload["post_info"])
        self.assertFalse(payload["is_aigc"])


class GalleryPublishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixtures.GalleryTests.setUpClass()

    @classmethod
    def tearDownClass(cls):
        fixtures.GalleryTests.tearDownClass()

    def setUp(self):
        self.fixture = fixtures.GalleryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        result = self.fixture.capture().as_dict()
        self.store = WorkflowJobStore(self.root / "jobs.db")
        self.job = self.store.create("fixture", "smart")
        self.store.update(self.job["job_id"], status="completed", stage="collected", video_id=VID, result=result)
        self.version = result["gallery_version"]
        self.prefix = f"/api/workflows/{self.job['job_id']}"
        self.config = tiktok_store.TikTokConfig("key", "secret", "https://fixture.example/callback",
            "video.publish", media_base_url="https://fixture.example/tiktok-media",
            media_signing_secret="fixture-signing-key")
        for p in [
            patch.object(web, "WORKFLOW_STORE", self.store),
            patch.object(web, "default_library_root", return_value=self.root),
            patch.object(web, "_admin_credentials", return_value=("fixture", "fixture")),
            patch.object(web, "_tiktok_config", return_value=self.config),
            patch.object(tiktok_store.TikTokConfig, "load", return_value=self.config),
            patch.object(tiktok_store, "JOBS_FILE", self.root / "published.json"),
        ]:
            p.start()
            self.addCleanup(p.stop)
        self.client = TestClient(web.app)
        self.auth = ("fixture", "fixture")
        with patch.object(web,"active_tokens",return_value={"access_token":"fixture"}), \
             patch.object(web,"query_creator_info",return_value={"privacy_level_options":["SELF_ONLY"]}):
            self.binding = self.client.post("/api/tiktok/creator-info",auth=self.auth).json()["creator"]["account_binding"]

    def payload(self, **changes):
        return dict(account_binding=self.binding, title="Shanghai", description="Gallery", image_indices=[1], cover_index=0,
                    privacy_level="SELF_ONLY", allow_comment=False, auto_add_music=True,
                    ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True, **changes)

    def submit(self, payload=None):
        return self.client.post(self.prefix + "/gallery-publish", auth=self.auth, json=payload or self.payload())

    def test_validation_and_auth_do_not_enqueue_bad_requests(self):
        self.assertEqual(self.client.post(self.prefix + "/gallery-publish", json=self.payload()).status_code, 401)
        cases = [
            {"image_indices": []}, {"image_indices": [1, 1]}, {"image_indices": [2]},
            {"image_indices": list(range(1, 37))}, {"cover_index": 1},
            {"title": "😀" * 46}, {"description": "😀" * 2001},
            {"ownership_confirmed": False}, {"publish_consent": False}, {"music_usage_confirmed": False},
            {"brand_content_toggle": True}, {"privacy_level": ""},
        ]
        for change in cases:
            with self.subTest(change=change):
                payload = self.payload()
                payload.update(change)
                response = self.submit(payload)
                self.assertIn(response.status_code, (400, 422))
        self.assertEqual(tiktok_store.load_publish_job(VID), {})

    def test_tiktok_media_prefix_serves_only_verification_txt(self):
        directory = self.root / "verification"
        directory.mkdir()
        filename = "tiktokExample_123.txt"
        (directory / filename).write_text("fixture-signature", encoding="utf-8")
        with patch.object(web, "VERIFICATION_DIR", directory):
            response = self.client.get("/tiktok-media/" + filename)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.text, "fixture-signature")
            self.assertTrue(response.headers["content-type"].startswith("text/plain"))
            self.assertEqual(self.client.get("/tiktok-media/settings.json").status_code, 404)

    def test_queue_deduplicates_and_status_is_accessible_for_gallery(self):
        with patch.object(web, "_start_gallery_publish"):
            first = self.submit()
            second = self.submit()
        self.assertEqual(first.status_code, 202)
        self.assertEqual(second.json()["job"]["created_at"], first.json()["job"]["created_at"])
        response = self.client.get(self.prefix + "/publish-status", auth=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["job"]["status"], "QUEUED")
        self.assertEqual(self.client.delete(self.prefix + "/video", auth=self.auth).status_code, 409)
        tiktok_store.save_publish_job(VID, {"status": "PUBLISH_COMPLETE"})
        self.assertEqual(self.submit().status_code, 409)

    def test_gallery_retry_during_publication_keeps_assets_and_state(self):
        with patch.object(web, "_start_gallery_publish"):
            self.submit()
        with patch.object(web, "_start_workflow_thread"):
            response = self.client.post(self.prefix + "/retry", auth=self.auth)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.store.get(self.job["job_id"])["stage"], "collected")

    def test_stale_queue_and_ambiguous_submission_after_restart(self):
        for status, expected in (("QUEUED", "FAILED"), ("SUBMITTING", "UNKNOWN")):
            tiktok_store.save_publish_job(VID, {
                "status":status, "workflow_job_id":self.job["job_id"],
                "updated_at":"2000-01-01T00:00:00+00:00", "publish_id":""})
            web._reconcile_publish_statuses(self.store.list(), tiktok_store.load_publish_jobs())
            self.assertEqual(tiktok_store.load_publish_job(VID)["status"], expected)

    def test_stale_queue_snapshot_does_not_overwrite_running_attempt(self):
        tiktok_store.save_publish_job(VID, {
            "status":"QUEUED", "workflow_job_id":self.job["job_id"],
            "updated_at":"2000-01-01T00:00:00+00:00", "publish_id":""})
        snapshot = tiktok_store.load_publish_jobs()
        tiktok_store.save_publish_job(VID, {"status":"PROCESSING_DOWNLOAD", "publish_id":"accepted",
                                          "updated_at":"2026-10-20T00:00:00+00:00"})
        web._reconcile_publish_statuses(self.store.list(), snapshot)
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"], "PROCESSING_DOWNLOAD")

    def test_old_remote_status_does_not_overwrite_new_publication(self):
        tiktok_store.save_publish_job(VID, {"publish_id":"old", "status":"FAILED",
                                          "workflow_job_id":self.job["job_id"]})
        def remote_status(*args):
            tiktok_store.save_publish_job(VID, {"publish_id":"new", "status":"PROCESSING_DOWNLOAD"})
            return {"status":"FAILED", "fail_reason":"old failed attempt"}
        with patch.object(web,"active_tokens",return_value={"access_token":"fixture"}), \
             patch.object(web,"fetch_publish_status",side_effect=remote_status):
            web.tiktok_publish_status(VID)
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"], "PROCESSING_DOWNLOAD")

    def test_late_processing_response_cannot_regress_completed_post(self):
        tiktok_store.save_publish_job(VID, {"publish_id":"same", "status":"PROCESSING_DOWNLOAD"})
        def remote_status(*args):
            tiktok_store.save_publish_job(VID, {"status":"PUBLISH_COMPLETE"})
            return {"status":"PROCESSING_DOWNLOAD"}
        with patch.object(web,"active_tokens",return_value={"access_token":"fixture"}), \
             patch.object(web,"fetch_publish_status",side_effect=remote_status):
            web.tiktok_publish_status(VID)
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"], "PUBLISH_COMPLETE")

    def test_success_status_clears_prior_failure_reason(self):
        tiktok_store.save_publish_job(VID, {"publish_id":"same", "status":"PUBLISH_COMPLETE",
                                          "fail_reason":"photo_pull_failed"})
        with patch.object(web,"active_tokens",return_value={"access_token":"fixture"}), \
             patch.object(web,"fetch_publish_status",return_value={"status":"PUBLISH_COMPLETE"}):
            result = web.tiktok_publish_status(VID)["job"]
        self.assertEqual(result["status"], "PUBLISH_COMPLETE")
        self.assertEqual(result["fail_reason"], "")

    def test_account_switch_after_preview_requires_fresh_confirmation(self):
        with patch.object(web, "active_tokens", return_value={"access_token":"fixture","open_id":"account-A"}), \
             patch.object(web, "query_creator_info", return_value={"privacy_level_options":["SELF_ONLY"]}):
            creator = self.client.post("/api/tiktok/creator-info",auth=self.auth).json()["creator"]
        payload = self.payload()
        payload["account_binding"] = creator.get("account_binding", "missing")
        with patch.object(web,"_start_gallery_publish"):
            self.submit(payload)
        with patch.object(web,"active_tokens",return_value={"access_token":"fixture","open_id":"account-B"}), \
             patch.object(web,"query_creator_info",return_value={"privacy_level_options":["SELF_ONLY"]}), \
             patch.object(web,"initialize_photo_post",return_value={"publish_id":"wrong-account"}):
            web._run_gallery_publish(self.job["job_id"],web.GalleryPublishRequest(**payload))
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"],"FAILED")
        self.assertEqual(tiktok_store.load_publish_job(VID)["publish_id"],"")

    def test_large_photo_copy_fits_1080p_and_preserves_original(self):
        from douyin_translate_app.gallery_publish import prepare_photo
        import imageio_ffmpeg
        original = self.root / "galleries" / VID / self.version / "001.png"
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-y", "-f", "lavfi",
                        "-i", "color=size=2160x3240", "-frames:v", "1", str(original)],
                       check=True, capture_output=True)
        before = original.read_bytes()
        result = prepare_photo(self.root, VID, self.version, 1)
        with av.open(str(result)) as container:
            frame = next(container.decode(video=0))
            self.assertEqual((frame.width, frame.height), (1080,1620))
        self.assertEqual(original.read_bytes(), before)
        first = result.read_bytes()
        self.assertEqual(prepare_photo(self.root, VID, self.version, 1).read_bytes(), first)

    def test_photo_worker_signed_media_and_success(self):
        captured = []
        def remote_init(token, **kwargs):
            captured.append(kwargs)
            return {"publish_id": "fixture-photo"}
        with patch.object(web, "_start_gallery_publish"):
            self.assertEqual(self.submit().status_code, 202)
        with patch.object(web, "active_tokens", return_value={"access_token": "fixture"}), \
             patch.object(web, "query_creator_info", return_value={"privacy_level_options": ["SELF_ONLY"]}), \
             patch.object(web, "_prewarm_photo_urls") as prewarm, \
             patch.object(web, "initialize_photo_post", side_effect=remote_init):
            web._run_gallery_publish(self.job["job_id"], web.GalleryPublishRequest(**self.payload()))
        prewarm.assert_called_once()
        published = tiktok_store.load_publish_job(VID)
        self.assertEqual(published["status"], "PROCESSING_DOWNLOAD")
        self.assertEqual(published["publish_id"], "fixture-photo")
        url = urlsplit(captured[0]["photo_urls"][0])
        self.assertEqual(url.query, "")
        response = self.client.get(url.path)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        self.assertIn("public", response.headers["cache-control"])
        with av.open(io.BytesIO(response.content)) as container:
            frame = next(container.decode(video=0))
            self.assertEqual((frame.width, frame.height), (32, 48))
        parts = url.path.split("/")
        bad_signature = "/".join([*parts[:-2], "bad", parts[-1]])
        expired = "/".join([*parts[:-3], "1", parts[-2], parts[-1]])
        self.assertEqual(self.client.get(bad_signature).status_code, 403)
        self.assertEqual(self.client.get(expired).status_code, 403)
        # Successful status reconciles the existing gallery, without video-only resolution.
        with patch.object(web, "active_tokens", return_value={"access_token": "fixture"}), \
             patch.object(web, "fetch_publish_status", return_value={"status": "PUBLISH_COMPLETE"}), \
             patch.object(web, "_schedule_completed_retention"):
            response = self.client.get(self.prefix + "/publish-status", auth=self.auth)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.store.get(self.job["job_id"])["stage"], "published")
        self.assertTrue((self.root / "galleries" / VID / self.version / "001.png").exists())

    def test_photo_public_prewarm_retries_incomplete_response(self):
        from douyin_translate_app.gallery_publish import prepare_photo
        path = prepare_photo(self.root, VID, self.version, 1)
        incomplete = Mock(status_code=200, headers={"Content-Type": "image/jpeg"}, content=b"short")
        complete = Mock(status_code=200, headers={"Content-Type": "image/jpeg"}, content=path.read_bytes())
        with patch.object(web.requests, "get", side_effect=[incomplete, complete]) as fetch, \
             patch.object(web.time, "sleep"):
            web._prewarm_photo_urls(["https://media.example/photo.jpg"], [path])
        self.assertEqual(fetch.call_count, 2)
        self.assertFalse(fetch.call_args.kwargs["allow_redirects"])

    def test_disallowed_privacy_and_connection_errors_are_recorded(self):
        with patch.object(web, "_start_gallery_publish"):
            self.submit()
        with patch.object(web, "active_tokens", return_value={"access_token": "fixture"}), \
             patch.object(web, "query_creator_info", return_value={"privacy_level_options": ["PUBLIC_TO_EVERYONE"]}):
            web._run_gallery_publish(self.job["job_id"], web.GalleryPublishRequest(**self.payload()))
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"], "FAILED")
        self.assertTrue(self.client.get(self.prefix + "/gallery", auth=self.auth).is_success)

    def test_ambiguous_init_timeout_blocks_duplicate_publish(self):
        with patch.object(web, "_start_gallery_publish"):
            self.submit()
        with patch.object(web, "active_tokens", return_value={"access_token": "fixture"}), \
             patch.object(web, "query_creator_info", return_value={"privacy_level_options": ["SELF_ONLY"]}), \
             patch.object(web, "_prewarm_photo_urls"), \
             patch.object(web, "initialize_photo_post", side_effect=tiktok_client.requests.Timeout("fixture")):
            web._run_gallery_publish(self.job["job_id"], web.GalleryPublishRequest(**self.payload()))
        self.assertEqual(tiktok_store.load_publish_job(VID)["status"], "UNKNOWN")
        self.assertEqual(self.submit().status_code, 409)


if __name__ == "__main__":
    unittest.main()
