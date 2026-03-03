from __future__ import annotations

import argparse
import json
import locale
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import List

import numpy as np


DEFAULT_ROOT_DIR = Path(r"E:\直播质检报告")
DEFAULT_TASKS_PER_SLOT = 2
DEFAULT_SLOT_MINUTES = 30
DEFAULT_CLIP_SECONDS = 180

TASKS_PER_SLOT = DEFAULT_TASKS_PER_SLOT
SLOT_MINUTES = DEFAULT_SLOT_MINUTES
CLIP_SECONDS = DEFAULT_CLIP_SECONDS
ROOM_NAME = ""
FILE_NAME_PREFIX = ""

WINDOWS_INVALID_NAME_CHARS = '<>:"/\\|?*'

_OPENCC_T2S: object | None = None


@dataclass(frozen=True)
class HalfHourSlot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class CaptureResult:
    succeeded: bool
    mode: str
    message: str


@dataclass(frozen=True)
class ToolchainStatus:
    yt_dlp_cmd: list[str] | None
    streamlink_cmd: list[str] | None
    ffmpeg_path: str | None
    whisper_cmd: list[str] | None
    yt_dlp_source: str
    streamlink_source: str
    ffmpeg_source: str
    whisper_source: str

    @property
    def ready(self) -> bool:
        return bool((self.yt_dlp_cmd or self.streamlink_cmd) and self.ffmpeg_path)


@dataclass(frozen=True)
class DoctorCheck:
    name: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class ReportAnalysis:
    conclusion: str
    script_detail: str
    vibe_detail: str
    emotion_detail: str
    evidence_lines: list[str]
    transcript_text: str | None = None
    transcript_source: str = ""


@dataclass(frozen=True)
class ScheduleWindowsConfig:
    timezone: str
    daily_windows: list[tuple[int, int]]
    date_windows: dict[str, list[tuple[int, int]]]


def floor_to_half_hour(ts: datetime) -> datetime:
    slot_seconds = max(1, SLOT_MINUTES * 60)
    day_start = ts.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed_seconds = int((ts - day_start).total_seconds())
    floored_seconds = (elapsed_seconds // slot_seconds) * slot_seconds
    return day_start + timedelta(seconds=floored_seconds)


def next_half_hour_boundary(ts: datetime) -> datetime:
    floored = floor_to_half_hour(ts)
    if ts == floored:
        return ts
    return floored + timedelta(minutes=SLOT_MINUTES)


def build_slot_from_timestamp(ts: datetime) -> HalfHourSlot:
    slot_start = floor_to_half_hour(ts)
    return HalfHourSlot(start=slot_start, end=slot_start + timedelta(minutes=SLOT_MINUTES))


def format_slot_folder_name(ts: datetime) -> str:
    if SLOT_MINUTES == 30 and ts.minute < 30:
        interval = f"{ts.hour}点~{ts.hour}点30分"
    elif SLOT_MINUTES == 30:
        interval = f"{ts.hour}点30分~{ts.hour + 1}点"
    else:
        slot_start = floor_to_half_hour(ts)
        slot_end = slot_start + timedelta(minutes=SLOT_MINUTES)

        def _fmt_cn_time(item: datetime) -> str:
            return f"{item.hour}点" if item.minute == 0 else f"{item.hour}点{item.minute}分"

        interval = f"{_fmt_cn_time(slot_start)}~{_fmt_cn_time(slot_end)}"
    return f"{ts.year}-{ts.month}-{ts.day} {interval}"


def format_file_stem(ts: datetime) -> str:
    # Include seconds to prevent collisions when multiple checks land in the same minute.
    base = ts.strftime("%Y%m%d_%H%M%S")
    if FILE_NAME_PREFIX:
        return f"{FILE_NAME_PREFIX}_{base}"
    return base


def sanitize_room_name(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"\s+", "_", text)
    text = "".join("_" if ch in WINDOWS_INVALID_NAME_CHARS else ch for ch in text)
    text = text.strip(" ._")
    if not text:
        return ""
    return text[:48]


def extract_room_id_from_stream_url(stream_url: str | None) -> str:
    text = (stream_url or "").strip()
    if not text:
        return ""
    try:
        parsed = urllib.parse.urlparse(text)
    except Exception:
        return ""

    path_parts = [part for part in (parsed.path or "").split("/") if part]
    for part in path_parts:
        if re.fullmatch(r"\d{6,}", part):
            return part

    query = urllib.parse.parse_qs(parsed.query or "")
    for key in ("room_id", "roomId", "roomid"):
        values = query.get(key) or []
        for value in values:
            if re.fullmatch(r"\d{6,}", value or ""):
                return value

    return ""


def resolve_file_prefix(room_name: str, stream_url: str | None) -> str:
    mapped = sanitize_room_name(room_name)
    if mapped:
        return mapped

    room_id = extract_room_id_from_stream_url(stream_url)
    if room_id:
        return room_id

    return "unknown_room"


def build_artifact_paths(root_dir: Path, check_time: datetime) -> tuple[Path, Path, Path]:
    slot_folder = root_dir / format_slot_folder_name(check_time)
    slot_folder.mkdir(parents=True, exist_ok=True)

    stem = format_file_stem(check_time)
    video_path = slot_folder / f"{stem}_QC.mp4"
    report_path = slot_folder / f"{stem}_QC_Report.md"
    return slot_folder, video_path, report_path


def write_placeholder_video(video_path: Path) -> None:
    if not video_path.exists():
        # Placeholder-only MP4 signature. Phase 1 does not write real stream data yet.
        video_path.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41")


def build_report_content(
    check_time: datetime,
    slot_name: str,
    capture_result: CaptureResult,
    analysis: ReportAnalysis,
) -> str:
    pretty_time = check_time.strftime("%Y-%m-%d %H:%M:%S")
    capture_line = (
        f"- 抓流状态：成功（模式：{capture_result.mode}；{capture_result.message}）\n"
        if capture_result.succeeded
        else f"- 抓流状态：失败，已降级为占位文件（原因：{capture_result.message}）\n"
    )
    evidence_text = "\n".join(f"- {line}" for line in analysis.evidence_lines)
    transcript_section = ""
    if analysis.transcript_text:
        transcript_section = (
            "## 逐字稿原文（简体）\n\n"
            "```text\n"
            f"{analysis.transcript_text}\n"
            "```\n"
        )
    return (
        "# 直播间质检报告\n\n"
        f"- 抽检时间：{pretty_time}\n"
        f"- 直播间名称：{ROOM_NAME or '未设置'}\n"
        f"- 半小时区间：{slot_name}\n"
        f"{capture_line}"
        f"- 综合判定结论：{analysis.conclusion}\n\n"
        "## 详细分析\n\n"
        f"- 话术（Scripts）：{analysis.script_detail}\n"
        f"- 状态与动作（Vibe & Action）：{analysis.vibe_detail}\n"
        f"- 情绪（Emotion）：{analysis.emotion_detail}\n\n"
        "## 判定证据\n\n"
        f"{evidence_text}\n\n"
        f"> 注：本报告由 Phase 1 本地规则引擎自动生成（目标切片时长 {CLIP_SECONDS} 秒）。\n\n"
        f"{transcript_section}"
    )


def _parse_hms_to_seconds(text: str) -> float:
    parts = text.split(":")
    if len(parts) != 3:
        return 0.0
    hour = float(parts[0])
    minute = float(parts[1])
    second = float(parts[2])
    return hour * 3600 + minute * 60 + second


def parse_duration_from_ffmpeg_log(log_text: str) -> float | None:
    match = re.search(r"Duration:\s*([0-9:.]+)", log_text)
    if not match:
        return None
    return _parse_hms_to_seconds(match.group(1))


def parse_silence_metrics(log_text: str, duration_seconds: float | None) -> tuple[float, float]:
    start_pattern = re.compile(r"silence_start:\s*([0-9.]+)")
    end_pattern = re.compile(r"silence_end:\s*([0-9.]+)")

    starts = [float(m.group(1)) for m in start_pattern.finditer(log_text)]
    ends = [float(m.group(1)) for m in end_pattern.finditer(log_text)]

    total_silence = 0.0
    longest_silence = 0.0
    open_start: float | None = None
    end_idx = 0

    for start in starts:
        open_start = start
        while end_idx < len(ends) and ends[end_idx] < start:
            end_idx += 1
        if end_idx < len(ends):
            silence_duration = max(0.0, ends[end_idx] - open_start)
            total_silence += silence_duration
            longest_silence = max(longest_silence, silence_duration)
            open_start = None
            end_idx += 1

    if open_start is not None and duration_seconds is not None and duration_seconds > open_start:
        tail_duration = duration_seconds - open_start
        total_silence += tail_duration
        longest_silence = max(longest_silence, tail_duration)

    return total_silence, longest_silence


def convert_to_simplified_chinese(text: str) -> tuple[str, str]:
    global _OPENCC_T2S

    if _OPENCC_T2S is None:
        try:
            from opencc import OpenCC  # type: ignore

            _OPENCC_T2S = OpenCC("t2s")
        except Exception:
            _OPENCC_T2S = False

    if _OPENCC_T2S and _OPENCC_T2S is not False:
        try:
            converter = _OPENCC_T2S
            converted = converter.convert(text)  # type: ignore[attr-defined]
            return converted, "简体转换: opencc(t2s)"
        except Exception:
            return text, "简体转换: opencc 转换失败，保留原文"

    return text, "简体转换: 未启用(opencc 缺失，保留原文)"


def transcribe_with_whisper(
    video_path: Path,
    timeout_seconds: int,
    toolchain: ToolchainStatus,
) -> tuple[str | None, str]:
    whisper_cmd = toolchain.whisper_cmd
    whisper_source = toolchain.whisper_source
    if whisper_cmd is None:
        return None, "未安装 whisper，跳过 ASR"

    with tempfile.TemporaryDirectory(prefix="qc_whisper_") as tmp_dir:
        env = os.environ.copy()
        path_parts = [env.get("PATH", "")]
        tool_bin = Path(__file__).resolve().parent / "tools" / "bin"
        if tool_bin.exists():
            path_parts.insert(0, str(tool_bin))
        if toolchain.ffmpeg_path:
            try:
                ffmpeg_target = str(Path(toolchain.ffmpeg_path).resolve())
                ffmpeg_wrapper_dir = Path(tmp_dir) / "ffmpeg_shim"
                ffmpeg_wrapper_dir.mkdir(parents=True, exist_ok=True)
                if os.name == "nt":
                    exe_link = ffmpeg_wrapper_dir / "ffmpeg.exe"
                    try:
                        os.link(ffmpeg_target, exe_link)
                    except Exception:
                        wrapper = ffmpeg_wrapper_dir / "ffmpeg.cmd"
                        wrapper.write_text(
                            f"@echo off\r\n\"{ffmpeg_target}\" %*\r\n",
                            encoding="ascii",
                        )
                else:
                    wrapper = ffmpeg_wrapper_dir / "ffmpeg"
                    wrapper.write_text(
                        f"#!/usr/bin/env bash\n\"{ffmpeg_target}\" \"$@\"\n",
                        encoding="utf-8",
                    )
                    wrapper.chmod(0o755)
                path_parts.insert(0, str(ffmpeg_wrapper_dir))
            except Exception:
                pass
        env["PATH"] = os.pathsep.join([p for p in path_parts if p])

        cmd = [
            *whisper_cmd,
            str(video_path),
            "--model",
            "tiny",
            "--language",
            "Chinese",
            "--task",
            "transcribe",
            "--output_format",
            "txt",
            "--output_dir",
            tmp_dir,
            "--fp16",
            "False",
        ]
        try:
            completed = run_cmd(cmd, timeout_seconds=timeout_seconds, env=env)
        except subprocess.TimeoutExpired:
            return None, f"whisper 超时（>{timeout_seconds}s）"
        except OSError as exc:
            return None, f"调用 whisper 失败：{exc}"

        if completed.returncode != 0:
            return None, f"whisper 失败：{summarize_process_error(completed, '未知错误')}"

        txt_path = Path(tmp_dir) / f"{video_path.stem}.txt"
        if not txt_path.exists():
            generated = ", ".join(p.name for p in Path(tmp_dir).glob("*")) or "none"
            err_hint = summarize_process_error(completed, "未输出任何错误信息")
            return None, f"whisper({whisper_source}) 未输出 txt，输出目录文件: {generated}，日志: {err_hint}"
        text = txt_path.read_text(encoding="utf-8", errors="replace").strip()
        if not text:
            return None, f"whisper({whisper_source}) 输出为空"
        return text, f"whisper({whisper_source})"


def analyze_visual_state(video_path: Path) -> tuple[str, list[str], list[str]]:
    try:
        import cv2  # type: ignore
    except Exception:
        return (
            "视觉状态：未启用（opencv 未安装，已跳过画面分析）。",
            ["视觉分析状态: opencv 缺失，未执行人脸在镜检测"],
            [],
        )

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return (
            "视觉状态：视频解码失败，无法评估。",
            ["视觉分析状态: VideoCapture 打开失败"],
            [],
        )

    try:
        cascade_path = cv2.data.haarcascades + "haarcascade_frontalface_default.xml"
        face_detector = cv2.CascadeClassifier(cascade_path)
        fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
        step = max(1, int(round(fps)))

        sampled = 0
        with_face = 0
        off_center = 0
        frame_idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            if frame_idx % step != 0:
                frame_idx += 1
                continue
            frame_idx += 1

            sampled += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            faces = face_detector.detectMultiScale(
                gray,
                scaleFactor=1.1,
                minNeighbors=4,
                minSize=(60, 60),
            )
            if len(faces) == 0:
                continue
            with_face += 1
            x, y, w, h = max(faces, key=lambda f: f[2] * f[3])
            width = frame.shape[1]
            center_x = x + w / 2.0
            offset = abs(center_x - width / 2.0) / max(width / 2.0, 1.0)
            if offset > 0.35:
                off_center += 1
    finally:
        cap.release()

    if sampled == 0:
        return (
            "视觉状态：未采样到有效帧。",
            ["视觉分析状态: sampled_frames=0"],
            [],
        )

    visible_ratio = with_face / sampled
    off_center_ratio = (off_center / with_face) if with_face > 0 else 1.0

    warns: list[str] = []
    if sampled >= 12 and visible_ratio < 0.60:
        warns.append(f"视觉在镜率偏低 {visible_ratio:.1%}（<60%）")
    if with_face >= 8 and off_center_ratio > 0.60:
        warns.append(f"面部偏离镜头中心比例偏高 {off_center_ratio:.1%}（>60%）")

    detail = (
        f"视觉状态：抽样 {sampled} 帧，人脸在镜率 {visible_ratio:.1%}，"
        f"偏离镜头中心比例 {off_center_ratio:.1%}。"
    )
    evidence = [
        f"视觉抽样帧: {sampled}",
        f"视觉在镜率: {visible_ratio:.1%}",
        f"视觉偏离中心比例: {off_center_ratio:.1%}",
    ]
    return detail, evidence, warns


def run_cmd_bytes(cmd: list[str], timeout_seconds: int) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        cmd,
        capture_output=True,
        timeout=timeout_seconds,
        check=False,
    )


