from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.config import get_app_base_dir
from app.models import VideoMetadata


VIDEO_EXTENSIONS = {
    ".mp4",
    ".mov",
    ".mkv",
    ".avi",
    ".flv",
    ".wmv",
    ".m4v",
    ".ts",
    ".webm",
}
MUSIC_EXTENSIONS = {".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg"}


@dataclass
class EncoderOption:
    key: str
    label: str
    available: bool
    description: str
    h264_encoder: str
    h265_encoder: str
    h264_available: bool
    h265_available: bool


@dataclass
class FFmpegEnvironment:
    ffmpeg_path: Path | None
    ffprobe_path: Path | None
    encoders: list[EncoderOption]

    @property
    def is_ready(self) -> bool:
        return self.ffmpeg_path is not None and self.ffprobe_path is not None


def is_video_file(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTENSIONS


def is_music_file(path: Path) -> bool:
    return path.suffix.lower() in MUSIC_EXTENSIONS


def get_bundled_binary_candidates(binary_name: str) -> Iterable[Path]:
    base_dir = get_app_base_dir()
    candidates = [
        base_dir / f"{binary_name}.exe",
        base_dir / "ffmpeg" / "bin" / f"{binary_name}.exe",
        base_dir / "bin" / f"{binary_name}.exe",
    ]
    if getattr(sys, "_MEIPASS", None):
        meipass = Path(sys._MEIPASS)
        candidates.extend(
            [
                meipass / f"{binary_name}.exe",
                meipass / "ffmpeg" / "bin" / f"{binary_name}.exe",
                meipass / "bin" / f"{binary_name}.exe",
            ]
        )
    return candidates


def find_binary(binary_name: str) -> Path | None:
    detected = shutil.which(binary_name)
    if detected:
        return Path(detected).resolve()

    for candidate in get_bundled_binary_candidates(binary_name):
        if candidate.exists():
            return candidate.resolve()
    return None


def probe_ffmpeg_environment() -> FFmpegEnvironment:
    ffmpeg_path = find_binary("ffmpeg")
    ffprobe_path = find_binary("ffprobe")
    encoders = detect_encoders(ffmpeg_path) if ffmpeg_path else default_encoder_options()
    return FFmpegEnvironment(ffmpeg_path=ffmpeg_path, ffprobe_path=ffprobe_path, encoders=encoders)


def windows_subprocess_kwargs() -> dict[str, object]:
    if os.name != "nt":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "startupinfo": startupinfo,
        "creationflags": subprocess.CREATE_NO_WINDOW,
    }


def default_encoder_options() -> list[EncoderOption]:
    return [
        EncoderOption("auto", "自动选择（推荐）", True, "自动优先使用 GPU，可用时回退 CPU", "auto", "auto", True, True),
        EncoderOption("nvenc", "NVIDIA NVENC", False, "适用于 NVIDIA 显卡", "h264_nvenc", "hevc_nvenc", False, False),
        EncoderOption("amf", "AMD AMF", False, "适用于 AMD 显卡", "h264_amf", "hevc_amf", False, False),
        EncoderOption("qsv", "Intel QuickSync", False, "适用于 Intel 核显", "h264_qsv", "hevc_qsv", False, False),
        EncoderOption("cpu", "CPU", True, "通用兼容模式", "libx264", "libx265", True, True),
    ]


