"""Ordered image/Live Photo capture; deliberately separate from the speech pipeline."""
from __future__ import annotations

import json
import re
import secrets
import shutil
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urljoin, urlparse

import av
import requests

MAX_IMAGES = 100
MAX_ASSET_BYTES = 50_000_000
MAX_GALLERY_BYTES = 500_000_000
IMAGE_SUFFIXES = {"png": ".png", "mjpeg": ".jpg", "webp": ".webp", "gif": ".gif"}


def media_allowed(url: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    return (parsed.scheme == "https" and parsed.port in (None, 443)
            and not parsed.username and not parsed.password
            and any(host == domain or host.endswith("." + domain)
                    for domain in ("douyinpic.com", "byteimg.com", "douyincdn.com", "douyinvod.com")))


def _urls(values) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(url for url in values if isinstance(url, str) and media_allowed(url)))


def parse_gallery(data: dict) -> dict:
    images = data.get("images")
    if not isinstance(images, list) or not 1 <= len(images) <= MAX_IMAGES:
        raise RuntimeError("图集数量异常，支持 1–100 张图片")
    parsed = []
    for index, image in enumerate(images, 1):
        if not isinstance(image, dict):
            raise RuntimeError(f"第 {index} 张图片信息不完整")
        urls = _urls([*(image.get("url_list") or []), *(image.get("download_url_list") or [])])
        video = image.get("video") or {}
        candidates = []
        for bitrate in video.get("bit_rate") or []:
            addr = bitrate.get("play_addr") or {}
            candidates.append((int(addr.get("width") or 0) * int(addr.get("height") or 0),
                               int(bitrate.get("bit_rate") or 0), addr.get("url_list") or []))
        motion_urls = []
        for _, _, values in sorted(candidates, key=lambda item: item[:2], reverse=True):
            motion_urls.extend(_urls(values))
        motion_urls.extend(_urls((video.get("play_addr") or {}).get("url_list")))
        motion_urls = list(dict.fromkeys(motion_urls))
        if not urls or ((image.get("live_photo_type") or video) and not motion_urls):
            raise RuntimeError(f"第 {index} 张图片或实况动态地址缺失，请重试浏览器解析")
        parsed.append({"index": index, "image_urls": urls, "motion_urls": motion_urls})
    return {"video_id": str(data["aweme_id"] if data.get("aweme_id") else data["id"]),
            "media_kind": "gallery", "description": str(data.get("desc") or ""),
            "images": parsed}


def gallery_directory(root: Path, video_id: str, version: str = "") -> Path:
    if (not isinstance(video_id, str) or not re.fullmatch(r"\d{12,24}", video_id)
            or not isinstance(version, str) or (version and not re.fullmatch(r"[0-9a-f]{32}", version))):
        raise ValueError("图集标识格式错误")
    root = root.resolve()
    base = root / "galleries"
    path = base / video_id
    if version:
        path /= version
    if path.resolve() != path or base.resolve() != base:
        raise ValueError("图集目录包含外部路径链接")
    return path


def _probe(path: Path, motion: bool) -> dict:
    with av.open(str(path)) as media:
        if not media.streams.video:
            raise RuntimeError("素材缺少可解码画面")
        stream = media.streams.video[0]
        frame = next(media.decode(video=0))
        codec = stream.codec_context.name
        if not motion and codec not in IMAGE_SUFFIXES:
            raise RuntimeError("图片格式不受支持")
        if motion and ("mp4" not in media.format.name or not media.duration):
            raise RuntimeError("实况动态文件不是有效 MP4")
        return {"width": frame.width, "height": frame.height,
                "suffix": ".mp4" if motion else IMAGE_SUFFIXES[codec],
                "duration": round(media.duration / av.time_base, 3) if motion else 0}