def analyze_emotion_signal(
    video_path: Path,
    ffmpeg_path: str | None,
) -> tuple[str, list[str], list[str]]:
    if not ffmpeg_path:
        return (
            "情绪感染：未分析（ffmpeg 缺失）。",
            ["情绪分析状态: ffmpeg 缺失"],
            [],
        )

    cmd = [
        ffmpeg_path,
        "-v",
        "error",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-f",
        "s16le",
        "-acodec",
        "pcm_s16le",
        "-",
    ]
    try:
        proc = run_cmd_bytes(cmd, timeout_seconds=180)
    except subprocess.TimeoutExpired:
        return (
            "情绪感染：未分析（音频提取超时）。",
            ["情绪分析状态: 音频提取超时"],
            [],
        )
    except OSError as exc:
        return (
            "情绪感染：未分析（音频提取失败）。",
            [f"情绪分析状态: 调用 ffmpeg 失败: {exc}"],
            [],
        )

    if proc.returncode != 0 or not proc.stdout:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
        return (
            "情绪感染：未分析（音频提取失败）。",
            [f"情绪分析状态: ffmpeg 提取失败: {err or proc.returncode}"],
            [],
        )

    samples = np.frombuffer(proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    if samples.size < 16000:
        return (
            "情绪感染：样本过短，暂不判断。",
            ["情绪分析状态: 音频有效样本不足"],
            [],
        )

    sr = 16000
    frame_size = int(0.50 * sr)
    hop = int(0.25 * sr)
    rms_values: list[float] = []
    for start in range(0, samples.size - frame_size + 1, hop):
        frame = samples[start : start + frame_size]
        rms = float(np.sqrt(np.mean(np.square(frame))))
        rms_values.append(rms)
    if not rms_values:
        return (
            "情绪感染：样本过短，暂不判断。",
            ["情绪分析状态: RMS 计算失败"],
            [],
        )

    rms_arr = np.array(rms_values, dtype=np.float32)
    db = 20.0 * np.log10(np.maximum(rms_arr, 1e-8))
    mean_db = float(np.mean(db))
    std_db = float(np.std(db))
    p95 = float(np.percentile(db, 95))
    p05 = float(np.percentile(db, 5))
    dynamic_range = p95 - p05
    low_energy_ratio = float(np.mean(db < -38.0))

    warns: list[str] = []
    if std_db < 3.2 and p95 < -18.0:
        warns.append(f"情绪能量波动偏低 std={std_db:.2f}dB，峰值={p95:.1f}dBFS")
    if low_energy_ratio > 0.65:
        warns.append(f"低能量占比偏高 {low_energy_ratio:.1%}（>65%）")

    if warns:
        detail = (
            f"情绪感染：波动偏弱（均值 {mean_db:.1f}dBFS，波动 {std_db:.2f}dB，"
            f"动态范围 {dynamic_range:.1f}dB）。"
        )
    else:
        detail = (
            f"情绪感染：能量波动正常（均值 {mean_db:.1f}dBFS，波动 {std_db:.2f}dB，"
            f"动态范围 {dynamic_range:.1f}dB）。"
        )

    evidence = [
        f"情绪能量均值: {mean_db:.1f} dBFS",
        f"情绪能量波动(std): {std_db:.2f} dB",
        f"情绪动态范围(P95-P05): {dynamic_range:.1f} dB",
        f"低能量占比: {low_energy_ratio:.1%}",
    ]
    return detail, evidence, warns


def analyze_local_rules(video_path: Path, toolchain: ToolchainStatus) -> ReportAnalysis:
    if not video_path.exists() or video_path.stat().st_size == 0:
        return ReportAnalysis(
            conclusion="偷懒警告",
            script_detail="视频文件不可用，无法评估话术。",
            vibe_detail="视频文件不可用，无法评估状态与动作。",
            emotion_detail="视频文件不可用，建议人工复核。",
            evidence_lines=["视频文件不存在或大小为 0。"],
        )

    if not toolchain.ffmpeg_path:
        return ReportAnalysis(
            conclusion="偷懒警告",
            script_detail="缺少 ffmpeg，无法执行本地分析。",
            vibe_detail="缺少 ffmpeg，无法执行静音检测。",
            emotion_detail="无法自动分析，建议人工复核。",
            evidence_lines=["工具链缺失：ffmpeg 不可用。"],
        )

    silence_cmd = [
        toolchain.ffmpeg_path,
        "-hide_banner",
        "-i",
        str(video_path),
        "-af",
        "silencedetect=noise=-35dB:d=0.8",
        "-f",
        "null",
        "-",
    ]

    try:
        silence_proc = run_cmd(silence_cmd, timeout_seconds=120)
    except subprocess.TimeoutExpired:
        silence_proc = subprocess.CompletedProcess(
            args=silence_cmd,
            returncode=1,
            stdout="",
            stderr="silencedetect 超时",
        )
    except OSError as exc:
        silence_proc = subprocess.CompletedProcess(
            args=silence_cmd,
            returncode=1,
            stdout="",
            stderr=f"silencedetect 调用失败：{exc}",
        )

    analysis_log = (silence_proc.stderr or "") + "\n" + (silence_proc.stdout or "")
    duration_seconds = parse_duration_from_ffmpeg_log(analysis_log) or float(CLIP_SECONDS)
    total_silence, longest_silence = parse_silence_metrics(analysis_log, duration_seconds)
    silence_ratio = total_silence / duration_seconds if duration_seconds > 0 else 0.0

    transcript_text, transcript_source = transcribe_with_whisper(
        video_path=video_path,
        timeout_seconds=max(90, int(duration_seconds * 2)),
        toolchain=toolchain,
    )

    (
        visual_detail,
        visual_evidence,
        visual_warns,
    ) = analyze_visual_state(video_path)
    (
        emotion_detail,
        emotion_evidence,
        emotion_warns,
    ) = analyze_emotion_signal(video_path, toolchain.ffmpeg_path)

    transcript_chars = 0
    chars_per_min = 0.0
    repetition_score = 0.0
    transcript_available = transcript_text is not None
    transcript_snippet = ""
    transcript_convert_detail = ""

    if transcript_text:
        transcript_text, transcript_convert_detail = convert_to_simplified_chinese(transcript_text)
        normalized = re.sub(r"\s+", "", transcript_text)
        transcript_chars = len(normalized)
        chars_per_min = transcript_chars / max(duration_seconds / 60.0, 1e-6)
        if transcript_chars >= 18:
            windows = [normalized[i : i + 6] for i in range(0, transcript_chars - 5)]
            if windows:
                repetition_score = 1.0 - (len(set(windows)) / len(windows))
        transcript_snippet = normalized[:60] + ("..." if transcript_chars > 60 else "")

    warn_reasons: list[str] = []
    warn_dimensions: set[str] = set()
    score_breakdown: list[str] = []
    risk_score = 0

    if longest_silence >= 45:
        warn_reasons.append(f"最长连续静默 {longest_silence:.1f}s（>=45s）")
        warn_dimensions.add("状态")
        risk_score += 2
        score_breakdown.append(f"状态 +2：最长连续静默 {longest_silence:.1f}s")
    elif longest_silence >= 30:
        warn_reasons.append(f"最长连续静默 {longest_silence:.1f}s（>=30s）")
        warn_dimensions.add("状态")
        risk_score += 1
        score_breakdown.append(f"状态 +1：最长连续静默 {longest_silence:.1f}s")

    if silence_ratio >= 0.70:
        warn_reasons.append(f"静默占比 {silence_ratio:.1%}（>=70%）")
        warn_dimensions.add("状态")
        risk_score += 2
        score_breakdown.append(f"状态 +2：静默占比 {silence_ratio:.1%}")
    elif silence_ratio >= 0.55:
        warn_reasons.append(f"静默占比 {silence_ratio:.1%}（>=55%）")
        warn_dimensions.add("状态")
        risk_score += 1
        score_breakdown.append(f"状态 +1：静默占比 {silence_ratio:.1%}")

    if transcript_available:
        if chars_per_min < 80:
            warn_reasons.append(f"话术密度偏低 {chars_per_min:.1f} 字/分钟（<80）")
            warn_dimensions.add("话术")
            risk_score += 2
            score_breakdown.append(f"话术 +2：密度 {chars_per_min:.1f} 字/分钟")
        elif chars_per_min < 120:
            warn_reasons.append(f"话术密度偏低 {chars_per_min:.1f} 字/分钟（<120）")
            warn_dimensions.add("话术")
            risk_score += 1
            score_breakdown.append(f"话术 +1：密度 {chars_per_min:.1f} 字/分钟")

        if transcript_chars >= 120 and repetition_score >= 0.55:
            warn_reasons.append(f"话术重复度偏高 {repetition_score:.2f}（>=0.55）")
            warn_dimensions.add("话术")
            risk_score += 2
            score_breakdown.append(f"话术 +2：重复度 {repetition_score:.2f}")
        elif transcript_chars >= 120 and repetition_score >= 0.42:
            warn_reasons.append(f"话术重复度偏高 {repetition_score:.2f}（>=0.42）")
            warn_dimensions.add("话术")
            risk_score += 1
            score_breakdown.append(f"话术 +1：重复度 {repetition_score:.2f}")

    for reason in visual_warns:
        points = 1
        percent_match = re.search(r"([0-9.]+)%", reason)
        if percent_match:
            ratio_value = float(percent_match.group(1))
            if "在镜率偏低" in reason and ratio_value < 20.0:
                points = 2
            if "偏离镜头中心比例偏高" in reason and ratio_value > 85.0:
                points = 2
        warn_reasons.append(reason)
        warn_dimensions.add("视觉")
        risk_score += points
        score_breakdown.append(f"视觉 +{points}：{reason}")

    for reason in emotion_warns:
        points = 1
        percent_match = re.search(r"([0-9.]+)%", reason)
        if percent_match and "低能量占比偏高" in reason:
            ratio_value = float(percent_match.group(1))
            if ratio_value >= 80.0:
                points = 2
        warn_reasons.append(reason)
        warn_dimensions.add("情绪")
        risk_score += points
        score_breakdown.append(f"情绪 +{points}：{reason}")

    if risk_score >= 4:
        conclusion = "偷懒警告"
    elif risk_score >= 2:
        conclusion = "关注"
    else:
        conclusion = "合格"

    if transcript_available:
        script_detail = (
            f"{transcript_source} 已启用；{transcript_convert_detail}；字符密度 {chars_per_min:.1f} 字/分钟，"
            f"重复度 {repetition_score:.2f}；逐字稿片段：{transcript_snippet or '（为空）'}"
        )
    else:
        script_detail = "未启用 ASR（whisper 缺失或失败），当前仅依据音频静默规则判断话术风险。"

    vibe_detail = (
        f"时长约 {duration_seconds:.1f}s；总静默 {total_silence:.1f}s（占比 {silence_ratio:.1%}），"
        f"最长连续静默 {longest_silence:.1f}s。{visual_detail}"
    )

    evidence = [
        f"切片时长: {duration_seconds:.1f}s",
        f"总静默: {total_silence:.1f}s",
        f"最长静默: {longest_silence:.1f}s",
        f"静默占比: {silence_ratio:.1%}",
    ]
    if transcript_available:
        evidence.extend(
            [
                f"话术字符数: {transcript_chars}",
                f"话术密度: {chars_per_min:.1f} 字/分钟",
                f"话术重复度: {repetition_score:.2f}",
                transcript_convert_detail,
            ]
        )
    else:
        evidence.append(f"ASR状态: {transcript_source}")

    evidence.extend(visual_evidence)
    evidence.extend(emotion_evidence)
    evidence.extend(
        [
            f"风险评分: {risk_score}",
            (
                f"触发维度: {'、'.join(sorted(warn_dimensions))}"
                if warn_dimensions
                else "触发维度: 无"
            ),
            "判定规则: 0-1=合格, 2-3=关注, >=4=偷懒警告",
        ]
    )

    if warn_reasons:
        evidence.extend([f"触发告警: {reason}" for reason in warn_reasons])
        evidence.extend([f"评分明细: {item}" for item in score_breakdown])
    else:
        evidence.append("未触发告警阈值。")

    return ReportAnalysis(
        conclusion=conclusion,
        script_detail=script_detail,
        vibe_detail=vibe_detail,
        emotion_detail=emotion_detail,
        evidence_lines=evidence,
        transcript_text=transcript_text,
        transcript_source=transcript_source,
    )


def build_capture_failed_analysis(reason: str) -> ReportAnalysis:
    return ReportAnalysis(
        conclusion="偷懒警告",
        script_detail="抓流失败，无法完成话术分析。",
        vibe_detail="抓流失败，无法完成状态分析。",
        emotion_detail="抓流失败，建议人工复核直播间状态。",
        evidence_lines=[f"抓流失败原因: {reason}"],
    )


def random_triggers_for_slot(slot: HalfHourSlot, rng: random.Random) -> List[datetime]:
    minute_offsets = sorted(rng.sample(range(SLOT_MINUTES), TASKS_PER_SLOT))
    triggers: List[datetime] = []
    for minute_offset in minute_offsets:
        second = rng.randint(0, 59)
        trigger_time = slot.start + timedelta(minutes=minute_offset, seconds=second)
        if trigger_time >= slot.end:
            trigger_time = slot.end - timedelta(seconds=1)
        triggers.append(trigger_time)
    return sorted(triggers)


def parse_hhmm_to_minutes(raw: str) -> int:
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)", raw.strip())
    if not match:
        raise ValueError(f"时间格式错误：{raw}（应为 HH:MM）")
    hour = int(match.group(1))
    minute = int(match.group(2))
    return hour * 60 + minute


