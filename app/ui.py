from __future__ import annotations

import os
import subprocess
from pathlib import Path

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent, QFont, QPixmap, QTextCursor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QProgressBar,
    QRadioButton,
    QSizePolicy,
    QSlider,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.config import APP_NAME, ConfigManager, get_app_base_dir, get_default_output_dir
from app.ffmpeg_utils import (
    FFmpegEnvironment,
    ensure_directory,
    file_size_text,
    is_music_file,
    is_video_file,
    probe_ffmpeg_environment,
    probe_video_metadata,
    windows_subprocess_kwargs,
)
from app.models import ProcessingOptions, ProcessingResult, VideoItem, VideoMetadata
from app.worker import VideoProcessWorker


QUALITY_PRESETS = {
    "高质量（较大）": "12M",
    "标准压缩（推荐）": "8M",
    "强力压缩（较小）": "4M",
}

CODEC_OPTIONS = {
    "H.264（兼容性更好）": "h264",
    "H.265 / HEVC（体积更小）": "h265",
}


class DragDropTableWidget(QTableWidget):
    files_dropped = Signal(list)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DropOnly)

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event) -> None:  # type: ignore[override]
        urls = event.mimeData().urls()
        paths = [url.toLocalFile() for url in urls if url.isLocalFile()]
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
        else:
            super().dropEvent(event)


