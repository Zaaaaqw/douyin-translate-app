import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import imageio_ffmpeg
from fastapi import HTTPException
from fastapi.testclient import TestClient

from douyin_translate_app import app as web, douyin_capture as cap, gallery
from douyin_translate_app.job_store import WorkflowJobStore
from douyin_translate_app.workflow import WorkflowServices, run_workflow

VID = "7653153081576780721"
IMAGE = "https://p3-pc-sign.douyinpic.com/a.webp"
MOTION = "https://v11-weba.douyinvod.com/a.mp4"


class GalleryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.fixtures = Path(cls.temp.name)
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        for name, args in (
            ("image.png", ["-frames:v", "1", "-c:v", "png"]),
            ("motion.mp4", ["-t", "1", "-c:v", "libx264", "-an"]),
        ):
            subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                            "color=size=32x48:rate=10", *args, str(cls.fixtures/name)],
                           check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def setUp(self):
        self.temp_root = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_root.cleanup)
        self.root = Path(self.temp_root.name)

    def detail(self, live=True):
        image = {"url_list":[IMAGE], "width":32, "height":48}
        if live:
            image.update({"live_photo_type":1, "video":{"play_addr":{"url_list":[MOTION]}}})
        return {"aweme_id":VID, "aweme_type":68, "desc":"图集", "images":[image]}

    def metadata(self, live=True):
        return cap.parse_capture_payload({"code":200, "data":self.detail(live)})

    def session(self):
        session = Mock()
        def get(url, **kwargs):
            data = (self.fixtures / ("motion.mp4" if url == MOTION else "image.png")).read_bytes()
            response = Mock(status_code=200, headers={"Content-Length":str(len(data))})
            response.iter_content.return_value = iter([data])
            response.__enter__ = lambda s: s
            response.__exit__ = lambda *args: None
            return response
        session.get.side_effect = get
        return session

    def capture(self, live=True):
        return gallery.capture_gallery(self.metadata(live), root=self.root, session=self.session(),
                                       source_url=f"https://www.douyin.com/note/{VID}")

    def test_parse_static_and_live_without_top_level_video(self):
        for live in (False, True):
            metadata = self.metadata(live)
            self.assertEqual(metadata["media_kind"], "gallery")
            self.assertEqual(len(metadata["images"]), 1)
            self.assertEqual(bool(metadata["images"][0]["motion_urls"]), live)
        self.assertEqual(cap._metadata_from_browser_payload({"aweme_detail":self.detail()}, VID)["video_id"], VID)
        self.assertIsNone(cap._metadata_from_browser_payload({"aweme_detail":self.detail()}, "1234567890123456"))

    def test_preserves_files_order_and_silent_live_motion(self):
        result = self.capture()
        public = result.as_dict()
        self.assertEqual(public["media_kind"], "gallery")
        self.assertEqual(public["images"][0]["width"], 32)
        image = gallery.gallery_asset(self.root, VID, public["gallery_version"], 1, "image")
        motion = gallery.gallery_asset(self.root, VID, public["gallery_version"], 1, "motion")
        self.assertEqual(image.read_bytes(), (self.fixtures/"image.png").read_bytes())
        self.assertEqual(motion.read_bytes(), (self.fixtures/"motion.mp4").read_bytes())
        self.assertNotIn(str(self.root), json.dumps(public))
        self.assertFalse(cap._probe_downloaded_video(motion)["has_audio"])

    def test_complete_cache_reused_but_missing_motion_recaptured(self):
        result = self.capture()
        session = self.session()
        again = gallery.capture_gallery(self.metadata(), root=self.root, session=session, source_url="fixture")
        self.assertTrue(again.cached)
        session.get.assert_not_called()
        gallery.gallery_asset(self.root, VID, result.gallery_version, 1, "motion").unlink()
        repaired = gallery.capture_gallery(self.metadata(), root=self.root, session=session, source_url="fixture")
        self.assertFalse(repaired.cached)
        self.assertNotEqual(result.gallery_version, repaired.gallery_version)

    def test_failure_does_not_replace_completed_manifest(self):
        previous = self.capture()
        current = (self.root/"galleries"/VID/"current.json").read_bytes()
        session = self.session()
        session.get.side_effect = RuntimeError("network failure")
        with self.assertRaises(RuntimeError):
            gallery.capture_gallery(self.metadata(), root=self.root, session=session, source_url="fixture", force=True)
        self.assertEqual((self.root/"galleries"/VID/"current.json").read_bytes(), current)
        self.assertTrue(gallery.gallery_asset(self.root, VID, previous.gallery_version, 1, "image").exists())

    def test_rejects_external_media_and_redirect_to_loopback(self):
        bad = self.detail()
        bad["images"][0]["url_list"] = ["http://127.0.0.1/private"]
        with self.assertRaises(RuntimeError):
            cap.parse_capture_payload({"code":200,"data":bad})
        session = Mock()
        session.get.return_value = Mock(status_code=302, headers={"Location":"http://127.0.0.1/secret"})
        with self.assertRaises(RuntimeError):
            gallery.capture_gallery(self.metadata(False),root=self.root,session=session,source_url="fixture")
        self.assertEqual(session.get.call_count, 1)

    def test_gallery_workflow_never_calls_speech_translation_or_publish(self):
        store = WorkflowJobStore(self.root/"jobs.db")
        for mode in ("smart","original","trending"):
            job = store.create("fixture",mode)
            result = self.capture().as_dict()
            unexpected = Mock(side_effect=AssertionError("No video processing for galleries"))
            services = WorkflowServices(lambda _:result, unexpected, unexpected, unexpected, unexpected, unexpected)
            output = run_workflow(store,job["job_id"],services)
            self.assertEqual(output["media_kind"],"gallery")
            self.assertEqual(store.get(job["job_id"])["stage"],"collected")
            self.assertEqual(store.get(job["job_id"])["status"],"completed")
            unexpected.assert_not_called()

    def test_asset_path_traversal_and_invalid_index_rejected(self):
        result = self.capture()
        for vid,version,index,kind in ((VID,"../",1,"image"),("../",result.gallery_version,1,"image"),
                                        (VID,result.gallery_version,0,"image"),(VID,result.gallery_version,1,"../current.json")):
            with self.assertRaises((ValueError, FileNotFoundError)):
                gallery.gallery_asset(self.root,vid,version,index,kind)

    def test_api_auth_preview_zip_and_publish_boundary(self):
        store = WorkflowJobStore(self.root/"jobs.db")
        result = self.capture().as_dict()
        job = store.create("fixture","smart")
        store.update(job["job_id"],status="completed",stage="collected",video_id=VID,result=result)
        prefix = f"/api/workflows/{job['job_id']}"
        with patch.object(web,"WORKFLOW_STORE",store), patch.object(web,"default_library_root",return_value=self.root), \
             patch.object(web,"_admin_credentials",return_value=("fixture","fixture")):
            client = TestClient(web.app)
            self.assertEqual(client.get(prefix+"/gallery").status_code,401)
            auth = ("fixture","fixture")
            payload = client.get(prefix+"/gallery",auth=auth)
            self.assertEqual(payload.status_code,200)
            image = client.get(prefix+"/gallery/1/image",auth=auth)
            self.assertEqual(image.content,(self.fixtures/"image.png").read_bytes())
            self.assertEqual(client.get(prefix+"/gallery/2/image",auth=auth).status_code,404)
            download = client.get(prefix+"/gallery.zip",auth=auth)
            self.assertEqual(download.status_code,200)
            import io, zipfile
            with zipfile.ZipFile(io.BytesIO(download.content)) as z:
                self.assertIn("001.png",z.namelist())
                self.assertIn("001-motion.mp4",z.namelist())
            with self.assertRaises(HTTPException) as raised:
                web._workflow_publish_media(job["job_id"])
            self.assertEqual(raised.exception.status_code,409)

    def test_workflow_capture_translates_gallery_caption_and_caches_english_copy(self):
        captured = self.capture()
        translated = {
            "caption_en": "A Gothic photo spot in Shanghai.",
            "hashtags": ["#Shanghai", "#Travel"],
            "tiktok_caption": "A Gothic photo spot in Shanghai.\n\n#Shanghai #Travel",
        }
        with patch.object(web, "capture_douyin_video", return_value=captured), \
             patch.object(web, "default_library_root", return_value=self.root), \
             patch.object(web, "translate_item", return_value=translated) as translate:
            result = web._workflow_capture("fixture")

        self.assertEqual(result["caption_en"], translated["caption_en"])
        self.assertEqual(result["publish_copy_en"], translated["tiktok_caption"])
        self.assertEqual(result["title_en"], "A Gothic photo spot in Shanghai.")
        item = translate.call_args.args[0]
        self.assertEqual(item.caption_zh, "图集")
        self.assertEqual(item.transcript_zh, "")
        manifest = gallery.load_gallery(self.root, VID, captured.gallery_version)
        self.assertEqual(manifest["caption_en"], translated["caption_en"])
        self.assertEqual(manifest["publish_copy_en"], translated["tiktok_caption"])

    def test_existing_gallery_translation_endpoint_persists_and_reuses_cache(self):
        store = WorkflowJobStore(self.root/"jobs.db")
        result = self.capture().as_dict()
        job = store.create("fixture", "smart")
        store.update(job["job_id"], status="completed", stage="collected", video_id=VID, result=result)
        prefix = f"/api/workflows/{job['job_id']}"
        translated = {
            "caption_en": "Island fragments always find one another.",
            "hashtags": ["#ShanghaiIsland"],
            "tiktok_caption": "Island fragments always find one another.\n\n#ShanghaiIsland",
        }
        with patch.object(web, "WORKFLOW_STORE", store), \
             patch.object(web, "default_library_root", return_value=self.root), \
             patch.object(web, "_admin_credentials", return_value=("fixture", "fixture")), \
             patch.object(web, "translate_item", return_value=translated) as translate:
            client = TestClient(web.app)
            self.assertEqual(client.post(prefix+"/gallery-translation").status_code, 401)
            first = client.post(prefix+"/gallery-translation", auth=("fixture", "fixture"))
            second = client.post(prefix+"/gallery-translation", auth=("fixture", "fixture"))

        self.assertEqual(first.status_code, 200)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.json()["gallery"]["caption_en"], translated["caption_en"])
        self.assertEqual(second.json()["gallery"]["publish_copy_en"], translated["tiktok_caption"])
        translate.assert_called_once()

    def test_video_library_does_not_import_gallery_motion_as_video(self):
        from douyin_translate_app.content_store import discover_douyin_items
        self.capture()
        self.assertEqual(discover_douyin_items(self.root),[])

    def test_main_capture_entry_dispatches_images_and_normalizes_pasted_link(self):
        with patch.object(cap, "_parse_with_edge", return_value=self.metadata()), \
             patch.object(cap, "_download_validated_video", side_effect=AssertionError("Not a video")):
            result = cap.capture_douyin_video("https\\://v.douyin.com/example/", root=self.root,
                                             strategy="browser", session=self.session())
        self.assertEqual(result.as_dict()["media_kind"], "gallery")

    def test_download_rejects_html_truncation_and_oversized_responses(self):
        for body, size in ((b"<html>error</html>",17), (b"broken",90), (b"small",50_000_001)):
            response = Mock(status_code=200,headers={"Content-Length":str(size)})
            response.iter_content.return_value = iter([body])
            session = Mock()
            session.get.return_value = response
            with self.assertRaises(RuntimeError):
                gallery.capture_gallery(self.metadata(False),root=self.root,session=session,source_url="fixture")
            self.assertFalse((self.root/"galleries"/VID/"current.json").exists())

    def test_manifest_asset_cannot_escape_gallery_directory(self):
        result = self.capture()
        path = self.root/"galleries"/VID/result.gallery_version/"manifest.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        value["images"][0]["image_file"] = "../../secret.png"
        path.write_text(json.dumps(value),encoding="utf-8")
        with self.assertRaises(ValueError):
            gallery.gallery_asset(self.root,VID,result.gallery_version,1,"image")
        with self.assertRaises(ValueError):
            gallery.gallery_zip(self.root,VID,result.gallery_version)

    def test_gallery_delete_preserves_unrelated_video_and_history(self):
        store = WorkflowJobStore(self.root/"jobs.db")
        result = self.capture().as_dict()
        job = store.create("fixture","smart")
        store.update(job["job_id"],status="completed",stage="collected",video_id=VID,result=result)
        other = store.create("different work","original")
        store.update(other["job_id"],status="completed")
        original = self.root/"unrelated.mp4"
        original.write_bytes(b"preserve")
        with patch.object(web,"WORKFLOW_STORE",store), patch.object(web,"default_library_root",return_value=self.root), \
             patch.object(web,"load_publish_job",return_value={}):
            web.workflow_delete_video(job["job_id"])
        self.assertIsNone(store.get(job["job_id"]))
        self.assertIsNotNone(store.get(other["job_id"]))
        self.assertEqual(original.read_bytes(),b"preserve")
        self.assertFalse((self.root/"galleries"/VID).exists())

    def test_total_size_limit_leaves_old_gallery_intact(self):
        result = self.capture()
        with patch.object(gallery,"MAX_GALLERY_BYTES",1):
            with self.assertRaises(RuntimeError):
                gallery.capture_gallery(self.metadata(),root=self.root,session=self.session(),source_url="fixture",force=True)
        self.assertTrue(gallery.gallery_asset(self.root,VID,result.gallery_version,1,"image").exists())

    def test_malformed_json_shapes_are_recoverable_cache_misses(self):
        for broken in (None, [], {"images":[None]}, {"images":[{}]}):
            previous = self.capture()
            manifest = self.root/"galleries"/VID/previous.gallery_version/"manifest.json"
            manifest.write_text(json.dumps(broken),encoding="utf-8")
            with self.assertRaises(ValueError):
                gallery.load_gallery(self.root,VID,previous.gallery_version)
            repaired = self.capture()
            self.assertFalse(repaired.cached)
        pointer = self.root/"galleries"/VID/"current.json"
        for broken in (None, [], {"version":None}):
            pointer.write_text(json.dumps(broken),encoding="utf-8")
            self.assertFalse(self.capture().cached)


if __name__ == "__main__":
    unittest.main()