def parse_window_range(raw: str) -> tuple[int, int]:
    text = (raw or "").strip()
    parts = text.split("-")
    if len(parts) != 2:
        raise ValueError(f"时间窗口格式错误：{raw}（应为 HH:MM-HH:MM）")
    start_min = parse_hhmm_to_minutes(parts[0])
    end_min = parse_hhmm_to_minutes(parts[1])
    if start_min == end_min:
        raise ValueError(f"时间窗口无效：{raw}（开始与结束不能相同）")
    return start_min, end_min


def parse_window_list(raw_list: list[object], field_name: str) -> list[tuple[int, int]]:
    parsed: list[tuple[int, int]] = []
    for idx, item in enumerate(raw_list):
        if not isinstance(item, str):
            raise ValueError(f"{field_name}[{idx}] 必须是字符串，示例：12:00-14:00")
        parsed.append(parse_window_range(item))
    return parsed


def load_schedule_windows(config_path: Path) -> ScheduleWindowsConfig:
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ValueError(f"未找到时间窗口配置文件：{config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"时间窗口配置 JSON 解析失败：{exc}") from exc

    if not isinstance(payload, dict):
        raise ValueError("时间窗口配置必须是 JSON 对象")

    timezone = payload.get("timezone", "Asia/Shanghai")
    if not isinstance(timezone, str):
        raise ValueError("timezone 必须是字符串")

    daily_raw = payload.get("daily_windows", [])
    date_raw = payload.get("date_windows", {})
    if not isinstance(daily_raw, list):
        raise ValueError("daily_windows 必须是数组")
    if not isinstance(date_raw, dict):
        raise ValueError("date_windows 必须是对象")

    daily_windows = parse_window_list(daily_raw, "daily_windows")
    date_windows: dict[str, list[tuple[int, int]]] = {}
    for day_key, windows in date_raw.items():
        if not isinstance(day_key, str):
            raise ValueError("date_windows 的 key 必须是日期字符串 YYYY-MM-DD")
        try:
            datetime.strptime(day_key, "%Y-%m-%d")
        except ValueError as exc:
            raise ValueError(f"date_windows 日期格式错误：{day_key}（应为 YYYY-MM-DD）") from exc
        if not isinstance(windows, list):
            raise ValueError(f"date_windows[{day_key}] 必须是数组")
        date_windows[day_key] = parse_window_list(windows, f"date_windows[{day_key}]")

    if not daily_windows and not date_windows:
        raise ValueError("时间窗口配置为空：daily_windows 与 date_windows 不能同时为空")

    return ScheduleWindowsConfig(
        timezone=timezone,
        daily_windows=daily_windows,
        date_windows=date_windows,
    )


def windows_for_date(config: ScheduleWindowsConfig, day: date) -> list[tuple[int, int]]:
    day_key = day.strftime("%Y-%m-%d")
    if day_key in config.date_windows:
        return config.date_windows[day_key]
    return config.daily_windows


def absolute_windows_for_date(
    config: ScheduleWindowsConfig,
    day: date,
) -> list[tuple[datetime, datetime]]:
    windows = windows_for_date(config, day)
    day_start = datetime.combine(day, datetime.min.time())
    intervals: list[tuple[datetime, datetime]] = []
    for start_min, end_min in windows:
        start_dt = day_start + timedelta(minutes=start_min)
        if start_min < end_min:
            end_dt = day_start + timedelta(minutes=end_min)
        else:
            # Cross-midnight window, e.g. 22:00-02:00.
            end_dt = day_start + timedelta(days=1, minutes=end_min)
        intervals.append((start_dt, end_dt))
    return intervals


def is_time_in_schedule_windows(ts: datetime, config: ScheduleWindowsConfig) -> bool:
    for day_offset in (-1, 0):
        probe_day = ts.date() + timedelta(days=day_offset)
        for start_dt, end_dt in absolute_windows_for_date(config, probe_day):
            if start_dt <= ts < end_dt:
                return True
    return False


def next_window_start(ts: datetime, config: ScheduleWindowsConfig) -> datetime | None:
    if is_time_in_schedule_windows(ts, config):
        return ts

    for day_offset in range(0, 35):
        probe_day = ts.date() + timedelta(days=day_offset)
        intervals = sorted(absolute_windows_for_date(config, probe_day), key=lambda item: item[0])
        for start_dt, end_dt in intervals:
            if end_dt <= ts:
                continue
            if start_dt > ts:
                return start_dt
            if start_dt <= ts < end_dt:
                return ts
    return None


def random_triggers_for_slot_with_windows(
    slot: HalfHourSlot,
    rng: random.Random,
    config: ScheduleWindowsConfig,
) -> list[datetime]:
    total_seconds = max(0, int((slot.end - slot.start).total_seconds()))
    if total_seconds == 0:
        return []

    candidate_offsets: list[int] = []
    for second_offset in range(total_seconds):
        probe_time = slot.start + timedelta(seconds=second_offset)
        if is_time_in_schedule_windows(probe_time, config):
            candidate_offsets.append(second_offset)

    if not candidate_offsets:
        return []

    sample_size = min(TASKS_PER_SLOT, len(candidate_offsets))
    picked_offsets = sorted(rng.sample(candidate_offsets, sample_size))
    return [slot.start + timedelta(seconds=offset) for offset in picked_offsets]


def sleep_until(target: datetime) -> None:
    while True:
        now = datetime.now()
        remaining = (target - now).total_seconds()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 1.0))