def _download(session, urls: list[str], target: Path, motion: bool) -> dict:
    for original in urls:
        try:
            url = original
            for _ in range(4):
                if not media_allowed(url):
                    raise RuntimeError("媒体地址不在允许的 CDN 范围")
                response = session.get(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://www.douyin.com/"},
                                       stream=True, allow_redirects=False, timeout=(10, 30))
                try:
                    if response.status_code in (301, 302, 303, 307, 308):
                        url = urljoin(url, response.headers.get("Location", ""))
                        continue
                    response.raise_for_status()
                    expected = int(response.headers.get("Content-Length") or 0)
                    if expected > MAX_ASSET_BYTES:
                        raise RuntimeError("单个素材超过 50 MB")
                    size = 0
                    with target.open("wb") as output:
                        for chunk in response.iter_content(128 * 1024):
                            size += len(chunk)
                            if size > MAX_ASSET_BYTES:
                                raise RuntimeError("单个素材超过 50 MB")
                            output.write(chunk)
                    if not size or (expected and size != expected):
                        raise RuntimeError("素材下载不完整")
                    return {**_probe(target, motion), "bytes": size}
                finally:
                    response.close()
            raise RuntimeError("媒体重定向次数过多")
        except (OSError, ValueError, RuntimeError, StopIteration, requests.RequestException, av.error.FFmpegError):
            target.unlink(missing_ok=True)
    raise RuntimeError("素材下载或解码失败，请重试；已有图集保持不变")


@dataclass(frozen=True)
class GalleryCaptureResult:
    video_id: str
    gallery_version: str
    images: list[dict]
    caption: str
    cached: bool = False

    def as_dict(self):
        return {"video_id": self.video_id, "media_kind": "gallery", "gallery_version": self.gallery_version,
                "images": self.images, "image_count": len(self.images), "caption": self.caption,
                "cached": self.cached}


def load_gallery(root: Path, video_id: str, version: str) -> dict:
    directory = gallery_directory(root, video_id, version)
    value = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("video_id") != video_id or value.get("gallery_version") != version
            or not isinstance(value.get("caption"), str)
            or not isinstance(value.get("images"), list) or not 1 <= len(value["images"]) <= MAX_IMAGES):
        raise ValueError("图集清单不完整")
    for index, item in enumerate(value["images"], 1):
        if (not isinstance(item, dict) or item.get("index") != index
                or not isinstance(item.get("image_file"), str)
                or not re.fullmatch(r"\d{3}\.(?:png|jpg|webp|gif)", item["image_file"])
                or not all(isinstance(item.get(key), int) and item[key] > 0 for key in ("width", "height"))):
            raise ValueError("图集图片条目不完整")
        if item.get("motion_file") and (not isinstance(item["motion_file"], str)
                or not re.fullmatch(r"\d{3}-motion\.mp4", item["motion_file"])):
            raise ValueError("图集动态条目不完整")
    return value


def gallery_asset(root: Path, video_id: str, version: str, index: int, kind: str) -> Path:
    manifest = load_gallery(root, video_id, version)
    if kind not in ("image", "motion") or not 1 <= index <= len(manifest["images"]):
        raise ValueError("图片序号或类型不正确")
    item = manifest["images"][index - 1]
    name = str(item.get(kind + "_file") or "")
    if not re.fullmatch(r"\d{3}(?:-motion)?\.(?:png|jpg|webp|gif|mp4)", name):
        raise ValueError("素材文件名称不正确")
    directory = gallery_directory(root, video_id, version)
    path = (directory / name).resolve()
    if path.parent != directory or not path.is_file():
        raise FileNotFoundError("图集素材文件缺失")
    return path


