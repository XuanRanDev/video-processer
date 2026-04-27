from __future__ import annotations

import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


APP_NAME = "视频压缩与配乐助手"
DEFAULT_OUTPUT_FOLDER_NAME = "output"
CONFIG_FILE_NAME = "config.json"


def get_app_base_dir() -> Path:
    """返回应用根目录，兼容源码运行和 PyInstaller 打包场景。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_default_output_dir() -> Path:
    return get_app_base_dir() / DEFAULT_OUTPUT_FOLDER_NAME


def get_config_path() -> Path:
    return get_app_base_dir() / CONFIG_FILE_NAME


@dataclass
class AppConfig:
    output_dir: str
    quality_mode: str = "标准压缩（推荐）"
    custom_bitrate: str = "8M"
    video_codec: str = "h264"
    preferred_encoder: str = "auto"
    music_path: str = ""
    audio_mode: str = "mix"
    bgm_volume: int = 30
    original_volume: int = 70
    last_video_dir: str = ""
    last_music_dir: str = ""
    window_width: int = 1380
    window_height: int = 920

    @classmethod
    def default(cls) -> "AppConfig":
        return cls(output_dir=str(get_default_output_dir()))


class ConfigManager:
    def __init__(self, config_path: Path | None = None) -> None:
        self.config_path = config_path or get_config_path()
        self.config_path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> AppConfig:
        if not self.config_path.exists():
            config = AppConfig.default()
            self.save(config)
            return config

        try:
            with self.config_path.open("r", encoding="utf-8") as file:
                payload = json.load(file)
            config = AppConfig.default()
            for key, value in payload.items():
                if hasattr(config, key):
                    setattr(config, key, value)
            return config
        except (OSError, json.JSONDecodeError):
            config = AppConfig.default()
            self.save(config)
            return config

    def save(self, config: AppConfig) -> None:
        output_dir = Path(config.output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        with self.config_path.open("w", encoding="utf-8") as file:
            json.dump(asdict(config), file, ensure_ascii=False, indent=2)