def _probe_command_available(cmd: list[str], probe_args: list[str], timeout_seconds: int = 10) -> bool:
    preferred_encoding = locale.getpreferredencoding(False) or "utf-8"
    try:
        probe = subprocess.run(
            [*cmd, *probe_args],
            capture_output=True,
            text=True,
            encoding=preferred_encoding,
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (subprocess.SubprocessError, OSError):
        return False
    return probe.returncode == 0


def _is_windows_batch_script(path_text: str) -> bool:
    if os.name != "nt":
        return False
    suffix = Path(path_text).suffix.lower()
    return suffix in {".cmd", ".bat"}


def _python_candidates() -> list[str]:
    candidates: list[str] = [sys.executable]
    for alias in ("python", "python3"):
        resolved = shutil.which(alias)
        if resolved:
            candidates.append(resolved)

    if os.name == "nt":
        preferred_encoding = locale.getpreferredencoding(False) or "utf-8"
        try:
            where_result = subprocess.run(
                ["where", "python"],
                capture_output=True,
                text=True,
                encoding=preferred_encoding,
                errors="replace",
                timeout=5,
                check=False,
            )
            if where_result.returncode == 0:
                for line in where_result.stdout.splitlines():
                    item = line.strip().strip('"')
                    if item:
                        candidates.append(item)
        except Exception:
            pass

    unique: list[str] = []
    seen: set[str] = set()
    for item in candidates:
        normalized = os.path.normcase(os.path.abspath(item))
        if normalized in seen:
            continue
        seen.add(normalized)
        unique.append(item)
    return unique


def _resolve_python_module_command(module: str, probe_args: list[str]) -> tuple[list[str] | None, str]:
    for py_bin in _python_candidates():
        cmd = [py_bin, "-m", module]
        if _probe_command_available(cmd, probe_args):
            return cmd, "python-module"
    return None, "missing"


def _resolve_system_executable_command(executable_name: str, probe_args: list[str]) -> tuple[list[str] | None, str]:
    exe = shutil.which(executable_name)
    if not exe:
        return None, "missing"
    if _is_windows_batch_script(exe):
        return None, "missing"
    if _probe_command_available([exe], probe_args):
        return [exe], "system-path"
    return None, "missing"


def detect_toolchain() -> ToolchainStatus:
    root_dir = Path(__file__).resolve().parent
    tool_bin = root_dir / "tools" / "bin"

    yt_cmd: list[str] | None = None
    yt_source = "missing"
    streamlink_cmd: list[str] | None = None
    streamlink_source = "missing"
    ffmpeg_path: str | None = None
    ffmpeg_source = "missing"
    whisper_cmd: list[str] | None = None
    whisper_source = "missing"

    yt_cmd, yt_source = _resolve_python_module_command("yt_dlp", ["--version"])
    if yt_cmd is None:
        yt_cmd, yt_source = _resolve_system_executable_command("yt-dlp", ["--version"])

    streamlink_cmd, streamlink_source = _resolve_python_module_command("streamlink", ["--version"])
    if streamlink_cmd is None:
        streamlink_cmd, streamlink_source = _resolve_system_executable_command("streamlink", ["--version"])

    ffmpeg_cmd, ffmpeg_source = _resolve_system_executable_command("ffmpeg", ["-version"])
    if ffmpeg_cmd:
        ffmpeg_path = ffmpeg_cmd[0]
    else:
        try:
            import imageio_ffmpeg  # type: ignore

            imageio_ffmpeg_bin = imageio_ffmpeg.get_ffmpeg_exe()
            if imageio_ffmpeg_bin:
                ffmpeg_path = imageio_ffmpeg_bin
                ffmpeg_source = "python-module-imageio-ffmpeg"
        except Exception:
            pass
        if ffmpeg_path is None:
            ffmpeg_local = tool_bin / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            if ffmpeg_local.exists() and _probe_command_available([str(ffmpeg_local)], ["-version"]):
                ffmpeg_path = str(ffmpeg_local)
                ffmpeg_source = "project-shim"

    whisper_cmd, whisper_source = _resolve_python_module_command("whisper", ["--help"])
    if whisper_cmd is None:
        whisper_cmd, whisper_source = _resolve_system_executable_command("whisper", ["--help"])

    return ToolchainStatus(
        yt_dlp_cmd=yt_cmd,
        streamlink_cmd=streamlink_cmd,
        ffmpeg_path=ffmpeg_path,
        whisper_cmd=whisper_cmd,
        yt_dlp_source=yt_source,
        streamlink_source=streamlink_source,
        ffmpeg_source=ffmpeg_source,
        whisper_source=whisper_source,
    )


def probe_toolchain_message(toolchain: ToolchainStatus) -> str:
    missing = []
    if not toolchain.yt_dlp_cmd and not toolchain.streamlink_cmd:
        missing.append("yt-dlp/streamlink")
    if not toolchain.ffmpeg_path:
        missing.append("ffmpeg")
    if not missing:
        return (
            f"工具链可用 (yt-dlp={toolchain.yt_dlp_source}, "
            f"streamlink={toolchain.streamlink_source}, "
            f"ffmpeg={toolchain.ffmpeg_source}, "
            f"whisper={toolchain.whisper_source})"
        )
    return f"未检测到工具：{', '.join(missing)}"


def _first_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[0] if lines else ""


def validate_absolute_url(url: str) -> tuple[bool, str]:
    raw = (url or "").strip()
    parsed = urllib.parse.urlparse(raw)
    if not raw:
        return False, "URL 为空"
    if parsed.scheme not in ("http", "https"):
        return False, "URL 必须以 http:// 或 https:// 开头"
    if not parsed.hostname:
        return False, "URL 中缺少有效主机名"
    return True, raw


def normalized_url(url: str) -> str:
    valid, detail = validate_absolute_url(url)
    return detail if valid else ""


def is_douyin_live_url(url: str) -> bool:
    valid, detail = validate_absolute_url(url)
    if not valid:
        return False
    parsed = urllib.parse.urlparse(detail)
    host = (parsed.hostname or "").lower()
    return host.endswith("live.douyin.com")


def resolve_host(url: str) -> tuple[bool, str]:
    try:
        ok, detail = validate_absolute_url(url)
        if not ok:
            return False, detail
        host = urllib.parse.urlparse(detail).hostname
        if not host:
            return False, "URL 中缺少有效主机名"
        ip = socket.gethostbyname(host)
        return True, f"{host} -> {ip}"
    except Exception as exc:
        return False, str(exc)


def http_probe(url: str, timeout: int = 8) -> tuple[bool, str]:
    valid, url_or_error = validate_absolute_url(url)
    if not valid:
        return False, f"URL 无效: {url_or_error}"

    request = urllib.request.Request(url_or_error, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            return True, f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        # Stream pages may reject HEAD/anonymous checks but still indicate network reachability.
        return True, f"HTTPError {exc.code}"
    except Exception as exc:
        return False, str(exc)


def check_root_writable(root_dir: Path) -> DoctorCheck:
    try:
        root_dir.mkdir(parents=True, exist_ok=True)
        probe_file = root_dir / f".doctor_write_probe_{int(time.time())}.tmp"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
        return DoctorCheck(
            name="写权限",
            ok=True,
            detail=f"可写: {root_dir}",
        )
    except Exception as exc:
        return DoctorCheck(
            name="写权限",
            ok=False,
            detail=f"不可写: {root_dir} ({exc})",
        )


def check_toolchain_ready(toolchain: ToolchainStatus) -> DoctorCheck:
    if not toolchain.ready:
        return DoctorCheck(
            name="工具链",
            ok=False,
            detail=probe_toolchain_message(toolchain),
        )

    yt_version_line = ""
    streamlink_version_line = ""
    ffmpeg_version_line = ""
    whisper_version_line = ""
    opencv_version_line = ""

    try:
        yt_cmd = [*(toolchain.yt_dlp_cmd or []), "--version"]
        if yt_cmd:
            yt_out = run_cmd(yt_cmd, timeout_seconds=10)
            yt_version_line = _first_line(yt_out.stdout or yt_out.stderr)
    except Exception:
        yt_version_line = "yt-dlp 版本读取失败"

    try:
        sl_cmd = [*(toolchain.streamlink_cmd or []), "--version"]
        if sl_cmd:
            sl_out = run_cmd(sl_cmd, timeout_seconds=10)
            streamlink_version_line = _first_line(sl_out.stdout or sl_out.stderr)
    except Exception:
        streamlink_version_line = "streamlink 版本读取失败"

    try:
        ff_out = run_cmd([toolchain.ffmpeg_path or "ffmpeg", "-version"], timeout_seconds=10)
        ffmpeg_version_line = _first_line(ff_out.stdout or ff_out.stderr)
    except Exception:
        ffmpeg_version_line = "ffmpeg 版本读取失败"

    try:
        if toolchain.whisper_cmd:
            wp_out = run_cmd(
                [sys.executable, "-c", "import whisper; print(getattr(whisper,'__version__','unknown'))"],
                timeout_seconds=10,
            )
            whisper_version_line = _first_line(wp_out.stdout or wp_out.stderr)
    except Exception:
        whisper_version_line = "whisper 版本读取失败"

    try:
        import cv2  # type: ignore

        opencv_version_line = getattr(cv2, "__version__", "unknown")
    except Exception:
        opencv_version_line = "missing(可选)"

    detail = (
        f"{probe_toolchain_message(toolchain)} | "
        f"yt-dlp={yt_version_line or 'missing'} | "
        f"streamlink={streamlink_version_line or 'missing'} | "
        f"ffmpeg={ffmpeg_version_line or 'unknown'} | "
        f"whisper={whisper_version_line or 'missing(可选)'} | "
        f"opencv={opencv_version_line}"
    )
    return DoctorCheck(name="工具链", ok=True, detail=detail)


def check_network(stream_url: str | None) -> DoctorCheck:
    baseline_url = "https://example.com"
    baseline_dns_ok, baseline_dns_detail = resolve_host(baseline_url)
    baseline_http_ok, baseline_http_detail = http_probe(baseline_url)

    if stream_url:
        stream_dns_ok, stream_dns_detail = resolve_host(stream_url)
        stream_http_ok, stream_http_detail = http_probe(stream_url)
        ok = baseline_dns_ok and baseline_http_ok and stream_dns_ok and stream_http_ok
        detail = (
            f"baseline_dns={baseline_dns_detail}; baseline_http={baseline_http_detail}; "
            f"stream_dns={stream_dns_detail}; stream_http={stream_http_detail}"
        )
    else:
        ok = baseline_dns_ok and baseline_http_ok
        detail = (
            f"baseline_dns={baseline_dns_detail}; baseline_http={baseline_http_detail}; "
            "未提供 --stream-url，仅完成基础连通性检查"
        )

    return DoctorCheck(name="网络连通", ok=ok, detail=detail)


def run_doctor(root_dir: Path, stream_url: str | None, toolchain: ToolchainStatus) -> bool:
    return run_doctor_with_output(
        root_dir=root_dir,
        stream_url=stream_url,
        toolchain=toolchain,
        doctor_json_path=None,
    )


def write_doctor_json(
    json_path: Path,
    checks: list[DoctorCheck],
    overall_ok: bool,
    root_dir: Path,
    stream_url: str | None,
    toolchain: ToolchainStatus,
) -> None:
    json_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "root_dir": str(root_dir),
        "stream_url": stream_url,
        "toolchain": {
            "ready": toolchain.ready,
            "yt_dlp_source": toolchain.yt_dlp_source,
            "streamlink_source": toolchain.streamlink_source,
            "ffmpeg_source": toolchain.ffmpeg_source,
            "whisper_source": toolchain.whisper_source,
        },
        "checks": [
            {
                "name": item.name,
                "ok": item.ok,
                "detail": item.detail,
            }
            for item in checks
        ],
        "overall_ok": overall_ok,
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def run_doctor_with_output(
    root_dir: Path,
    stream_url: str | None,
    toolchain: ToolchainStatus,
    doctor_json_path: Path | None,
) -> bool:
    checks = [
        check_toolchain_ready(toolchain),
        check_root_writable(root_dir),
        check_network(stream_url),
    ]

    print("[DOCTOR] 开始环境诊断")
    for item in checks:
        status = "PASS" if item.ok else "FAIL"
        print(f"[DOCTOR] {status} {item.name}: {item.detail}")

    overall_ok = all(item.ok for item in checks)
    print(f"[DOCTOR] 结果: {'PASS' if overall_ok else 'FAIL'}")

    if doctor_json_path:
        write_doctor_json(
            json_path=doctor_json_path,
            checks=checks,
            overall_ok=overall_ok,
            root_dir=root_dir,
            stream_url=stream_url,
            toolchain=toolchain,
        )
        print(f"[DOCTOR] JSON: {doctor_json_path}")

    return overall_ok


def decode_subprocess_bytes(data: bytes | None, preferred_encoding: str) -> str:
    if data is None:
        return ""
    encodings = []
    if preferred_encoding:
        encodings.append(preferred_encoding)
    for candidate in ("utf-8", "gbk", "cp936"):
        if candidate not in encodings:
            encodings.append(candidate)
    for enc in encodings:
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode(preferred_encoding or "utf-8", errors="replace")


def run_cmd(
    cmd: list[str],
    timeout_seconds: int,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    preferred_encoding = locale.getpreferredencoding(False) or "utf-8"
    raw_proc = subprocess.run(
        cmd,
        capture_output=True,
        text=False,
        timeout=timeout_seconds,
        check=False,
        env=env,
    )
    return subprocess.CompletedProcess(
        args=raw_proc.args,
        returncode=raw_proc.returncode,
        stdout=decode_subprocess_bytes(raw_proc.stdout, preferred_encoding),
        stderr=decode_subprocess_bytes(raw_proc.stderr, preferred_encoding),
    )


def normalize_capture_error_message(message: str) -> str:
    text = (message or "").strip()
    if not text:
        return "未知错误"
    compact = re.sub(r"\s+", " ", text).strip()

    if "WinError 10013" in compact or "访问权限不允许" in compact:
        return "网络被系统策略拦截（WinError 10013），请在防火墙/安全软件放行 python.exe 的 443 HTTPS 出站访问。"
    if "不是内部或外部命令" in compact or "系统找不到指定的文件" in compact:
        return "命令启动失败（系统命令环境异常），请先重启 Dashboard 后再重试。"
    if "Unsupported URL" in compact and "live.douyin.com" in compact:
        return "yt-dlp 不支持该抖音直播页直链（这是已知现象），请以 streamlink 结果为准。"

    return compact


def summarize_process_error(
    proc: subprocess.CompletedProcess[str],
    fallback_message: str,
) -> str:
    stderr_lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
    stdout_lines = [line.strip() for line in (proc.stdout or "").splitlines() if line.strip()]
    if stderr_lines:
        return stderr_lines[-1]
    if stdout_lines:
        return stdout_lines[-1]
    return fallback_message


def ffmpeg_clip_to_mp4(
    source_input: str,
    output_path: Path,
    clip_seconds: int,
    ffmpeg_path: str,
    mode_prefix: str,
) -> CaptureResult:
    ffmpeg_timeout_seconds = clip_seconds + 120
    copy_cmd = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        source_input,
        "-t",
        str(clip_seconds),
        "-c",
        "copy",
        str(output_path),
    ]
    reencode_cmd = [
        ffmpeg_path,
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        source_input,
        "-t",
        str(clip_seconds),
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(output_path),
    ]

    try:
        copy_result = run_cmd(copy_cmd, timeout_seconds=ffmpeg_timeout_seconds)
        if copy_result.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return CaptureResult(
                succeeded=True,
                mode=f"{mode_prefix}+ffmpeg-copy",
                message="抓流成功，copy 输出 180 秒切片",
            )

        re_result = run_cmd(reencode_cmd, timeout_seconds=ffmpeg_timeout_seconds)
        if re_result.returncode == 0 and output_path.exists() and output_path.stat().st_size > 0:
            return CaptureResult(
                succeeded=True,
                mode=f"{mode_prefix}+ffmpeg-reencode",
                message="抓流成功，reencode 输出 180 秒切片",
            )

        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=summarize_process_error(re_result, "ffmpeg copy/reencode 均失败"),
        )
    except subprocess.TimeoutExpired:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"ffmpeg 执行超时（>{ffmpeg_timeout_seconds}s）",
        )
    except OSError as exc:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"调用 ffmpeg 失败：{exc}",
        )


