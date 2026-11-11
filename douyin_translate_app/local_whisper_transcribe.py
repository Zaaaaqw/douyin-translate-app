from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from pathlib import Path
from typing import Any


PROGRESS_PREFIX = "SPEECH_PROGRESS="
RESULT_PREFIX = "SPEECH_RESULT="
ERROR_PREFIX = "SPEECH_ERROR="
SAMPLE_RATE = 16000
# Hyper-threads compete for the same AVX units; 4 threads measured faster than 8 on a 4C/8T laptop.
DEFAULT_CPU_THREADS = max(1, min(4, os.cpu_count() or 4))
_MODELS: dict[tuple, Any] = {}


def _progress(percent: int, message: str) -> None:
    payload = {"progress": max(0, min(100, int(percent))), "message": str(message)}
    print(PROGRESS_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


def _stamp(seconds: float) -> str:
    millis = max(0, round(seconds * 1000))
    hours, remainder = divmod(millis, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, ms = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{ms:03}"


def _cuda_available() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


def _resolve_runtime(model: str, device: str, compute_type: str) -> tuple[str, str, str]:
    requested_model = str(model or "auto").strip().lower()
    requested_device = str(device or "auto").strip().lower()
    has_cuda = _cuda_available()
    resolved_device = "cuda" if requested_device == "auto" and has_cuda else requested_device
    if resolved_device == "auto":
        resolved_device = "cpu"
    resolved_model = ("turbo" if resolved_device == "cuda" else "small") if requested_model == "auto" else requested_model
    resolved_compute = str(compute_type or "auto").strip().lower()
    if resolved_compute == "auto":
        resolved_compute = "float16" if resolved_device == "cuda" else "int8"
    return resolved_model, resolved_device, resolved_compute


def _load_model(args: argparse.Namespace, model_name: str, device: str, compute_type: str):
    cpu_threads = int(args.cpu_threads or DEFAULT_CPU_THREADS)
    download_root = str(args.download_root.resolve())
    key = (model_name, device, compute_type, download_root, cpu_threads)
    model = _MODELS.get(key)
    if model is not None:
        _progress(5, f"复用已加载的本地语音模型 {model_name}")
        return model
    from faster_whisper import WhisperModel

    _progress(5, f"正在加载本地语音模型 {model_name}（首次使用会自动下载）")
    model = WhisperModel(
        model_name,
        device=device,
        compute_type=compute_type,
        cpu_threads=cpu_threads,
        download_root=download_root,
    )
    _MODELS[key] = model
    return model


def _transcribe(args: argparse.Namespace, model_name: str, device: str, compute_type: str):
    from faster_whisper import BatchedInferencePipeline, decode_audio

    model = _load_model(args, model_name, device, compute_type)
    _progress(8, "正在解码音频并检测人声片段")
    audio = decode_audio(str(args.input.resolve()), sampling_rate=SAMPLE_RATE)
    _progress(12, f"音频解码完成（{len(audio) / SAMPLE_RATE:.1f} 秒），正在准备识别")
    batch_size = int(args.batch_size or (8 if device == "cuda" else 4))
    options = {
        "language": args.language,
        "beam_size": max(1, int(args.beam_size)),
        "vad_filter": True,
        "vad_parameters": {"min_silence_duration_ms": 350},
        "condition_on_previous_text": False,
    }
    try:
        pipeline = BatchedInferencePipeline(model=model)
        # Batched mode defaults to one segment per ~30 s VAD chunk; timestamps keep subtitle-sized segments.
        result = pipeline.transcribe(audio, batch_size=batch_size, without_timestamps=False, **options)
    except (TypeError, AttributeError):
        result = model.transcribe(audio, **options)
    _progress(15, f"正在用 {device.upper()} 识别中文原声")
    return result


def _collect_segments(raw_segments, info) -> list[dict]:
    segments: list[dict] = []
    duration = max(0.0, float(getattr(info, "duration", 0.0) or 0.0))
    for segment in raw_segments:
        text = str(segment.text or "").strip()
        if not text:
            continue
        segments.append(
            {
                "start": round(float(segment.start), 3),
                "end": round(float(segment.end), 3),
                "text_zh": text,
            }
        )
        if duration > 0:
            percent = 15 + int(min(1.0, float(segment.end) / duration) * 78)
            _progress(percent, f"正在识别中文原声：{float(segment.end):.1f}/{duration:.1f} 秒")
    return segments


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local Faster-Whisper transcription")
    parser.add_argument("--serve", action="store_true", help="Keep models loaded and read JSON jobs from stdin")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--model", default="auto")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--download-root", type=Path)
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--compute-type", default="auto")
    parser.add_argument("--batch-size", type=int, default=0)
    parser.add_argument("--beam-size", type=int, default=1)
    parser.add_argument("--cpu-threads", type=int, default=0)
    parser.add_argument("--source-fingerprint", default="")
    return parser


def run_job(args: argparse.Namespace) -> dict:
    if args.input is None or args.output_dir is None or args.download_root is None:
        raise ValueError("--input, --output-dir and --download-root are required")
    if not args.input.is_file():
        raise FileNotFoundError(f"Input video not found: {args.input}")
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    args.download_root.resolve().mkdir(parents=True, exist_ok=True)

    model_name, device, compute_type = _resolve_runtime(args.model, args.device, args.compute_type)
    try:
        raw_segments, info = _transcribe(args, model_name, device, compute_type)
        segments = _collect_segments(raw_segments, info)
    except Exception:
        if args.device != "auto" or device != "cuda":
            raise
        # Auto mode transparently recovers from a mismatched GPU driver/runtime.
        for key in [key for key in _MODELS if key[1] == "cuda"]:
            _MODELS.pop(key, None)
        model_name = "small" if str(args.model).lower() == "auto" else str(args.model)
        device, compute_type = "cpu", "int8"
        _progress(8, "GPU 语音识别未就绪，正在切换 CPU 高速模式")
        raw_segments, info = _transcribe(args, model_name, device, compute_type)
        segments = _collect_segments(raw_segments, info)

    transcript = "\n".join(segment["text_zh"] for segment in segments)
    metadata = {
        "source_fingerprint": args.source_fingerprint,
        "requested_model": args.model,
        "model": model_name,
        "device": device,
        "compute_type": compute_type,
        "language": getattr(info, "language", args.language),
        "language_probability": float(getattr(info, "language_probability", 0.0) or 0.0),
        "speech_detected": bool(segments),
        "segments": segments,
    }
    (output_dir / "asr_transcript_zh.txt").write_text(transcript + "\n", encoding="utf-8")
    (output_dir / "asr_segments_zh.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    srt = "\n".join(
        f"{index}\n{_stamp(segment['start'])} --> {_stamp(segment['end'])}\n{segment['text_zh']}\n"
        for index, segment in enumerate(segments, 1)
    )
    (output_dir / "asr_subtitles_zh.srt").write_text(srt, encoding="utf-8")
    if segments:
        _progress(100, f"中文原声识别完成，共 {len(segments)} 段")
    else:
        _progress(100, "未检测到清晰中文人声，发布副标题保留，口播生成暂停")
    return {
        "status": "complete",
        "model": model_name,
        "device": device,
        "segments": len(segments),
        "speech_detected": bool(segments),
        "characters": len(transcript),
        "output_dir": str(output_dir),
    }


def serve(parser: argparse.ArgumentParser, stdin=None) -> None:
    """One JSON request per line: {"argv": [...]}; replies with a RESULT or ERROR line."""
    for line in stdin or sys.stdin:
        if not line.strip():
            continue
        try:
            argv = json.loads(line).get("argv") or []
            summary = run_job(parser.parse_args([str(value) for value in argv]))
            print(RESULT_PREFIX + json.dumps(summary, ensure_ascii=False), flush=True)
        except (Exception, SystemExit) as exc:
            payload = {"error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-2500:]}
            print(ERROR_PREFIX + json.dumps(payload, ensure_ascii=False), flush=True)


def main() -> None:
    parser = _build_parser()
    args = parser.parse_args()
    if args.serve:
        serve(parser)
        return
    print(json.dumps(run_job(args), ensure_ascii=False))


if __name__ == "__main__":
    main()
