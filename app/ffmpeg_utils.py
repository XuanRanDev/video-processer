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
    ffmpeg_name: str
    available: bool
    description: str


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


def default_encoder_options() -> list[EncoderOption]:
    return [
        EncoderOption("auto", "自动选择（推荐）", "auto", True, "自动优先使用 GPU，可用时回退 CPU"),
        EncoderOption("nvenc", "NVIDIA NVENC (h264_nvenc)", "h264_nvenc", False, "适用于 NVIDIA 显卡"),
        EncoderOption("amf", "AMD AMF (h264_amf)", "h264_amf", False, "适用于 AMD 显卡"),
        EncoderOption("qsv", "Intel QuickSync (h264_qsv)", "h264_qsv", False, "适用于 Intel 核显"),
        EncoderOption("cpu", "CPU (libx264)", "libx264", True, "通用兼容模式"),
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
        )
        output = f"{result.stdout}\n{result.stderr}"
    except (subprocess.SubprocessError, OSError):
        return options

    availability = {
        "nvenc": "h264_nvenc" in output,
        "amf": "h264_amf" in output,
        "qsv": "h264_qsv" in output,
        "cpu": "libx264" in output or True,
    }
    updated: list[EncoderOption] = []
    for option in options:
        if option.key in availability:
            updated.append(
                EncoderOption(
                    key=option.key,
                    label=option.label,
                    ffmpeg_name=option.ffmpeg_name,
                    available=availability[option.key],
                    description=option.description,
                )
            )
        else:
            updated.append(option)
    return updated


def resolve_encoder(selection_key: str, encoders: list[EncoderOption]) -> EncoderOption:
    encoder_map = {encoder.key: encoder for encoder in encoders}
    if selection_key == "auto":
        for key in ("nvenc", "amf", "qsv", "cpu"):
            option = encoder_map.get(key)
            if option and option.available:
                return option
        return encoder_map["cpu"]
    option = encoder_map.get(selection_key)
    if option and option.available:
        return option
    return encoder_map["cpu"]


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

