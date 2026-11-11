"""Photo-only publication assets: immutable copies, never alter downloaded originals."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import subprocess
import time
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import av
import imageio_ffmpeg
from pydantic import BaseModel, Field, field_validator

from .gallery import gallery_asset, gallery_directory
from .tiktok_client import utf16_length


class GalleryPublishRequest(BaseModel):
    account_binding: str = Field(min_length=64, max_length=64)
    title: str = Field(default="", max_length=90)
    description: str = Field(default="", max_length=4000)
    image_indices: list[int] = Field(min_length=1, max_length=35)
    cover_index: int = Field(ge=0, le=34)
    publish_mode: Literal["DIRECT_POST", "MEDIA_UPLOAD"] = "DIRECT_POST"
    privacy_level: str = Field(default="", max_length=100)
    allow_comment: bool = False
    auto_add_music: bool = False
    is_aigc: bool = False
    brand_content_toggle: bool = False
    brand_organic_toggle: bool = False
    commercial_disclosure: bool = False
    branded_content_policy_confirmed: bool = False
    ownership_confirmed: bool
    publish_consent: bool
    music_usage_confirmed: bool

    @field_validator("image_indices")
    @classmethod
    def unique_indices(cls, value):
        if any(index < 1 for index in value) or len(set(value)) != len(value):
            raise ValueError("请选择不重复的图片")
        return value

    @field_validator("title", "description")
    @classmethod
    def text_limits(cls, value, info):
        limit = 90 if info.field_name == "title" else 4000
        if utf16_length(value) > limit:
            raise ValueError(f"{info.field_name} 超过 {limit} 个 UTF-16 字符")
        return value


def account_binding(config, tokens: dict) -> str:
    # Stable across refresh, changes on account switch; never expose access tokens.
    identity = str(tokens.get("open_id") or tokens.get("access_token") or "")
    if not identity:
        raise ValueError("请重新连接 TikTok 账号")
    message = f"photo-account:{config.client_key}:{identity}"
    return hmac.new(config.client_secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def photo_path(root: Path, video_id: str, version: str, index: int) -> Path:
    if not 1 <= index <= 100:
        raise ValueError("图片编号无效")
    directory = gallery_directory(root, video_id, version)
    path = (directory / "publish-photos" / f"{index:03d}.jpg").resolve()
    if not path.is_relative_to(directory):
        raise ValueError("图片路径无效")
    return path


def prepare_photo(root: Path, video_id: str, version: str, index: int) -> Path:
    source = gallery_asset(root, video_id, version, index, "image")
    target = photo_path(root, video_id, version, index)
    if target.is_file():
        return target
    with av.open(str(source)) as container:
        frame = next(container.decode(video=0))
        width, height = frame.width, frame.height
    # TikTok's photo endpoint accepts JPEG/WebP at up to 1080p; preserve aspect ratio.
    scale = min(1, 1080 / min(width, height), 1920 / max(width, height))
    out_width, out_height = max(1, int(width * scale)), max(1, int(height * scale))
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(secrets.token_hex(8) + ".jpg")
    try:
        subprocess.run(
            [imageio_ffmpeg.get_ffmpeg_exe(), "-v", "error", "-nostdin", "-y", "-i", str(source),
             "-frames:v", "1", "-vf", f"scale={out_width}:{out_height}", "-q:v", "2",
             "-update", "1", str(temporary)], check=True, capture_output=True, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if not 0 < temporary.stat().st_size <= 20_000_000:
            raise ValueError("发布图片超过 20 MB")
        with av.open(str(temporary)) as container:
            next(container.decode(video=0))
        temporary.replace(target)
        return target
    finally:
        temporary.unlink(missing_ok=True)


def photo_signature(secret: str, video_id: str, version: str, index: int, expires: int) -> str:
    message = f"photo:{video_id}:{version}:{index}:{expires}"
    return hmac.new(secret.encode(), message.encode(), hashlib.sha256).hexdigest()


def signed_photo_url(config, video_id: str, version: str, index: int) -> str:
    parsed = urlsplit(config.media_base_url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.query or parsed.fragment:
        raise ValueError("图片发布需要有效的 HTTPS 媒体地址")
    if not config.media_signing_secret:
        raise ValueError("媒体签名密钥尚未配置")
    expires = int(time.time()) + 21600
    signature = photo_signature(config.media_signing_secret, video_id, version, index, expires)
    # Keep photos under the existing /tiktok-media/ verification prefix.
    # Keep authentication in path segments. Some remote media fetchers reject or
    # normalize query strings before downloading, even after accepting the init call.
    return f"{config.media_base_url}/photos/{video_id}/{version}/{expires}/{signature}/{index}.jpg"