def resolve_stream_with_streamlink(
    page_url: str,
    toolchain: ToolchainStatus,
) -> tuple[bool, str]:
    if not toolchain.streamlink_cmd:
        return False, "未检测到 streamlink 命令"

    cmd = [*toolchain.streamlink_cmd, "--stream-url", page_url, "best"]
    try:
        completed = run_cmd(cmd, timeout_seconds=60)
    except subprocess.TimeoutExpired:
        return False, "streamlink 解析超时（>60s）"
    except OSError as exc:
        return False, f"调用 streamlink 失败：{exc}"

    if completed.returncode != 0:
        return False, summarize_process_error(completed, f"streamlink 返回码 {completed.returncode}")

    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    if not lines:
        return False, "streamlink 未返回可用流地址"
    candidate = lines[-1]
    valid, detail = validate_absolute_url(candidate)
    if not valid:
        return False, f"streamlink 返回流地址无效：{detail}"
    return True, detail


def capture_with_streamlink(
    stream_page_url: str,
    output_path: Path,
    clip_seconds: int,
    toolchain: ToolchainStatus,
) -> CaptureResult:
    if not toolchain.ffmpeg_path:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message="未检测到 ffmpeg，无法写入切片",
        )

    ok, resolved_or_message = resolve_stream_with_streamlink(stream_page_url, toolchain)
    if not ok:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"streamlink 解析失败：{normalize_capture_error_message(resolved_or_message)}",
        )

    ffmpeg_result = ffmpeg_clip_to_mp4(
        source_input=resolved_or_message,
        output_path=output_path,
        clip_seconds=clip_seconds,
        ffmpeg_path=toolchain.ffmpeg_path,
        mode_prefix="streamlink",
    )
    if ffmpeg_result.succeeded:
        return CaptureResult(
            succeeded=True,
            mode=ffmpeg_result.mode,
            message=f"streamlink 解析成功并完成切片（源：{stream_page_url}）",
        )
    return ffmpeg_result


