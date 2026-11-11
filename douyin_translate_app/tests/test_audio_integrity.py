import json
import hashlib
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import imageio_ffmpeg
from fastapi import HTTPException
from douyin_translate_app import douyin_capture as cap
from douyin_translate_app import app as web
from douyin_translate_app.content_store import DouyinItem, _file_version
from douyin_translate_app.speech_pipeline import prepare_timed_translation
from douyin_translate_app.tests.test_workflow import FakeWorkflowServices
from douyin_translate_app.workflow import run_workflow
from douyin_translate_app.job_store import WorkflowJobStore


class AudioIntegrityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        cls.ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        for name, args in {
            'silent.mp4': ['-f', 'lavfi', '-i', 'color=size=320x240:rate=10', '-an', '-c:v', 'libx264'],
            'complete.mp4': ['-f', 'lavfi', '-i', 'color=size=160x120:rate=10', '-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-c:v', 'libx264', '-c:a', 'aac'],
            'audio.m4a': ['-f', 'lavfi', '-i', 'sine=frequency=440:sample_rate=44100', '-c:a', 'aac'],
        }.items():
            subprocess.run([cls.ffmpeg, '-v', 'error', '-y', *args, '-t', '2', str(cls.root/name)], check=True, capture_output=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def fake_download(self, _session, url, destination, *, workers):
        shutil.copyfile(self.root/url.rsplit('/', 1)[-1], destination)
        return destination.stat().st_size

    def test_silent_candidate_does_not_hide_complete_candidate(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cap, '_download_video', side_effect=self.fake_download):
            dest = Path(tmp)/'out.mp4'
            _, probe, selected = cap._download_validated_video(Mock(), ['silent.mp4', 'complete.mp4'], dest, workers=1)
            self.assertTrue(probe['has_audio'])
            self.assertEqual(selected, 'complete.mp4')

    def test_high_resolution_silent_cache_cannot_defeat_audio_repair(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cap, '_download_video', side_effect=self.fake_download):
            dest = Path(tmp)/'out.mp4'
            shutil.copyfile(self.root/'silent.mp4', dest)
            cap._download_validated_video(Mock(), ['complete.mp4'], dest, workers=1)
            self.assertTrue(cap._probe_downloaded_video(dest)['has_audio'])

    def test_failed_repair_preserves_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cap, '_download_video', side_effect=self.fake_download):
            dest = Path(tmp)/'out.mp4'
            shutil.copyfile(self.root/'complete.mp4', dest)
            old = dest.read_bytes()
            with self.assertRaises(RuntimeError):
                cap._download_validated_video(Mock(), ['silent.mp4'], dest, workers=1)
            self.assertEqual(dest.read_bytes(), old)

    def test_target_bound_audio_restores_video_without_reencoding(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cap, '_download_video', side_effect=self.fake_download):
            dest = Path(tmp)/'out.mp4'
            _, probe, _ = cap._download_validated_video(Mock(), ['silent.mp4'], dest, workers=1,
                                                       audio_urls=['https://v1.douyinvod.com/audio.m4a'])
            self.assertTrue(probe['has_audio'])
            self.assertEqual((probe['width'], probe['height']), (320, 240))
            self.assertAlmostEqual(probe['duration'], 2, delta=.15)
            def video_hash(p):
                return subprocess.run([self.ffmpeg, '-v', 'error', '-i', str(p), '-map', '0:v:0', '-c', 'copy', '-f', 'hash', '-hash', 'sha256', '-'], capture_output=True, check=True).stdout
            self.assertEqual(video_hash(dest), video_hash(self.root/'silent.mp4'))

    def test_metadata_pairs_only_target_work_audio_not_music_or_recommendation(self):
        vid = '7697493865175724258'
        def detail(i, name):
            return {'aweme_id': i, 'desc': 'fixture', 'video': {'play_addr': {'url_list': ['https://v1.douyinvod.com/silent.mp4']},
                'bit_rate_audio': [{'audio_meta': {'media_type':'audio','format':'dash','url_list': {'main_url':'https://v1.douyinvod.com/'+name}}}]},
                'music': {'play_url': {'url_list': ['https://v1.douyinvod.com/wrong-music.mp3']}}}
        result = cap._metadata_from_browser_payload({'aweme_list': [detail('1234567890123456','wrong.m4a'), detail(vid,'audio.m4a')]}, vid)
        self.assertEqual(result['audio_urls'], ['https://v1.douyinvod.com/audio.m4a'])
        self.assertIsNone(cap._metadata_from_browser_payload({'aweme_detail':detail('1234567890123456','wrong.m4a')}, vid))

    def test_missing_audio_is_error_even_with_old_no_speech_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self.root/'silent.mp4'
            item = DouyinItem(video_id='fixture', video_path=str(p), source_fingerprint='fingerprint')
            (Path(tmp)/'asr_segments_zh.json').write_text(json.dumps({'source_fingerprint':'fingerprint', 'source_media_version':_file_version(str(p)), 'requested_model':'auto', 'speech_detected':False, 'no_audio_stream':True, 'segments':[]}), encoding='utf-8')
            with patch('douyin_translate_app.speech_pipeline.speech_pipeline_health', return_value={'configured':True}):
                with self.assertRaisesRegex(RuntimeError, '音轨'):
                    prepare_timed_translation(item, output_dir=Path(tmp))

    def test_retry_recaptures_known_incomplete_media(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = WorkflowJobStore(Path(tmp)/'jobs.db')
            job = store.create('https://v.douyin.com/fixture/', 'smart')
            store.update(job['job_id'], video_id='video-1')
            fake = FakeWorkflowServices(original_path=str(self.root/'silent.mp4'))
            original_get = fake.get_item
            def get(vid):
                return {**original_get(vid), 'media_complete':False}
            fake.get_item = get
            result = run_workflow(store, job['job_id'], fake.services())
            self.assertIn('capture', fake.calls)
            self.assertEqual(result['effective_mode'], 'dubbed')

    def test_publish_rejects_silent_file_before_external_api(self):
        request = web.TikTokPublishRequest(title='fixture', privacy_level='SELF_ONLY', ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True)
        item = DouyinItem(video_id='fixture', video_path=str(self.root/'silent.mp4'))
        with patch.object(web, '_prepare_bgm_video', return_value=(self.root/'silent.mp4',{})), patch.object(web, '_tiktok_config', side_effect=AssertionError('External API should not be reached')):
            with self.assertRaises(HTTPException) as raised:
                web._publish_tiktok_media(item, self.root/'silent.mp4', request, video_id='fixture')
            self.assertEqual(raised.exception.status_code, 409)

    def test_translation_error_is_not_treated_as_absence_of_speech(self):
        self.assertFalse(web._no_speech_detail('Translation returned no speech segments: 响应包含空英文'))

    def test_publish_preflight_rejects_missing_audio_without_queueing(self):
        request = web.TikTokPublishRequest(title='fixture', privacy_level='SELF_ONLY', ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True)
        with patch.object(web, '_workflow_publish_media', return_value=({'job_id':'j'}, {'video_id':'fixture'}, self.root/'silent.mp4')), patch.object(web, 'load_publish_job', return_value={}), patch.object(web, 'save_publish_job', side_effect=AssertionError('Invalid media must not be queued')):
            with self.assertRaises(HTTPException) as raised:
                web.workflow_direct_publish('j', request)
            self.assertEqual(raised.exception.status_code, 409)

    def test_added_bgm_cannot_mask_missing_source_audio(self):
        request = web.TikTokPublishRequest(title='fixture', privacy_level='SELF_ONLY', ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True)
        item = DouyinItem(video_id='fixture')
        with patch.object(web, '_prepare_bgm_video', return_value=(self.root/'complete.mp4',{})), patch.object(web, '_tiktok_config', side_effect=AssertionError('Missing source audio must be rejected')):
            with self.assertRaises(HTTPException) as raised:
                web._publish_tiktok_media(item, self.root/'silent.mp4', request, video_id='fixture')
            self.assertEqual(raised.exception.status_code, 409)

    def test_upload_bytes_match_recorded_media_fingerprint(self):
        from contextlib import ExitStack
        from douyin_translate_app.tiktok_store import TikTokConfig
        request = web.TikTokPublishRequest(title='fixture', privacy_level='SELF_ONLY', ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True)
        path = self.root/'mutable.mp4'
        shutil.copyfile(self.root/'complete.mp4', path)
        expected = path.read_bytes()
        item = DouyinItem(video_id='fixture', dub_manifest={'rendered_duration':2})
        ledger = {}
        uploaded = []
        def save(vid, updates):
            ledger.update(updates)
            return dict(ledger)
        def upload(url, p, **kwargs):
            uploaded.append(p.read_bytes())
        with ExitStack() as ctx:
            for name, value in {
                '_prepare_bgm_video': (path, {}),
                '_tiktok_config': TikTokConfig('fixture','fixture','https://example.com/callback','video.publish'),
                'active_tokens': {'access_token':'fixture'},
                'query_creator_info': {'privacy_level_options':['SELF_ONLY']},
                'initialize_direct_post': {'upload_url':'https://example.com/upload', 'publish_id':'fixture', 'chunk_size':100000, 'total_chunk_count':1},
            }.items(): ctx.enter_context(patch.object(web,name,return_value=value))
            ctx.enter_context(patch.object(web,'save_publish_job',side_effect=save))
            ctx.enter_context(patch.object(web,'upload_video',side_effect=upload))
            ctx.enter_context(patch.object(web, 'query_creator_info', side_effect=lambda _: (shutil.copyfile(self.root/'silent.mp4', path), {'privacy_level_options':['SELF_ONLY']})[1]))
            web._publish_tiktok_media(item,path,request,video_id='fixture')
        self.assertEqual(uploaded,[expected])
        self.assertEqual(ledger['media_sha256'],hashlib.sha256(uploaded[0]).hexdigest())
        self.assertNotEqual(ledger['media_path'],str(path))
        self.assertEqual(Path(ledger['media_path']).read_bytes(), expected)

    def test_url_pull_and_signed_route_use_snapshot_after_source_changes(self):
        from contextlib import ExitStack
        from douyin_translate_app.tiktok_store import TikTokConfig
        import time
        config = TikTokConfig('fixture','fixture','https://example.com/callback','video.publish', transfer_mode='PULL_FROM_URL', media_signing_secret='fixture')
        request = web.TikTokPublishRequest(title='fixture', privacy_level='SELF_ONLY', ownership_confirmed=True, publish_consent=True, music_usage_confirmed=True)
        path = self.root/'pull-source.mp4'
        shutil.copyfile(self.root/'complete.mp4', path)
        expected = path.read_bytes()
        ledger = {}
        variants = []
        def save(vid, updates):
            ledger.update(updates)
            return dict(ledger)
        def url(variant):
            variants.append(variant)
            return 'https://example.com/media?variant=' + variant
        with ExitStack() as ctx:
            for name, value in {
                '_prepare_bgm_video': (path, {}), '_tiktok_config':config,
                'active_tokens':{'access_token':'fixture'},
                'query_creator_info':{'privacy_level_options':['SELF_ONLY']},
                'initialize_direct_post_from_url':{'publish_id':'fixture'},
                'load_publish_job':ledger,
            }.items(): ctx.enter_context(patch.object(web,name,return_value=value))
            ctx.enter_context(patch.object(web,'save_publish_job',side_effect=save))
            web._publish_tiktok_media(DouyinItem(video_id='fixture',dub_manifest={'rendered_duration':2}),path,request,video_id='fixture',pull_media_url_factory=url)
        shutil.copyfile(self.root/'silent.mp4', path)
        expires = int(time.time()) + 60
        signature = web._tiktok_media_signature('workflow:j', expires, 'fixture', variant=variants[0])
        with patch.object(web.TikTokConfig,'load',return_value=config), patch.object(web,'_workflow_publish_media',return_value=({}, {}, path)):
            response = web.tiktok_workflow_public_media('j',expires,signature,variants[0])
            self.assertEqual(Path(response.path).read_bytes(), expected)
            with self.assertRaises(HTTPException):
                web.tiktok_workflow_public_media('j',expires,signature,'../complete.mp4')
        self.assertEqual(ledger['media_sha256'],hashlib.sha256(expected).hexdigest())

    def test_studio_handoff_rejects_missing_audio(self):
        with patch.object(web, '_workflow_publish_media', return_value=({'job_id':'j'}, {'video_id':'fixture'}, self.root/'silent.mp4')), patch.object(web, 'launch_studio_assist', side_effect=AssertionError('Invalid media must not be uploaded')):
            with self.assertRaises(HTTPException) as raised:
                web.workflow_studio('j', web.TikTokStudioRequest(caption='fixture'))
            self.assertEqual(raised.exception.status_code,409)

    def test_browser_without_target_metadata_never_uses_recommendation(self):
        from contextlib import ExitStack
        import itertools
        ws = Mock()
        state = {'videoCurrentSrc':'https://v1.douyinvod.com/silent.mp4', 'mediaResponses':['https://v1.douyinvod.com/recommended.mp4']}
        def send(raw):
            cmd = json.loads(raw)
            ws.recv.return_value = json.dumps({'id':cmd['id'], 'result':{'result':{'value':json.dumps(state)}}})
        ws.send.side_effect = send
        clock = itertools.count(0, .05)
        with ExitStack() as ctx:
            ctx.enter_context(patch('websocket.create_connection',return_value=ws))
            ctx.enter_context(patch.object(cap,'EDGE_PATHS',(self.root/'silent.mp4',)))
            ctx.enter_context(patch.object(cap,'_resolve_video_id',return_value='7697493865175724258'))
            ctx.enter_context(patch.object(cap,'urlopen',return_value=Mock(read=lambda:json.dumps([{'type':'page','webSocketDebuggerUrl':'ws://localhost'}]).encode())))
            ctx.enter_context(patch.object(cap.subprocess,'Popen',return_value=Mock(poll=lambda:0)))
            ctx.enter_context(patch.object(cap.time,'sleep'))
            ctx.enter_context(patch.object(cap.time,'monotonic',side_effect=lambda:next(clock)))
            ctx.enter_context(patch.object(cap,'BROWSER_CAPTURE_TIMEOUT',1))
            with self.assertRaisesRegex(RuntimeError,'作品'):
                cap._parse_with_edge('https://www.douyin.com/video/7697493865175724258',root=self.root)


if __name__ == '__main__':
    unittest.main()