def capture_gallery(metadata: dict, *, root: Path, session, source_url: str, force: bool = False) -> GalleryCaptureResult:
    video_id = metadata["video_id"]
    directory = gallery_directory(root, video_id)
    current = directory / "current.json"
    if not force:
        try:
            pointer = json.loads(current.read_text(encoding="utf-8"))
            if not isinstance(pointer, dict) or not isinstance(pointer.get("version"), str) or not pointer["version"]:
                raise ValueError("图集版本记录不完整")
            version = pointer["version"]
            manifest = load_gallery(root, video_id, version)
            if len(manifest["images"]) != len(metadata["images"]):
                raise ValueError("图集数量有变更")
            for index, image in enumerate(metadata["images"], 1):
                _probe(gallery_asset(root, video_id, version, index, "image"), False)
                if bool(image["motion_urls"]) != bool(manifest["images"][index - 1].get("motion_file")):
                    raise ValueError("图集动态类型有变更")
                if image["motion_urls"]:
                    _probe(gallery_asset(root, video_id, version, index, "motion"), True)
            return GalleryCaptureResult(video_id, version, manifest["images"], manifest["caption"], True)
        except (OSError, ValueError, KeyError, RuntimeError, StopIteration, av.error.FFmpegError):
            pass
    version = secrets.token_hex(16)
    output_dir = gallery_directory(root, video_id, version)
    output_dir.mkdir(parents=True, exist_ok=False)
    assets = [{"index": index} for index in range(1, len(metadata["images"]) + 1)]
    tasks = [(index, kind, urls) for index, image in enumerate(metadata["images"], 1)
             for kind, urls in (("image", image["image_urls"]), ("motion", image["motion_urls"])) if urls]
    try:
        def fetch(task):
            index, kind, urls = task
            temporary = output_dir / f"{index:03d}-{kind}.part"
            # One session per worker avoids shared mutable connection/cookie state.
            client = session
            if isinstance(session, requests.Session):
                client = requests.Session()
                client.headers.update(session.headers)
                client.cookies.update(session.cookies)
                client.proxies.update(session.proxies)
                client.verify = session.verify
                client.trust_env = session.trust_env
            try:
                return index, kind, temporary, _download(client, urls, temporary, kind == "motion")
            finally:
                if client is not session:
                    client.close()

        with ThreadPoolExecutor(max_workers=min(3, len(tasks))) as executor:
            downloaded = list(executor.map(fetch, tasks))
        total = sum(probe["bytes"] for _, _, _, probe in downloaded)
        if total > MAX_GALLERY_BYTES:
            raise RuntimeError("图集素材总大小超过 500 MB")
        for index, kind, temporary, probe in downloaded:
            entry = assets[index - 1]
            name = f"{index:03d}" + ("-motion" if kind == "motion" else "") + probe["suffix"]
            temporary.replace(output_dir / name)
            entry[kind + "_file"] = name
            if kind == "image":
                entry.update(width=probe["width"], height=probe["height"])
            else:
                entry.update(motion_width=probe["width"], motion_height=probe["height"], duration=probe["duration"])
        result = GalleryCaptureResult(video_id, version, assets, metadata["description"])
        (output_dir / "manifest.json").write_text(json.dumps(result.as_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        pointer = directory / (version + ".tmp")
        pointer.write_text(json.dumps({"version": version}), encoding="utf-8")
        pointer.replace(current)
        return result
    except BaseException:
        # Only this newly-created, boundary-checked version is removed on failure.
        assert output_dir.parent == directory and output_dir.resolve() == output_dir
        shutil.rmtree(output_dir)
        raise


def gallery_zip(root: Path, video_id: str, version: str):
    manifest = load_gallery(root, video_id, version)
    output = tempfile.TemporaryFile()
    try:
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
            total = 0
            for index, item in enumerate(manifest["images"], 1):
                for kind in ("image", "motion"):
                    if not item.get(kind + "_file"):
                        continue
                    path = gallery_asset(root, video_id, version, index, kind)
                    total += path.stat().st_size
                    if total > MAX_GALLERY_BYTES:
                        raise ValueError("图集超过打包大小上限")
                    archive.write(path, path.name)
            archive.writestr("caption.txt", manifest.get("caption", ""))
        output.seek(0)
        return output
    except BaseException:
        output.close()
        raise