def capture_with_yt_dlp(
    stream_url: str,
    output_path: Path,
    clip_seconds: int,
    toolchain: ToolchainStatus,
) -> CaptureResult:
    if not toolchain.yt_dlp_cmd:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message="未检测到 yt-dlp 命令",
        )
    if not toolchain.ffmpeg_path:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message="未检测到 ffmpeg，无法写入切片",
        )

    yt_timeout_seconds = clip_seconds + 180
    raw_buffer_seconds = clip_seconds + 45
    temp_source = output_path.with_name(f"{output_path.stem}.source.ts")

    yt_cmd = [
        *toolchain.yt_dlp_cmd,
        "--force-overwrites",
        "--no-part",
        "--hls-use-mpegts",
        "--downloader",
        "ffmpeg",
        "--downloader-args",
        f"ffmpeg_i:-t {raw_buffer_seconds}",
        "-o",
        str(temp_source),
        stream_url,
    ]
    try:
        yt_completed = run_cmd(yt_cmd, timeout_seconds=yt_timeout_seconds)
    except subprocess.TimeoutExpired:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"yt-dlp 执行超时（>{yt_timeout_seconds}s）",
        )
    except OSError as exc:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"调用 yt-dlp 失败：{exc}",
        )

    if yt_completed.returncode != 0:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=normalize_capture_error_message(
                summarize_process_error(yt_completed, f"yt-dlp 返回码 {yt_completed.returncode}")
            ),
        )

    if not temp_source.exists() or temp_source.stat().st_size == 0:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message="yt-dlp 未产出有效临时切片文件",
        )

    try:
        ffmpeg_result = ffmpeg_clip_to_mp4(
            source_input=str(temp_source),
            output_path=output_path,
            clip_seconds=clip_seconds,
            ffmpeg_path=toolchain.ffmpeg_path,
            mode_prefix="yt-dlp",
        )
    finally:
        if temp_source.exists():
            temp_source.unlink(missing_ok=True)

    return ffmpeg_result