class PreviewWorker(QThread):
    preview_ready = Signal(str, str)
    preview_failed = Signal(str)

    def __init__(self, ffmpeg_path: Path, video_path: Path, preview_path: Path) -> None:
        super().__init__()
        self.ffmpeg_path = ffmpeg_path
        self.video_path = video_path
        self.preview_path = preview_path

    def run(self) -> None:
        try:
            self.preview_path.parent.mkdir(parents=True, exist_ok=True)
            command = [
                str(self.ffmpeg_path),
                "-y",
                "-hide_banner",
                "-ss",
                "00:00:01",
                "-i",
                str(self.video_path),
                "-frames:v",
                "1",
                "-vf",
                "scale=480:-1",
                str(self.preview_path),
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
            if result.returncode != 0 or not self.preview_path.exists():
                raise RuntimeError(result.stderr.strip() or "封面提取失败。")
            self.preview_ready.emit(str(self.video_path), str(self.preview_path))
        except Exception as error:  # noqa: BLE001
            self.preview_failed.emit(str(error))


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.config_manager = ConfigManager()
        self.config = self.config_manager.load()
        self.environment: FFmpegEnvironment = probe_ffmpeg_environment()
        self.video_items: list[VideoItem] = []
        self.worker: VideoProcessWorker | None = None
        self.preview_worker: PreviewWorker | None = None
        self.preview_cache: dict[str, str] = {}

        self.setWindowTitle(APP_NAME)
        self.resize(self.config.window_width, self.config.window_height)
        self.setMinimumSize(1220, 760)

        self._build_ui()
        self._apply_theme()
        self._restore_config_to_ui()
        self._populate_encoder_options()
        self._bind_events()
        self._log_environment_summary()

    def _build_ui(self) -> None:
        central = QWidget()
        root_layout = QVBoxLayout(central)
        root_layout.setContentsMargins(18, 18, 18, 18)
        root_layout.setSpacing(14)

        title_layout = QHBoxLayout()
        title_layout.setSpacing(12)
        title_label = QLabel(APP_NAME)
        title_font = QFont("Microsoft YaHei UI", 20, QFont.Weight.Bold)
        title_label.setFont(title_font)
        title_subtitle = QLabel("针对无人机 / Insta360 大体积视频的批量压缩、配乐与混音工具")
        title_subtitle.setObjectName("subtitleLabel")
        title_layout.addWidget(title_label)
        title_layout.addWidget(title_subtitle, 1)
        root_layout.addLayout(title_layout)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)

        left_panel = QWidget()
        left_layout = QVBoxLayout(left_panel)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(12)

        left_layout.addWidget(self._build_video_group())
        left_layout.addWidget(self._build_settings_group())
        left_layout.addWidget(self._build_output_group())
        left_layout.addWidget(self._build_execute_group())

        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(12)
        right_layout.addWidget(self._build_preview_group())
        right_layout.addWidget(self._build_log_group(), 1)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setSizes([760, 520])

        root_layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

    def _build_video_group(self) -> QGroupBox:
        group = QGroupBox("一、视频文件区域")
        layout = QVBoxLayout(group)
        layout.setSpacing(10)

        button_row = QHBoxLayout()
        self.select_videos_button = QPushButton("选择视频文件")
        self.clear_videos_button = QPushButton("清空列表")
        self.video_summary_label = QLabel("当前未选择视频，可拖拽文件到下方列表。")
        self.video_summary_label.setObjectName("hintLabel")
        button_row.addWidget(self.select_videos_button)
        button_row.addWidget(self.clear_videos_button)
        button_row.addWidget(self.video_summary_label, 1)
        layout.addLayout(button_row)

        self.video_table = DragDropTableWidget()
        self.video_table.setColumnCount(5)
        self.video_table.setHorizontalHeaderLabels(["文件名", "文件大小", "分辨率", "时长", "完整路径"])
        self.video_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.video_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.video_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.video_table.setAlternatingRowColors(True)
        self.video_table.verticalHeader().setVisible(False)
        header = self.video_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.video_table)
        return group

    def _build_settings_group(self) -> QGroupBox:
        group = QGroupBox("二、压缩与音频设置")
        layout = QGridLayout(group)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)

        quality_label = QLabel("压缩质量")
        self.quality_combo = QComboBox()
        self.quality_combo.addItems(list(QUALITY_PRESETS.keys()) + ["自定义码率（高级）"])

        codec_label = QLabel("视频编码")
        self.codec_combo = QComboBox()
        for label, value in CODEC_OPTIONS.items():
            self.codec_combo.addItem(label, value)

        self.custom_bitrate_label = QLabel("目标码率")
        self.custom_bitrate_edit = QLineEdit()
        self.custom_bitrate_edit.setPlaceholderText("例如：4M / 8M / 1200K")

        encoder_label = QLabel("编码器选择")
        self.encoder_combo = QComboBox()

        music_label = QLabel("背景音乐")
        self.music_path_label = QLabel("未选择背景音乐文件")
        self.music_path_label.setObjectName("valueLabel")
        self.select_music_button = QPushButton("选择背景音乐")
        self.clear_music_button = QPushButton("清除音乐")

        audio_mode_label = QLabel("音频模式")
        self.original_audio_radio = QRadioButton("仅保留原声")
        self.replace_audio_radio = QRadioButton("完全替换为背景音乐")
        self.mix_audio_radio = QRadioButton("原声 + 背景音乐混合（推荐）")
        self.audio_mode_group = QButtonGroup(self)
        self.audio_mode_group.addButton(self.original_audio_radio)
        self.audio_mode_group.addButton(self.replace_audio_radio)
        self.audio_mode_group.addButton(self.mix_audio_radio)

        self.bgm_volume_label = QLabel("背景音乐音量：30%")
        self.bgm_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.bgm_volume_slider.setRange(0, 100)
        self.bgm_volume_slider.setValue(30)

        self.original_volume_label = QLabel("原声音量：70%")
        self.original_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.original_volume_slider.setRange(0, 100)
        self.original_volume_slider.setValue(70)

        layout.addWidget(quality_label, 0, 0)
        layout.addWidget(self.quality_combo, 0, 1)
        layout.addWidget(codec_label, 0, 2)
        layout.addWidget(self.codec_combo, 0, 3)

        layout.addWidget(self.custom_bitrate_label, 1, 0)
        layout.addWidget(self.custom_bitrate_edit, 1, 1)
        layout.addWidget(encoder_label, 1, 2)
        layout.addWidget(self.encoder_combo, 1, 3)

        layout.addWidget(music_label, 2, 0)
        layout.addWidget(self.music_path_label, 2, 1, 1, 2)
        music_buttons = QHBoxLayout()
        music_buttons.addWidget(self.select_music_button)
        music_buttons.addWidget(self.clear_music_button)
        music_buttons.addStretch(1)
        layout.addLayout(music_buttons, 2, 3)

        audio_mode_row = QHBoxLayout()
        audio_mode_row.addWidget(self.original_audio_radio)
        audio_mode_row.addWidget(self.replace_audio_radio)
        audio_mode_row.addWidget(self.mix_audio_radio)
        audio_mode_row.addStretch(1)
        layout.addWidget(audio_mode_label, 3, 0)
        layout.addLayout(audio_mode_row, 3, 1, 1, 3)

        self.mix_controls_frame = QFrame()
        mix_layout = QGridLayout(self.mix_controls_frame)
        mix_layout.setContentsMargins(0, 0, 0, 0)
        mix_layout.setHorizontalSpacing(12)
        mix_layout.setVerticalSpacing(8)
        mix_layout.addWidget(self.bgm_volume_label, 0, 0)
        mix_layout.addWidget(self.bgm_volume_slider, 0, 1)
        mix_layout.addWidget(self.original_volume_label, 1, 0)
        mix_layout.addWidget(self.original_volume_slider, 1, 1)
        layout.addWidget(self.mix_controls_frame, 4, 1, 1, 3)
        return group

    def _build_output_group(self) -> QGroupBox:
        group = QGroupBox("六、输出目录设置")
        layout = QGridLayout(group)
        layout.setHorizontalSpacing(12)
        layout.setVerticalSpacing(10)

        output_label = QLabel("当前默认输出目录")
        self.output_dir_label = QLabel("")
        self.output_dir_label.setWordWrap(True)
        self.output_dir_label.setObjectName("valueLabel")

        self.choose_output_button = QPushButton("选择输出目录")
        self.reset_output_button = QPushButton("恢复默认目录")

        layout.addWidget(output_label, 0, 0)
        layout.addWidget(self.output_dir_label, 0, 1, 1, 3)
        layout.addWidget(self.choose_output_button, 1, 2)
        layout.addWidget(self.reset_output_button, 1, 3)
        return group

    def _build_execute_group(self) -> QGroupBox:
        group = QGroupBox("七、执行区域")
        layout = QVBoxLayout(group)
        layout.setSpacing(10)

        button_row = QHBoxLayout()
        self.start_button = QPushButton("开始处理")
        self.stop_button = QPushButton("停止任务")
        self.open_output_button = QPushButton("打开输出目录")
        self.stop_button.setEnabled(False)
        button_row.addWidget(self.start_button)
        button_row.addWidget(self.stop_button)
        button_row.addWidget(self.open_output_button)
        button_row.addStretch(1)
        layout.addLayout(button_row)

        self.current_file_label = QLabel("当前处理文件：空闲")
        self.current_file_label.setObjectName("hintLabel")
        layout.addWidget(self.current_file_label)

        self.file_progress_bar = QProgressBar()
        self.file_progress_bar.setFormat("当前文件进度：%p%")
        self.file_progress_bar.setValue(0)
        self.overall_progress_bar = QProgressBar()
        self.overall_progress_bar.setFormat("总进度：%p%")
        self.overall_progress_bar.setValue(0)
        layout.addWidget(self.file_progress_bar)
        layout.addWidget(self.overall_progress_bar)
        return group

    def _build_preview_group(self) -> QGroupBox:
        group = QGroupBox("高级信息与封面预览")
        layout = QVBoxLayout(group)
        layout.setSpacing(10)

        self.preview_label = QLabel("未选择视频")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setMinimumHeight(260)
        self.preview_label.setObjectName("previewLabel")
        self.preview_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        layout.addWidget(self.preview_label)

        self.preview_info_label = QLabel("压缩前后体积对比、时长和预计信息会显示在日志区域。")
        self.preview_info_label.setWordWrap(True)
        self.preview_info_label.setObjectName("hintLabel")
        layout.addWidget(self.preview_info_label)
        return group

    def _build_log_group(self) -> QGroupBox:
        group = QGroupBox("八、日志区域")
        layout = QVBoxLayout(group)
        layout.setSpacing(10)

        self.log_edit = QTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setPlaceholderText("FFmpeg 执行日志、编码器状态和处理结果将实时显示在这里。")
        layout.addWidget(self.log_edit, 1)
        return group

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QWidget {
                background: #f3f6fb;
                color: #17324d;
                font-family: "Microsoft YaHei UI";
                font-size: 13px;
            }
            QMainWindow, QSplitter, QFrame {
                background: #eef3f9;
            }
            QGroupBox {
                border: 1px solid #d5dfec;
                border-radius: 16px;
                margin-top: 14px;
                padding: 14px;
                background: #ffffff;
                font-weight: 700;
            }
            QGroupBox::title {
                subcontrol-origin: margin;
                left: 16px;
                top: 6px;
                padding: 0 6px;
                color: #2a6fd6;
            }
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #3e8cff, stop:1 #2f6fe4);
                border: none;
                border-radius: 10px;
                padding: 9px 16px;
                min-height: 18px;
                color: #ffffff;
                font-weight: 700;
            }
            QPushButton:hover {
                background: #4d99ff;
            }
            QPushButton:disabled {
                background: #cfd9e6;
                color: #7f92a8;
            }
            QLineEdit, QComboBox, QTextEdit, QTableWidget {
                border: 1px solid #cfd9e6;
                border-radius: 10px;
                background: #fbfdff;
                selection-background-color: #2c89ff;
                selection-color: white;
                padding: 6px 8px;
            }
            QHeaderView::section {
                background: #edf4fc;
                color: #2d4c6e;
                border: none;
                padding: 8px;
                font-weight: 700;
            }
            QTableWidget {
                gridline-color: #dde5f0;
                alternate-background-color: #f7faff;
            }
            QProgressBar {
                border: 1px solid #ccd8e6;
                border-radius: 8px;
                background: #f4f8fc;
                text-align: center;
                min-height: 18px;
                color: #17324d;
            }
            QProgressBar::chunk {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #1cc8c1, stop:1 #2f7dff);
                border-radius: 7px;
            }
            QSlider::groove:horizontal {
                height: 8px;
                background: #dbe5f0;
                border-radius: 4px;
            }
            QSlider::handle:horizontal {
                background: #56a7ff;
                width: 18px;
                margin: -5px 0;
                border-radius: 9px;
            }
            QLabel#subtitleLabel {
                color: #607a96;
                font-size: 13px;
            }
            QLabel#hintLabel {
                color: #6a829a;
            }
            QLabel#valueLabel {
                color: #17324d;
                background: #fbfdff;
                border: 1px solid #cfd9e6;
                border-radius: 10px;
                padding: 8px 10px;
            }
            QLabel#previewLabel {
                background: #f8fbff;
                border: 1px dashed #c8d6e6;
                border-radius: 14px;
                color: #7e93ab;
            }
            """
        )

    def _bind_events(self) -> None:
        self.select_videos_button.clicked.connect(self.select_videos)
        self.clear_videos_button.clicked.connect(self.clear_videos)
        self.video_table.files_dropped.connect(self.add_video_files)
        self.video_table.itemSelectionChanged.connect(self.update_preview_for_selection)
        self.quality_combo.currentTextChanged.connect(self.on_quality_mode_changed)
        self.codec_combo.currentIndexChanged.connect(lambda _: self.save_config())
        self.encoder_combo.currentIndexChanged.connect(lambda _: self.save_config())
        self.select_music_button.clicked.connect(self.select_music)
        self.clear_music_button.clicked.connect(self.clear_music)
        self.choose_output_button.clicked.connect(self.choose_output_directory)
        self.reset_output_button.clicked.connect(self.reset_output_directory)
        self.start_button.clicked.connect(self.start_processing)
        self.stop_button.clicked.connect(self.stop_processing)
        self.open_output_button.clicked.connect(self.open_output_directory)
        self.bgm_volume_slider.valueChanged.connect(self.on_bgm_volume_changed)
        self.original_volume_slider.valueChanged.connect(self.on_original_volume_changed)
        self.custom_bitrate_edit.textChanged.connect(lambda _: self.save_config())
        self.original_audio_radio.toggled.connect(self.on_audio_mode_changed)
        self.replace_audio_radio.toggled.connect(self.on_audio_mode_changed)
        self.mix_audio_radio.toggled.connect(self.on_audio_mode_changed)

    def _restore_config_to_ui(self) -> None:
        self.output_dir_label.setText(self.config.output_dir)
        self.quality_combo.setCurrentText(self.config.quality_mode)
        codec_index = self.codec_combo.findData(self.config.video_codec)
        self.codec_combo.setCurrentIndex(0 if codec_index < 0 else codec_index)
        self.custom_bitrate_edit.setText(self.config.custom_bitrate)
        self.music_path_label.setText(self.config.music_path or "未选择背景音乐文件")
        self.bgm_volume_slider.setValue(self.config.bgm_volume)
        self.original_volume_slider.setValue(self.config.original_volume)

        if self.config.audio_mode == "original":
            self.original_audio_radio.setChecked(True)
        elif self.config.audio_mode == "replace":
            self.replace_audio_radio.setChecked(True)
        else:
            self.mix_audio_radio.setChecked(True)

        self.on_quality_mode_changed(self.quality_combo.currentText())
        self.on_audio_mode_changed()

    def _populate_encoder_options(self) -> None:
        self.encoder_combo.clear()
        selected_index = 0
        for index, encoder in enumerate(self.environment.encoders):
            label = encoder.label
            if encoder.key not in {"auto", "cpu"}:
                if encoder.h264_available and encoder.h265_available:
                    label += "（支持 H.264/H.265）"
                elif encoder.h264_available:
                    label += "（仅 H.264）"
                elif encoder.h265_available:
                    label += "（仅 H.265）"
                else:
                    label += "（未检测到）"
            self.encoder_combo.addItem(label, encoder.key)
            if encoder.key == self.config.preferred_encoder:
                selected_index = index
        self.encoder_combo.setCurrentIndex(selected_index)

    def _log_environment_summary(self) -> None:
        self.append_log("应用已启动。")
        if self.environment.ffmpeg_path:
            self.append_log(f"FFmpeg 路径：{self.environment.ffmpeg_path}")
        else:
            self.append_log("未检测到 ffmpeg.exe。请放到程序目录、ffmpeg/bin 目录，或加入系统 PATH。")

        if self.environment.ffprobe_path:
            self.append_log(f"FFprobe 路径：{self.environment.ffprobe_path}")
        else:
            self.append_log("未检测到 ffprobe.exe，视频分辨率和时长读取会受影响。")

        available_labels = [
            f"{encoder.label}[H264={'Y' if encoder.h264_available else 'N'},H265={'Y' if encoder.h265_available else 'N'}]"
            for encoder in self.environment.encoders
            if encoder.available
        ]
        self.append_log("可用编码器：" + "，".join(available_labels))

    def select_videos(self) -> None:
        start_dir = self.config.last_video_dir or str(get_app_base_dir())
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择视频文件",
            start_dir,
            "视频文件 (*.mp4 *.mov *.mkv *.avi *.flv *.wmv *.m4v *.ts *.webm)",
        )
        if paths:
            self.config.last_video_dir = str(Path(paths[0]).resolve().parent)
            self.add_video_files(paths)

    def add_video_files(self, paths: list[str]) -> None:
        known_paths = {str(item.path).lower() for item in self.video_items}
        added_count = 0
        skipped_files: list[str] = []

        for raw_path in paths:
            path = Path(raw_path)
            if not path.exists() or not path.is_file():
                skipped_files.append(f"{raw_path}（文件不存在）")
                continue
            if not is_video_file(path):
                skipped_files.append(f"{path.name}（不是支持的视频格式）")
                continue
            normalized = str(path.resolve()).lower()
            if normalized in known_paths:
                skipped_files.append(f"{path.name}（已在列表中）")
                continue

            metadata = None
            size_bytes = path.stat().st_size
            try:
                if self.environment.ffprobe_path:
                    metadata = probe_video_metadata(self.environment.ffprobe_path, path)
            except Exception as error:  # noqa: BLE001
                self.append_log(f"读取媒体信息失败：{path.name} | {error}")
            item = VideoItem(path=path.resolve(), size_bytes=size_bytes, metadata=metadata or VideoMetadata())
            self.video_items.append(item)
            known_paths.add(normalized)
            added_count += 1

        if added_count:
            self._refresh_video_table()
            self.append_log(f"已导入 {added_count} 个视频文件。")
            self.save_config()
        if skipped_files:
            self.append_log("以下文件未导入：" + "；".join(skipped_files))

    def clear_videos(self) -> None:
        if self.worker and self.worker.isRunning():
            QMessageBox.warning(self, "任务进行中", "当前有处理任务正在运行，不能清空列表。")
            return
        self.video_items.clear()
        self.video_table.setRowCount(0)
        self.preview_label.setText("未选择视频")
        self.preview_label.setPixmap(QPixmap())
        self.preview_info_label.setText("压缩前后体积对比、时长和预计信息会显示在日志区域。")
        self.current_file_label.setText("当前处理文件：空闲")
        self.video_summary_label.setText("当前未选择视频，可拖拽文件到下方列表。")
        self.append_log("视频列表已清空。")

    def _refresh_video_table(self) -> None:
        self.video_table.setRowCount(len(self.video_items))
        total_size = 0
        for row, item in enumerate(self.video_items):
            total_size += item.size_bytes
            values = [
                item.name,
                item.size_text,
                item.metadata.resolution_text,
                item.metadata.duration_text,
                str(item.path),
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                if column != 0:
                    cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.video_table.setItem(row, column, cell)
        self.video_summary_label.setText(
            f"已选择 {len(self.video_items)} 个视频，总大小 {file_size_text(total_size)}。支持批量处理。"
        )
        if self.video_items and self.video_table.currentRow() < 0:
            self.video_table.selectRow(0)

    def update_preview_for_selection(self) -> None:
        row = self.video_table.currentRow()
        if row < 0 or row >= len(self.video_items):
            return

        item = self.video_items[row]
        self.preview_info_label.setText(
            f"文件：{item.name}\n"
            f"大小：{item.size_text}\n"
            f"分辨率：{item.metadata.resolution_text}\n"
            f"时长：{item.metadata.duration_text}\n"
            f"音轨：{'有' if item.metadata.has_audio else '无'}"
        )

        cached_preview = self.preview_cache.get(str(item.path))
        if cached_preview and Path(cached_preview).exists():
            self._set_preview_pixmap(cached_preview)
            return

        if not self.environment.ffmpeg_path:
            self.preview_label.setText("未检测到 FFmpeg，无法生成封面预览。")
            return

        preview_dir = get_app_base_dir() / "temp_previews"
        preview_path = preview_dir / f"{item.path.stem}_preview.png"
        self.preview_label.setText("正在生成封面预览...")
        if self.preview_worker and self.preview_worker.isRunning():
            self.preview_worker.quit()
            self.preview_worker.wait(1000)
        self.preview_worker = PreviewWorker(self.environment.ffmpeg_path, item.path, preview_path)
        self.preview_worker.preview_ready.connect(self.on_preview_ready)
        self.preview_worker.preview_failed.connect(self.on_preview_failed)
        self.preview_worker.start()

    def on_preview_ready(self, video_path: str, preview_path: str) -> None:
        self.preview_cache[video_path] = preview_path
        current_row = self.video_table.currentRow()
        if current_row >= 0 and current_row < len(self.video_items):
            current_path = str(self.video_items[current_row].path)
            if current_path == video_path:
                self._set_preview_pixmap(preview_path)

    def on_preview_failed(self, message: str) -> None:
        self.preview_label.setText(f"封面预览生成失败：{message}")

    def _set_preview_pixmap(self, preview_path: str) -> None:
        pixmap = QPixmap(preview_path)
        if pixmap.isNull():
            self.preview_label.setText("封面预览加载失败。")
            return
        self.preview_label.setText("")
        scaled = pixmap.scaled(
            self.preview_label.size(),
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self.preview_label.pixmap() and not self.preview_label.pixmap().isNull():
            row = self.video_table.currentRow()
            if row >= 0 and row < len(self.video_items):
                cached = self.preview_cache.get(str(self.video_items[row].path))
                if cached and Path(cached).exists():
                    self._set_preview_pixmap(cached)

    def on_quality_mode_changed(self, value: str) -> None:
        is_custom = value == "自定义码率（高级）"
        self.custom_bitrate_label.setVisible(is_custom)
        self.custom_bitrate_edit.setVisible(is_custom)
        self.save_config()

    def select_music(self) -> None:
        start_dir = self.config.last_music_dir or str(get_app_base_dir())
        path, _ = QFileDialog.getOpenFileName(
            self,
            "选择背景音乐文件",
            start_dir,
            "音频文件 (*.mp3 *.wav *.flac *.aac *.m4a *.ogg)",
        )
        if path:
            self.config.last_music_dir = str(Path(path).resolve().parent)
            self.music_path_label.setText(str(Path(path).resolve()))
            self.append_log(f"已选择背景音乐：{path}")
            self.save_config()

    def clear_music(self) -> None:
        self.music_path_label.setText("未选择背景音乐文件")
        self.append_log("背景音乐已清除。")
        self.save_config()

    def on_audio_mode_changed(self) -> None:
        show_mix_controls = self.mix_audio_radio.isChecked()
        self.mix_controls_frame.setVisible(show_mix_controls)
        self.save_config()

    def on_bgm_volume_changed(self, value: int) -> None:
        self.bgm_volume_label.setText(f"背景音乐音量：{value}%")
        self.save_config()

    def on_original_volume_changed(self, value: int) -> None:
        self.original_volume_label.setText(f"原声音量：{value}%")
        self.save_config()

    def choose_output_directory(self) -> None:
        selected = QFileDialog.getExistingDirectory(
            self,
            "选择输出目录",
            self.config.output_dir or str(get_default_output_dir()),
        )
        if selected:
            ensure_directory(Path(selected))
            self.output_dir_label.setText(str(Path(selected).resolve()))
            self.append_log(f"输出目录已更新：{selected}")
            self.save_config()

    def reset_output_directory(self) -> None:
        default_dir = ensure_directory(get_default_output_dir())
        self.output_dir_label.setText(str(default_dir))
        self.append_log(f"输出目录已恢复为默认值：{default_dir}")
        self.save_config()

    def open_output_directory(self) -> None:
        output_dir = Path(self.output_dir_label.text())
        ensure_directory(output_dir)
        try:
            os.startfile(str(output_dir))  # type: ignore[attr-defined]
        except OSError as error:
            QMessageBox.critical(self, "打开目录失败", str(error))

    def start_processing(self) -> None:
        if self.worker and self.worker.isRunning():
            QMessageBox.information(self, "任务进行中", "已有任务正在执行。")
            return
        if not self.video_items:
            QMessageBox.warning(self, "未选择视频", "请至少选择一个待处理视频。")
            return
        if not self.environment.is_ready:
            QMessageBox.critical(self, "FFmpeg 不可用", "未检测到 FFmpeg/ffprobe，请先安装或放入程序目录。")
            return

        audio_mode = self._current_audio_mode()
        music_path = None
        if self.music_path_label.text() != "未选择背景音乐文件":
            music_path = Path(self.music_path_label.text())

        if audio_mode in {"replace", "mix"}:
            if music_path is None or not music_path.exists() or not is_music_file(music_path):
                QMessageBox.warning(self, "缺少背景音乐", "当前音频模式需要选择一个有效的背景音乐文件。")
                return

        bitrate = self.custom_bitrate_edit.text().strip() if self.quality_combo.currentText() == "自定义码率（高级）" else QUALITY_PRESETS[self.quality_combo.currentText()]
        if not bitrate:
            QMessageBox.warning(self, "码率为空", "请输入目标码率，例如 4M 或 8M。")
            return

        output_dir = ensure_directory(Path(self.output_dir_label.text()))
        options = ProcessingOptions(
            quality_mode=self.quality_combo.currentText(),
            bitrate=bitrate,
            video_codec=self.codec_combo.currentData(),
            encoder_key=self.encoder_combo.currentData(),
            output_dir=output_dir,
            music_path=music_path,
            audio_mode=audio_mode,
            bgm_volume=self.bgm_volume_slider.value(),
            original_volume=self.original_volume_slider.value(),
        )
        self.save_config()

        self.worker = VideoProcessWorker(self.environment, self.video_items, options)
        self.worker.log_message.connect(self.append_log)
        self.worker.file_progress.connect(self.file_progress_bar.setValue)
        self.worker.overall_progress.connect(self.overall_progress_bar.setValue)
        self.worker.current_file_changed.connect(self.on_current_file_changed)
        self.worker.file_finished.connect(self.on_file_finished)
        self.worker.all_finished.connect(self.on_all_finished)
        self.worker.failed.connect(self.on_worker_failed)
        self.worker.stopped.connect(self.on_worker_stopped)

        self.start_button.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.file_progress_bar.setValue(0)
        self.overall_progress_bar.setValue(0)
        self.append_log("=" * 72)
        self.worker.start()

    def stop_processing(self) -> None:
        if self.worker and self.worker.isRunning():
            self.append_log("正在请求停止任务...")
            self.worker.stop()
            self.stop_button.setEnabled(False)

    def on_current_file_changed(self, filename: str) -> None:
        self.current_file_label.setText(f"当前处理文件：{filename}")

    def on_file_finished(self, result: ProcessingResult) -> None:
        if not result.success:
            self.append_log(f"失败：{result.input_path.name} | {result.error_message}")

    def on_all_finished(self, results: list[ProcessingResult]) -> None:
        self._reset_worker_state()
        success_count = len([result for result in results if result.success])
        failed_count = len(results) - success_count
        input_total = sum(result.input_size for result in results)
        output_total = sum(result.output_size for result in results if result.success)
        summary = (
            f"任务完成。\n成功：{success_count}\n失败：{failed_count}\n"
            f"处理前总大小：{file_size_text(input_total)}\n"
            f"处理后总大小：{file_size_text(output_total)}"
        )
        self.append_log(summary.replace("\n", " | "))
        QMessageBox.information(self, "处理完成", summary)

    def on_worker_failed(self, message: str) -> None:
        self._reset_worker_state()
        self.append_log(f"任务未启动：{message}")
        QMessageBox.critical(self, "任务启动失败", message)

    def on_worker_stopped(self) -> None:
        self._reset_worker_state()
        self.append_log("任务已停止。")
        QMessageBox.information(self, "任务已停止", "后台处理任务已停止。")

    def _reset_worker_state(self) -> None:
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.current_file_label.setText("当前处理文件：空闲")
        self.worker = None

    def _current_audio_mode(self) -> str:
        if self.original_audio_radio.isChecked():
            return "original"
        if self.replace_audio_radio.isChecked():
            return "replace"
        return "mix"

    def append_log(self, message: str) -> None:
        self.log_edit.append(message)
        cursor = self.log_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        self.log_edit.setTextCursor(cursor)
        self.log_edit.ensureCursorVisible()

    def save_config(self) -> None:
        self.config.output_dir = self.output_dir_label.text() or str(get_default_output_dir())
        self.config.quality_mode = self.quality_combo.currentText()
        self.config.custom_bitrate = self.custom_bitrate_edit.text().strip() or "8M"
        self.config.video_codec = self.codec_combo.currentData() or "h264"
        self.config.preferred_encoder = self.encoder_combo.currentData() or "auto"
        self.config.music_path = "" if self.music_path_label.text() == "未选择背景音乐文件" else self.music_path_label.text()
        self.config.audio_mode = self._current_audio_mode()
        self.config.bgm_volume = self.bgm_volume_slider.value()
        self.config.original_volume = self.original_volume_slider.value()
        self.config.window_width = self.width()
        self.config.window_height = self.height()
        self.config_manager.save(self.config)

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.worker and self.worker.isRunning():
            answer = QMessageBox.question(
                self,
                "确认退出",
                "当前有任务正在执行，确定要停止并退出吗？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.worker.stop()
            self.worker.wait(3000)
        self.save_config()
        super().closeEvent(event)
