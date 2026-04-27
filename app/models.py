from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class VideoMetadata:
    width: int = 0
    height: int = 0
    duration: float = 0.0
    has_audio: bool = False
    video_codec: str = ""
    audio_codec: str = ""

    @property
    def resolution_text(self) -> str:
        if self.width and self.height:
            return f"{self.width}x{self.height}"
        return "未知"

    @property
    def duration_text(self) -> str:
        total_seconds = max(0, int(self.duration))
        hours = total_seconds // 3600
        minutes = (total_seconds % 3600) // 60
        seconds = total_seconds % 60
        if hours:
            return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
        return f"{minutes:02d}:{seconds:02d}"


@dataclass
class VideoItem:
    path: Path
    size_bytes: int
    metadata: VideoMetadata = field(default_factory=VideoMetadata)

    @property
    def name(self) -> str:
        return self.path.name

    @property
    def size_text(self) -> str:
        size = float(self.size_bytes)
        units = ["B", "KB", "MB", "GB", "TB"]
        for unit in units:
            if size < 1024 or unit == units[-1]:
                return f"{size:.2f} {unit}"
            size /= 1024
        return f"{size:.2f} TB"


@dataclass
class ProcessingOptions:
    quality_mode: str
    bitrate: str
    video_codec: str
    encoder_key: str
    output_dir: Path
    music_path: Path | None
    audio_mode: str
    bgm_volume: int
    original_volume: int


@dataclass
class ProcessingResult:
    input_path: Path
    output_path: Path
    success: bool
    error_message: str = ""
    input_size: int = 0
    output_size: int = 0
    elapsed_seconds: float = 0.0