def capture_live_clip(
    stream_url: str,
    output_path: Path,
    clip_seconds: int,
    toolchain: ToolchainStatus,
) -> CaptureResult:
    valid, detail = validate_absolute_url(stream_url)
    if not valid:
        return CaptureResult(
            succeeded=False,
            mode="placeholder",
            message=f"直播链接无效：{detail}",
        )
    clean_url = detail

    # Douyin page links are more reliable through streamlink resolution.
    if is_douyin_live_url(clean_url):
        strategies = ("streamlink", "yt-dlp")
    else:
        strategies = ("yt-dlp", "streamlink")

    errors: list[str] = []
    streamlink_err: str | None = None
    for strategy in strategies:
        if strategy == "yt-dlp":
            result = capture_with_yt_dlp(
                stream_url=clean_url,
                output_path=output_path,
                clip_seconds=clip_seconds,
                toolchain=toolchain,
            )
        else:
            result = capture_with_streamlink(
                stream_page_url=clean_url,
                output_path=output_path,
                clip_seconds=clip_seconds,
                toolchain=toolchain,
            )

        if result.succeeded:
            return result
        normalized_msg = normalize_capture_error_message(result.message)
        if strategy == "streamlink":
            streamlink_err = normalized_msg
            # Douyin 抓流以 streamlink 为主；若是网络策略拦截，直接返回根因，避免被 yt-dlp 噪声覆盖。
            if is_douyin_live_url(clean_url) and ("WinError 10013" in result.message or "网络被系统策略拦截" in normalized_msg):
                return CaptureResult(
                    succeeded=False,
                    mode="placeholder",
                    message=f"streamlink 失败: {normalized_msg}",
                )
        if strategy == "yt-dlp" and is_douyin_live_url(clean_url) and "Unsupported URL" in result.message and streamlink_err:
            continue
        errors.append(f"{strategy} 失败: {normalized_msg}")

    return CaptureResult(
        succeeded=False,
        mode="placeholder",
        message="; ".join(errors) if errors else probe_toolchain_message(toolchain),
    )


def run_single_check(
    root_dir: Path,
    check_time: datetime,
    stream_url: str | None,
    toolchain: ToolchainStatus,
) -> None:
    slot_folder, video_path, report_path = build_artifact_paths(root_dir=root_dir, check_time=check_time)

    if stream_url:
        capture_result = capture_live_clip(
            stream_url=stream_url,
            output_path=video_path,
            clip_seconds=CLIP_SECONDS,
            toolchain=toolchain,
        )
        if not capture_result.succeeded:
            write_placeholder_video(video_path)
    else:
        write_placeholder_video(video_path)
        capture_result = CaptureResult(
            succeeded=False,
            mode="placeholder",
            message="未提供 --stream-url，使用占位文件",
        )

    if capture_result.succeeded:
        analysis = analyze_local_rules(video_path=video_path, toolchain=toolchain)
    else:
        analysis = build_capture_failed_analysis(capture_result.message)

    if analysis.transcript_text:
        stem = format_file_stem(check_time)
        transcript_path = slot_folder / f"{stem}_QC_Transcript.txt"
        transcript_path.write_text(analysis.transcript_text, encoding="utf-8")
        updated_evidence = [*analysis.evidence_lines, f"逐字稿文件: {transcript_path.name}"]
        updated_script_detail = analysis.script_detail
        if "逐字稿文件" not in updated_script_detail:
            updated_script_detail = f"{updated_script_detail}（逐字稿已输出：{transcript_path.name}）"
        analysis = replace(
            analysis,
            evidence_lines=updated_evidence,
            script_detail=updated_script_detail,
        )

    report_path.write_text(
        build_report_content(check_time, slot_folder.name, capture_result, analysis),
        encoding="utf-8",
    )

    print(
        f"[抽检] {check_time.strftime('%Y-%m-%d %H:%M:%S')} -> "
        f"{video_path} | {report_path} | mode={capture_result.mode}"
    )