def detect_encoders(ffmpeg_path: Path) -> list[EncoderOption]:
    options = default_encoder_options()
    try:
        result = subprocess.run(
            [str(ffmpeg_path), "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            timeout=15,
            check=False,
            **windows_subprocess_kwargs(),
        )
        output = f"{result.stdout}\n{result.stderr}"
    except (subprocess.SubprocessError, OSError):
        return options

    availability = {
        "nvenc": {"h264": "h264_nvenc" in output, "h265": "hevc_nvenc" in output},
        "amf": {"h264": "h264_amf" in output, "h265": "hevc_amf" in output},
        "qsv": {"h264": "h264_qsv" in output, "h265": "hevc_qsv" in output},
        "cpu": {"h264": "libx264" in output or True, "h265": "libx265" in output or True},
    }
    updated: list[EncoderOption] = []
    for option in options:
        if option.key in availability:
            codec_info = availability[option.key]
            updated.append(
                EncoderOption(
                    key=option.key,
                    label=option.label,
                    available=codec_info["h264"] or codec_info["h265"],
                    description=option.description,
                    h264_encoder=option.h264_encoder,
                    h265_encoder=option.h265_encoder,
                    h264_available=codec_info["h264"],
                    h265_available=codec_info["h265"],
                )
            )
        else:
            updated.append(option)
    return updated


def resolve_encoder(selection_key: str, encoders: list[EncoderOption], video_codec: str) -> EncoderOption:
    encoder_map = {encoder.key: encoder for encoder in encoders}
    wants_h265 = video_codec == "h265"
    if selection_key == "auto":
        for key in ("nvenc", "amf", "qsv", "cpu"):
            option = encoder_map.get(key)
            if option and codec_supported(option, wants_h265):
                return option
        return encoder_map["cpu"]
    option = encoder_map.get(selection_key)
    if option and codec_supported(option, wants_h265):
        return option
    return encoder_map["cpu"]


def codec_supported(option: EncoderOption, wants_h265: bool) -> bool:
    return option.h265_available if wants_h265 else option.h264_available


def resolved_ffmpeg_encoder(option: EncoderOption, video_codec: str) -> str:
    wants_h265 = video_codec == "h265"
    if option.key == "auto":
        return "libx265" if wants_h265 else "libx264"
    return option.h265_encoder if wants_h265 else option.h264_encoder


def parse_bitrate_to_bits(value: str) -> int:
    text = value.strip().upper()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([KMG])", text)
    if not match:
        raise ValueError("码率格式错误，请使用如 4M、8M、1200K。")

    number = float(match.group(1))
    unit = match.group(2)
    multiplier = {"K": 1_000, "M": 1_000_000, "G": 1_000_000_000}[unit]
    return int(number * multiplier)


def probe_video_metadata(ffprobe_path: Path, video_path: Path) -> VideoMetadata:
    command = [
        str(ffprobe_path),
        "-v",
        "error",
        "-show_entries",
        "stream=index,codec_type,codec_name,width,height,duration:format=duration",
        "-of",
        "json",
        str(video_path),
    ]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=20,
        check=False,
        **windows_subprocess_kwargs(),
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "ffprobe 获取媒体信息失败。")

    payload = json.loads(result.stdout or "{}")
    metadata = VideoMetadata()
    streams = payload.get("streams", [])
    for stream in streams:
        stream_type = stream.get("codec_type")
        if stream_type == "video" and not metadata.width:
            metadata.width = int(stream.get("width") or 0)
            metadata.height = int(stream.get("height") or 0)
            metadata.video_codec = stream.get("codec_name") or ""
            duration = stream.get("duration")
            if duration:
                metadata.duration = float(duration)
        elif stream_type == "audio":
            metadata.has_audio = True
            metadata.audio_codec = stream.get("codec_name") or ""

    format_info = payload.get("format", {})
    if not metadata.duration:
        metadata.duration = float(format_info.get("duration") or 0.0)
    return metadata


def ensure_directory(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def build_output_path(output_dir: Path, source_path: Path) -> Path:
    sanitized_stem = re.sub(r"[^\w\-一-龥]+", "_", source_path.stem).strip("_") or "output"
    candidate = output_dir / f"{sanitized_stem}_compressed.mp4"
    counter = 1
    while candidate.exists():
        candidate = output_dir / f"{sanitized_stem}_compressed_{counter}.mp4"
        counter += 1
    return candidate


def format_seconds(seconds: float) -> str:
    total_seconds = max(0, int(seconds))
    hours = total_seconds // 3600
    minutes = (total_seconds % 3600) // 60
    secs = total_seconds % 60
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def file_size_text(size_bytes: int) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.2f} {unit}"
        size /= 1024
    return f"{size:.2f} TB"


def compression_ratio_text(input_size: int, output_size: int) -> str:
    if input_size <= 0:
        return "未知"
    ratio = (1 - (output_size / input_size)) * 100
    return f"{ratio:.1f}%"
