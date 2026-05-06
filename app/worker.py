from __future__ import annotations

import subprocess
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from app.ffmpeg_utils import (
    FFmpegEnvironment,
    build_output_path,
    codec_supported,
    compression_ratio_text,
    ensure_directory,
    file_size_text,
    format_seconds,
    parse_bitrate_to_bits,
    resolved_ffmpeg_encoder,
    resolve_encoder,
    windows_subprocess_kwargs,
)
from app.models import ProcessingOptions, ProcessingResult, VideoItem


class VideoProcessWorker(QThread):
    log_message = Signal(str)
    file_progress = Signal(int)
    overall_progress = Signal(int)
    current_file_changed = Signal(str)
    file_finished = Signal(object)
    all_finished = Signal(list)
    failed = Signal(str)
    stopped = Signal()

    def __init__(
        self,
        environment: FFmpegEnvironment,
        video_items: list[VideoItem],
        options: ProcessingOptions,
    ) -> None:
        super().__init__()
        self.environment = environment
        self.video_items = video_items
        self.options = options
        self._stop_requested = False
        self._process: subprocess.Popen[str] | None = None

    def stop(self) -> None:
        self._stop_requested = True
        if self._process and self._process.poll() is None:
            try:
                self._process.kill()
            except OSError:
                pass

    def run(self) -> None:
        if not self.environment.is_ready or not self.environment.ffmpeg_path:
            self.failed.emit("未检测到 FFmpeg/ffprobe，请将 ffmpeg.exe 和 ffprobe.exe 放到程序目录，或加入系统 PATH。")
            return

        results: list[ProcessingResult] = []
        ensure_directory(self.options.output_dir)

        try:
            parse_bitrate_to_bits(self.options.bitrate)
        except ValueError as error:
            self.failed.emit(str(error))
            return

        selected_encoder = resolve_encoder(self.options.encoder_key, self.environment.encoders, self.options.video_codec)
        if self.options.encoder_key != "cpu" and selected_encoder.key == "cpu":
            self.log_message.emit("未检测到可用硬件编码器，已自动切换为 CPU 编码。")
        if self.options.encoder_key != "auto":
            preferred = next((item for item in self.environment.encoders if item.key == self.options.encoder_key), None)
            if preferred and not codec_supported(preferred, self.options.video_codec == "h265"):
                codec_name = "H.265 / HEVC" if self.options.video_codec == "h265" else "H.264"
                self.log_message.emit(f"所选编码器不支持 {codec_name}，已自动切换为兼容编码器。")

        total_files = len(self.video_items)
        self.log_message.emit(f"任务开始，共 {total_files} 个视频待处理。")
        self.log_message.emit(f"当前视频编码：{'H.265 / HEVC' if self.options.video_codec == 'h265' else 'H.264'}")
        self.log_message.emit(f"当前编码器：{selected_encoder.label}")

        for index, item in enumerate(self.video_items, start=1):
            if self._stop_requested:
                self.stopped.emit()
                return

            self.current_file_changed.emit(item.name)
            self.file_progress.emit(0)
            self.overall_progress.emit(int(((index - 1) / total_files) * 100))
            self.log_message.emit(f"[{index}/{total_files}] 开始处理：{item.path}")
            start_time = time.perf_counter()

            output_path = build_output_path(self.options.output_dir, item.path)
            try:
                command = self._build_ffmpeg_command(item, output_path, selected_encoder)
                self.log_message.emit("FFmpeg 命令：")
                self.log_message.emit(" ".join(command))
                return_code = self._run_process(command, item.metadata.duration)
                elapsed = time.perf_counter() - start_time
                if self._stop_requested:
                    self.stopped.emit()
                    return

                if return_code != 0:
                    if output_path.exists():
                        output_path.unlink(missing_ok=True)
                    result = ProcessingResult(
                        input_path=item.path,
                        output_path=output_path,
                        success=False,
                        error_message=f"FFmpeg 返回非 0 状态码：{return_code}",
                        input_size=item.size_bytes,
                        elapsed_seconds=elapsed,
                    )
                    results.append(result)
                    self.file_finished.emit(result)
                    self.log_message.emit(f"处理失败：{item.name}，错误码 {return_code}")
                    continue

                output_size = output_path.stat().st_size if output_path.exists() else 0
                result = ProcessingResult(
                    input_path=item.path,
                    output_path=output_path,
                    success=True,
                    input_size=item.size_bytes,
                    output_size=output_size,
                    elapsed_seconds=elapsed,
                )
                results.append(result)
                self.file_finished.emit(result)
                self.file_progress.emit(100)
                self.overall_progress.emit(int((index / total_files) * 100))
                self.log_message.emit(
                    f"完成：{item.name} | 原大小 {file_size_text(item.size_bytes)} -> "
                    f"{file_size_text(output_size)} | 压缩率 {compression_ratio_text(item.size_bytes, output_size)} | "
                    f"耗时 {format_seconds(elapsed)}"
                )
            except Exception as error:  # noqa: BLE001
                elapsed = time.perf_counter() - start_time
                if output_path.exists():
                    output_path.unlink(missing_ok=True)
                result = ProcessingResult(
                    input_path=item.path,
                    output_path=output_path,
                    success=False,
                    error_message=str(error),
                    input_size=item.size_bytes,
                    elapsed_seconds=elapsed,
                )
                results.append(result)
                self.file_finished.emit(result)
                self.log_message.emit(f"处理异常：{item.name} | {error}")

        self.all_finished.emit(results)

    def _build_ffmpeg_command(self, item: VideoItem, output_path: Path, encoder) -> list[str]:
        bitrate = self.options.bitrate.strip().upper()
        command = [
            str(self.environment.ffmpeg_path),
            "-y",
            "-hide_banner",
            "-i",
            str(item.path),
        ]

        has_music = self.options.music_path is not None and self.options.music_path.exists()
        effective_audio_mode = self.options.audio_mode
        if effective_audio_mode in {"replace", "mix"} and not has_music:
            self.log_message.emit("未选择背景音乐，已自动切换为仅保留原声。")
            effective_audio_mode = "original"
        if effective_audio_mode == "mix" and not item.metadata.has_audio:
            self.log_message.emit("原视频无音轨，混合模式自动退化为仅使用背景音乐。")
            effective_audio_mode = "replace"

        if effective_audio_mode in {"replace", "mix"} and self.options.music_path:
            command.extend(["-stream_loop", "-1", "-i", str(self.options.music_path)])

        command.extend(self._video_codec_args(resolved_ffmpeg_encoder(encoder, self.options.video_codec), bitrate))
        command.extend(["-movflags", "+faststart", "-pix_fmt", "yuv420p"])
        if self.options.video_codec == "h264":
            command.extend(["-profile:v", "high"])

        audio_args = self._audio_args(effective_audio_mode)
        command.extend(audio_args)
        command.append(str(output_path))
        return command

    def _video_codec_args(self, encoder_name: str, bitrate: str) -> list[str]:
        if encoder_name == "h264_nvenc":
            return [
                "-c:v",
                "h264_nvenc",
                "-preset",
                "p5",
                "-rc",
                "vbr",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-bufsize",
                self._double_bitrate(bitrate),
            ]
        if encoder_name == "hevc_nvenc":
            return [
                "-c:v",
                "hevc_nvenc",
                "-preset",
                "p5",
                "-rc",
                "vbr",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-bufsize",
                self._double_bitrate(bitrate),
                "-tag:v",
                "hvc1",
            ]
        if encoder_name == "h264_amf":
            return [
                "-c:v",
                "h264_amf",
                "-usage",
                "transcoding",
                "-quality",
                "balanced",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
            ]
        if encoder_name == "hevc_amf":
            return [
                "-c:v",
                "hevc_amf",
                "-usage",
                "transcoding",
                "-quality",
                "balanced",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-tag:v",
                "hvc1",
            ]
        if encoder_name == "h264_qsv":
            return [
                "-c:v",
                "h264_qsv",
                "-preset",
                "medium",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-look_ahead",
                "0",
            ]
        if encoder_name == "hevc_qsv":
            return [
                "-c:v",
                "hevc_qsv",
                "-preset",
                "medium",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-look_ahead",
                "0",
                "-tag:v",
                "hvc1",
            ]
        if encoder_name == "libx265":
            return [
                "-c:v",
                "libx265",
                "-preset",
                "medium",
                "-b:v",
                bitrate,
                "-maxrate",
                bitrate,
                "-bufsize",
                self._double_bitrate(bitrate),
                "-tag:v",
                "hvc1",
            ]
        return [
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-b:v",
            bitrate,
            "-maxrate",
            bitrate,
            "-bufsize",
            self._double_bitrate(bitrate),
        ]

    def _audio_args(self, audio_mode: str) -> list[str]:
        if audio_mode == "original":
            return [
                "-map",
                "0:v:0",
                "-map",
                "0:a?",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
            ]
        if audio_mode == "replace":
            return [
                "-map",
                "0:v:0",
                "-map",
                "1:a:0",
                "-c:a",
                "aac",
                "-b:a",
                "192k",
                "-shortest",
            ]

        origin_level = max(0, min(100, self.options.original_volume)) / 100
        bgm_level = max(0, min(100, self.options.bgm_volume)) / 100
        filter_complex = (
            f"[0:a]volume={origin_level:.2f}[a0];"
            f"[1:a]volume={bgm_level:.2f}[a1];"
            "[a0][a1]amix=inputs=2:duration=first:dropout_transition=2[aout]"
        )
        return [
            "-filter_complex",
            filter_complex,
            "-map",
            "0:v:0",
            "-map",
            "[aout]",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-shortest",
        ]

    def _run_process(self, command: list[str], duration: float) -> int:
        self._process = subprocess.Popen(
            command,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="ignore",
            universal_newlines=True,
            **windows_subprocess_kwargs(),
        )

        assert self._process.stderr is not None
        for line in self._process.stderr:
            if self._stop_requested:
                break

            clean_line = line.strip()
            if not clean_line:
                continue
            self.log_message.emit(clean_line)

            if duration > 0:
                current_time = self._extract_progress_time(clean_line)
                if current_time is not None:
                    percent = min(100, int((current_time / duration) * 100))
                    self.file_progress.emit(percent)

        return_code = self._process.wait()
        self._process = None
        return return_code

    @staticmethod
    def _extract_progress_time(line: str) -> float | None:
        marker = "time="
        if marker not in line:
            return None
        fragment = line.split(marker, maxsplit=1)[1].split(" ", maxsplit=1)[0]
        parts = fragment.split(":")
        if len(parts) != 3:
            return None
        try:
            hours = float(parts[0])
            minutes = float(parts[1])
            seconds = float(parts[2])
        except ValueError:
            return None
        return hours * 3600 + minutes * 60 + seconds

    @staticmethod
    def _double_bitrate(bitrate: str) -> str:
        number = float(bitrate[:-1])
        unit = bitrate[-1]
        doubled = number * 2
        if doubled.is_integer():
            return f"{int(doubled)}{unit}"
        return f"{doubled:.1f}{unit}"