def run_scheduler(
    root_dir: Path,
    seed: int | None,
    cycles: int,
    no_wait: bool,
    stream_url: str | None,
    toolchain: ToolchainStatus,
    schedule_windows: ScheduleWindowsConfig | None,
) -> None:
    rng = random.Random(seed)
    now = datetime.now()

    if no_wait:
        current_slot = build_slot_from_timestamp(now)
    elif schedule_windows:
        if not is_time_in_schedule_windows(now, schedule_windows):
            next_start = next_window_start(now, schedule_windows)
            if next_start is None:
                print("[调度] 时间窗口配置中未找到未来可执行时段，退出。")
                return
            print(f"[调度] 当前不在可执行时段，等待下一个窗口开始：{next_start.strftime('%Y-%m-%d %H:%M:%S')}")
            sleep_until(next_start)
            now = datetime.now()
        current_slot = build_slot_from_timestamp(now)
        print(f"[调度] 已启用时间窗口策略（timezone={schedule_windows.timezone}）")
    else:
        first_boundary = next_half_hour_boundary(now)
        print(f"[调度] 等待下一个半小时边界：{first_boundary.strftime('%Y-%m-%d %H:%M:%S')}")
        sleep_until(first_boundary)
        current_slot = HalfHourSlot(
            start=first_boundary,
            end=first_boundary + timedelta(minutes=SLOT_MINUTES),
        )

    cycle_count = 0
    while True:
        if cycles > 0 and cycle_count >= cycles:
            print("[调度] 已达到设定 cycle 数，退出。")
            return

        if schedule_windows and not no_wait:
            now = datetime.now()
            if not is_time_in_schedule_windows(now, schedule_windows):
                next_start = next_window_start(now, schedule_windows)
                if next_start is None:
                    print("[调度] 时间窗口配置中未找到未来可执行时段，退出。")
                    return
                print(f"[调度] 当前不在可执行时段，等待到：{next_start.strftime('%Y-%m-%d %H:%M:%S')}")
                sleep_until(next_start)
                current_slot = build_slot_from_timestamp(datetime.now())

        if schedule_windows:
            triggers = random_triggers_for_slot_with_windows(current_slot, rng, schedule_windows)
        else:
            triggers = random_triggers_for_slot(current_slot, rng)

        if not no_wait:
            now_cutoff = datetime.now()
            triggers = [t for t in triggers if t > now_cutoff]

        readable = ", ".join(t.strftime("%H:%M:%S") for t in triggers) if triggers else "（本周期无可执行触发点）"
        print(
            f"[调度] 周期 {cycle_count + 1}: "
            f"{current_slot.start.strftime('%Y-%m-%d %H:%M:%S')} ~ "
            f"{current_slot.end.strftime('%Y-%m-%d %H:%M:%S')} | 随机抽检: {readable}"
        )

        for trigger_time in triggers:
            if not no_wait:
                sleep_until(trigger_time)
            run_single_check(
                root_dir=root_dir,
                check_time=trigger_time,
                stream_url=stream_url,
                toolchain=toolchain,
            )

        if not triggers and not no_wait:
            now = datetime.now()
            sleep_target = current_slot.end
            if schedule_windows and not is_time_in_schedule_windows(now, schedule_windows):
                next_start = next_window_start(now, schedule_windows)
                if next_start is None:
                    print("[调度] 时间窗口配置中未找到未来可执行时段，退出。")
                    return
                sleep_target = next_start
            if sleep_target > now:
                sleep_until(sleep_target)

        cycle_count += 1
        current_slot = HalfHourSlot(
            start=current_slot.end,
            end=current_slot.end + timedelta(minutes=SLOT_MINUTES),
        )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Phase 1 核心脚本：周期随机抽检 + 本地目录与占位文件生成"
    )
    parser.add_argument(
        "--root-dir",
        default=str(DEFAULT_ROOT_DIR),
        help=f"报告根目录，默认：{DEFAULT_ROOT_DIR}",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=None,
        help="随机种子（可选，用于复现调度结果）",
    )
    parser.add_argument(
        "--cycles",
        type=int,
        default=0,
        help="运行多少个调度周期后退出，0 表示持续运行",
    )
    parser.add_argument(
        "--slot-minutes",
        type=int,
        default=DEFAULT_SLOT_MINUTES,
        help=f"调度周期分钟数，默认：{DEFAULT_SLOT_MINUTES}",
    )
    parser.add_argument(
        "--tasks-per-slot",
        type=int,
        default=DEFAULT_TASKS_PER_SLOT,
        help=f"每周期随机抽检次数，默认：{DEFAULT_TASKS_PER_SLOT}",
    )
    parser.add_argument(
        "--clip-seconds",
        type=int,
        default=DEFAULT_CLIP_SECONDS,
        help=f"每次抓取切片时长（秒），默认：{DEFAULT_CLIP_SECONDS}",
    )
    parser.add_argument(
        "--no-wait",
        action="store_true",
        help="测试模式：不等待触发时刻，立即执行每个周期内的 2 次任务",
    )
    single_run_group = parser.add_mutually_exclusive_group()
    single_run_group.add_argument(
        "--once-at",
        default=None,
        help="仅执行一次抽检，时间格式：YYYY-MM-DD HH:MM[:SS]",
    )
    single_run_group.add_argument(
        "--download-once-now",
        action="store_true",
        help="立刻按当前时间执行一次抽检并生成 QC 文件。",
    )
    parser.add_argument(
        "--stream-url",
        default=None,
        help="直播流地址（可选）。提供后使用 yt-dlp 抓取 180 秒切片，否则生成占位视频。",
    )
    parser.add_argument(
        "--room-name",
        default="",
        help="直播间名称（可选）。设置后会写入报告，并作为文件名前缀。",
    )
    parser.add_argument(
        "--windows-file",
        default=None,
        help=(
            "时间窗口配置 JSON 文件（可选，仅调度模式生效）。"
            "示例：{\"daily_windows\":[\"12:00-14:00\",\"18:00-20:00\"],\"date_windows\":{}}"
        ),
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="仅执行环境诊断（工具链/写权限/网络连通），不启动调度。",
    )
    parser.add_argument(
        "--doctor-json",
        default=None,
        help="将诊断结果额外输出为 JSON 文件（可与 --doctor 一起用）。",
    )
    return parser.parse_args()


def parse_once_at(raw: str) -> datetime:
    fmt_candidates = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M")
    for fmt in fmt_candidates:
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    raise ValueError("`--once-at` 时间格式错误，应为 YYYY-MM-DD HH:MM[:SS]")


def main() -> None:
    global SLOT_MINUTES, TASKS_PER_SLOT, CLIP_SECONDS, ROOM_NAME, FILE_NAME_PREFIX

    args = parse_args()
    root_dir = Path(args.root_dir)
    toolchain = detect_toolchain()
    schedule_windows: ScheduleWindowsConfig | None = None

    if args.slot_minutes < 1:
        print("[参数] --slot-minutes 必须 >= 1")
        sys.exit(2)
    if args.tasks_per_slot < 1:
        print("[参数] --tasks-per-slot 必须 >= 1")
        sys.exit(2)
    if args.clip_seconds < 10:
        print("[参数] --clip-seconds 必须 >= 10")
        sys.exit(2)

    SLOT_MINUTES = int(args.slot_minutes)
    TASKS_PER_SLOT = int(args.tasks_per_slot)
    CLIP_SECONDS = int(args.clip_seconds)
    FILE_NAME_PREFIX = resolve_file_prefix(args.room_name, args.stream_url)
    # Report display keeps alias first; when alias is missing, fallback to room_id.
    ROOM_NAME = sanitize_room_name(args.room_name) or extract_room_id_from_stream_url(args.stream_url)

    if args.windows_file:
        windows_path = Path(args.windows_file)
        try:
            schedule_windows = load_schedule_windows(windows_path)
        except ValueError as exc:
            print(f"[参数] 时间窗口配置错误：{exc}")
            sys.exit(2)
        print(
            f"[配置] 已加载时间窗口文件：{windows_path} "
            f"(timezone={schedule_windows.timezone}, "
            f"daily={len(schedule_windows.daily_windows)}, "
            f"date={len(schedule_windows.date_windows)})"
        )

    print(
        f"[配置] 调度周期={SLOT_MINUTES} 分钟 | 每周期抽检={TASKS_PER_SLOT} 次 | "
        f"单次切片={CLIP_SECONDS} 秒 | 直播间名称={ROOM_NAME or '未设置'} | "
        f"文件前缀={FILE_NAME_PREFIX}"
    )

    if args.doctor or args.doctor_json:
        doctor_json_path = Path(args.doctor_json) if args.doctor_json else None
        ok = run_doctor_with_output(
            root_dir=root_dir,
            stream_url=args.stream_url,
            toolchain=toolchain,
            doctor_json_path=doctor_json_path,
        )
        sys.exit(0 if ok else 1)

    if args.stream_url:
        print(f"[自检] {probe_toolchain_message(toolchain)}")

    if args.once_at:
        if schedule_windows:
            print("[提示] 单次模式下将忽略 --windows-file（时间窗口仅对持续调度生效）。")
        check_time = parse_once_at(args.once_at)
        run_single_check(
            root_dir=root_dir,
            check_time=check_time,
            stream_url=args.stream_url,
            toolchain=toolchain,
        )
        return

    if args.download_once_now:
        if schedule_windows:
            print("[提示] 单次模式下将忽略 --windows-file（时间窗口仅对持续调度生效）。")
        run_single_check(
            root_dir=root_dir,
            check_time=datetime.now(),
            stream_url=args.stream_url,
            toolchain=toolchain,
        )
        return

    run_scheduler(
        root_dir=root_dir,
        seed=args.seed,
        cycles=args.cycles,
        no_wait=args.no_wait,
        stream_url=args.stream_url,
        toolchain=toolchain,
        schedule_windows=schedule_windows,
    )


if __name__ == "__main__":
    main()
