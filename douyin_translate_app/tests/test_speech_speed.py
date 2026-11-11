import io
import json
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from douyin_translate_app import local_whisper_transcribe as lwt
from douyin_translate_app import speech_pipeline as sp
from douyin_translate_app import translate_asr_segments as tas


FAKE_WORKER = r'''
import json, os, sys
for line in sys.stdin:
    argv = json.loads(line)["argv"]
    if argv[0] == "crash":
        os._exit(3)
    if argv[0] == "fail":
        print("SPEECH_ERROR=" + json.dumps({"error": "boom"}), flush=True)
        continue
    print('SPEECH_PROGRESS={"progress":50,"message":"half"}', flush=True)
    print("SPEECH_RESULT=" + json.dumps({"pid": os.getpid()}), flush=True)
'''


class TranscribeOptionsTests(unittest.TestCase):
    def setUp(self):
        lwt._MODELS.clear()
        self.addCleanup(lwt._MODELS.clear)

    def _fake_faster_whisper(self):
        module = MagicMock()
        module.decode_audio.return_value = [0.0] * 16000
        module.BatchedInferencePipeline.return_value.transcribe.return_value = ([], SimpleNamespace(duration=1.0))
        return module

    def _args(self, tmp):
        return SimpleNamespace(
            input=Path(tmp) / "in.mp4", download_root=Path(tmp), language="zh",
            batch_size=0, beam_size=1, cpu_threads=0,
        )

    def test_batched_keeps_subtitle_timestamps_and_reuses_model(self):
        fake = self._fake_faster_whisper()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(sys.modules, {"faster_whisper": fake}), redirect_stdout(io.StringIO()) as out:
            args = self._args(tmp)
            lwt._transcribe(args, "small", "cpu", "int8")
            lwt._transcribe(args, "small", "cpu", "int8")
        self.assertEqual(fake.WhisperModel.call_count, 1)
        self.assertEqual(fake.WhisperModel.call_args.kwargs["cpu_threads"], lwt.DEFAULT_CPU_THREADS)
        self.assertLessEqual(lwt.DEFAULT_CPU_THREADS, 4)
        kwargs = fake.BatchedInferencePipeline.return_value.transcribe.call_args.kwargs
        self.assertIs(kwargs["without_timestamps"], False)
        self.assertIn("复用已加载", out.getvalue())
        self.assertIn("正在解码音频", out.getvalue())

    def test_serve_replies_result_and_error_per_request(self):
        parser = lwt._build_parser()
        stdin = io.StringIO(json.dumps({"argv": ["--input", "a.mp4"]}) + "\n\n" + json.dumps({"argv": ["--bad-flag"]}) + "\n")
        with patch.object(lwt, "run_job", return_value={"status": "complete"}), redirect_stdout(io.StringIO()) as out:
            with patch("sys.stderr", io.StringIO()):
                lwt.serve(parser, stdin)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], lwt.RESULT_PREFIX + '{"status": "complete"}')
        self.assertTrue(lines[1].startswith(lwt.ERROR_PREFIX))


class AsrWorkerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        script = Path(tmp.name) / "fake_worker.py"
        script.write_text(FAKE_WORKER, encoding="utf-8")
        patcher = patch.object(sp, "ASR_SCRIPT", script)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.worker = sp._AsrWorker()
        self.addCleanup(self.worker.shutdown)

    def run_job(self, name, progress=None):
        return self.worker.run([name], timeout=60, progress_start=0, progress_end=10, progress_callback=progress)

    def test_process_is_reused_errors_propagate_and_crash_restarts(self):
        progress = []
        first = self.run_job("ok", lambda p, m: progress.append((p, m)))
        self.assertEqual(self.run_job("ok")["pid"], first["pid"])
        self.assertEqual(progress, [(5, "half")])
        with self.assertRaisesRegex(RuntimeError, "boom"):
            self.run_job("fail")
        self.assertEqual(self.run_job("ok")["pid"], first["pid"])
        with self.assertRaises(RuntimeError):
            self.run_job("crash")
        self.assertNotEqual(self.run_job("ok")["pid"], first["pid"])


class ConcurrentTranslationTests(unittest.TestCase):
    def test_batches_run_concurrently_and_keep_order(self):
        barrier = threading.Barrier(3, timeout=5)

        def fake(_config, _reference, batch):
            barrier.wait()
            return {source["index"]: {"text_en": f"en {source['index']}"} for source in batch}

        batches = [[{"index": 0}], [{"index": 1}], [{"index": 2}]]
        with patch.object(tas, "_translate_batch_validated", side_effect=fake), redirect_stdout(io.StringIO()):
            results = tas._translate_batches(None, "", batches, concurrency=3)
        self.assertEqual([list(result) for result in results], [[0], [1], [2]])

    def test_failure_propagates(self):
        with patch.object(tas, "_translate_batch_validated", side_effect=RuntimeError("bad batch")), redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(RuntimeError, "bad batch"):
                tas._translate_batches(None, "", [[{"index": 0}], [{"index": 1}]], concurrency=2)


if __name__ == "__main__":
    unittest.main()
