from __future__ import annotations

import json
import os
import re
import socket
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field


BASE_DIR = Path(__file__).resolve().parent
PHASE1_SCRIPT = BASE_DIR / "phase1_core.py"
DEFAULT_REPORT_ROOT = Path("E:/\u76f4\u64ad\u8d28\u68c0\u62a5\u544a")
RUNTIME_DIR = BASE_DIR / ".runtime"
FRONTEND_DIST_DIR = BASE_DIR / "frontend" / "dist"
SCHEDULE_REGEX = re.compile(r"随机抽检:\s*(.+)$")
CHECK_LINE_REGEX = re.compile(r"^\[抽检\]")
CONCLUSION_REGEX = re.compile(r"-\s*综合判定结论[:：]\s*(.+)")
CHECK_TIME_REGEX = re.compile(r"-\s*抽检时间[:：]\s*(.+)")
CAPTURE_STATUS_REGEX = re.compile(r"-\s*抓流状态[:：]\s*(.+)")
ROOM_NAME_REGEX = re.compile(r"-\s*直播间名称[:：]\s*(.+)")
SLOT_DATETIME_REGEX = re.compile(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}")
TIME_TOKEN_REGEX = re.compile(r"\b\d{2}:\d{2}:\d{2}\b")
WINDOWS_INVALID_PART_CHARS = set('<>:"|?*')
CHILD_OUTPUT_ENCODING = "utf-8"


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def ensure_runtime_dir() -> Path:
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    return RUNTIME_DIR


def normalize_root_dir(raw: str) -> Path:
    text = (raw or "").strip().strip('"')
    if not text:
        root = DEFAULT_REPORT_ROOT
    else:
        root = Path(text).expanduser()
        if not root.is_absolute():
            root = (BASE_DIR / root).resolve()

    if os.name == "nt":
        parts = root.parts
        for idx, part in enumerate(parts):
            # Windows drive part looks like "E:\\"; skip it.
            if idx == 0 and re.fullmatch(r"[A-Za-z]:\\", part):
                continue
            if any(ch in WINDOWS_INVALID_PART_CHARS for ch in part):
                raise ValueError(f"目录路径包含非法字符：{part}")

    return root


def pick_failure_hint(output_tail: list[str]) -> str:
    for line in reversed(output_tail):
        hint = line.strip()
        if not hint:
            continue
        if hint.startswith("[閰嶇疆]") or hint.startswith("[鎻愮ず]"):
            continue
        return hint
    return ""


def build_child_env() -> dict[str, str]:
    env = os.environ.copy()
    path_items = [item for item in (env.get("PATH") or "").split(os.pathsep) if item]

    py_exe_dir = str(Path(sys.executable).resolve().parent)
    py_scripts_dir = str(Path(py_exe_dir) / "Scripts")
    user_scripts_dir = str(Path.home() / "AppData" / "Roaming" / "Python" / "Scripts")
    project_tool_bin = str(BASE_DIR / "tools" / "bin")

    for extra in (py_exe_dir, py_scripts_dir, user_scripts_dir, project_tool_bin):
        if extra and extra not in path_items:
            path_items.insert(0, extra)

    env["PATH"] = os.pathsep.join(path_items)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def collect_latest_created_item(active_root: Path, before_reports: set[str], started_ts: float) -> dict[str, Any] | None:
    if not active_root.exists():
        return None

    reports = sorted(
        active_root.rglob("*_QC_Report.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:80]
    if not reports:
        return None

    # Prefer brand-new reports from this run; fallback to reports updated after this run starts.
    for report in reports:
        resolved_key = str(report.resolve())
        if resolved_key not in before_reports:
            content = report.read_text(encoding="utf-8", errors="replace")
            return parse_report_content(report, content)

    for report in reports:
        if report.stat().st_mtime >= started_ts - 1.0:
            content = report.read_text(encoding="utf-8", errors="replace")
            return parse_report_content(report, content)

    return None


def pick_directory_with_powershell() -> tuple[bool, str]:
    ps_script = (
        "Add-Type -AssemblyName System.Windows.Forms; "
        "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
        "$dialog.Description = '选择报告输出目录'; "
        "$dialog.ShowNewFolderButton = $true; "
        "if ($dialog.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { "
        "Write-Output $dialog.SelectedPath }"
    )
    try:
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-Command", ps_script],
            capture_output=True,
            text=True,
            encoding=CHILD_OUTPUT_ENCODING,
            errors="replace",
            timeout=120,
            check=False,
        )
    except Exception as exc:
        return False, f"PowerShell 目录选择器调用失败：{exc}"

    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip() or f"exit={completed.returncode}"
        return False, f"PowerShell 目录选择器失败：{detail}"

    lines = [line.strip() for line in (completed.stdout or "").splitlines() if line.strip()]
    return True, (lines[-1] if lines else "")


def parse_windows_text(items: list[str]) -> list[str]:
    validated: list[str] = []
    for raw in items:
        text = raw.strip()
        if not text:
            continue
        if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d-([01]?\d|2[0-3]):[0-5]\d", text):
            raise ValueError(f"时间窗口格式错误：{text}，应为 HH:MM-HH:MM")
        validated.append(text)
    return validated


class MonitorStartRequest(BaseModel):
    streamUrl: str = Field(min_length=8)
    rootDir: str = str(DEFAULT_REPORT_ROOT)
    intervalMinutes: int = Field(default=30, ge=1, le=180)
    checksPerInterval: int = Field(default=2, ge=1, le=10)
    clipMinutes: int = Field(default=3, ge=1, le=60)
    enableWindows: bool = False
    dailyWindows: list[str] = Field(default_factory=list)
    dateWindows: dict[str, list[str]] = Field(default_factory=dict)
    seed: int | None = None
    roomName: str = ""


class MonitorRunOnceRequest(BaseModel):
    streamUrl: str = Field(min_length=8)
    rootDir: str = str(DEFAULT_REPORT_ROOT)
    intervalMinutes: int = Field(default=30, ge=1, le=180)
    checksPerInterval: int = Field(default=2, ge=1, le=10)
    clipMinutes: int = Field(default=3, ge=1, le=60)
    seed: int | None = None
    roomName: str = ""


class MonitorManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.process: subprocess.Popen[str] | None = None
        self.process_thread: threading.Thread | None = None
        self.run_once_process: subprocess.Popen[str] | None = None
        self.pending_tasks = 0
        self.started_at: str | None = None
        self.stopped_at: str | None = None
        self.exit_code: int | None = None
        self.command: list[str] = []
        self.root_dir: str = str(DEFAULT_REPORT_ROOT)
        self.stream_url: str = ""
        self.last_message: str = ""
        self.logs: deque[str] = deque(maxlen=400)
        self.windows_file: Path | None = None
        self.backend_state: str = "idle"
        self.stop_requested = False
        self.room_name: str = ""
        self.run_once_running = False
        self.run_once_started_at: str | None = None
        self.run_once_finished_at: str | None = None
        self.run_once_exit_code: int | None = None
        self.run_once_stop_requested = False
        self.cycle_window_start: str | None = None
        self.cycle_window_end: str | None = None
        self.cycle_trigger_times: list[str] = []
        self.next_trigger_at: str | None = None

    def _reset_schedule_preview_locked(self) -> None:
        self.cycle_window_start = None
        self.cycle_window_end = None
        self.cycle_trigger_times = []
        self.next_trigger_at = None

    def _refresh_schedule_preview_locked(self) -> None:
        if not self.cycle_trigger_times:
            self.next_trigger_at = None
            return

        now = datetime.now()
        filtered: list[tuple[datetime, str]] = []
        for raw in self.cycle_trigger_times:
            try:
                dt = datetime.fromisoformat(raw)
            except ValueError:
                continue
            if dt >= now:
                filtered.append((dt, raw))

        filtered.sort(key=lambda item: item[0])
        self.cycle_trigger_times = [raw for _, raw in filtered]
        self.next_trigger_at = self.cycle_trigger_times[0] if self.cycle_trigger_times else None

    def _append_log(self, line: str) -> None:
        clean = line.rstrip("\n")
        if not clean:
            return
        with self._lock:
            self.logs.append(clean)
            self.last_message = clean

            schedule_match = SCHEDULE_REGEX.search(clean)
            if schedule_match:
                payload = schedule_match.group(1).strip()
                chunks = [item.strip() for item in payload.split(",") if item.strip()]
                self.pending_tasks = len(chunks)
                return

            if CHECK_LINE_REGEX.search(clean) and self.pending_tasks > 0:
                self.pending_tasks -= 1

    def is_running(self) -> bool:
        with self._lock:
            return self.process is not None and self.process.poll() is None

    def is_busy(self) -> bool:
        with self._lock:
            run_once_alive = self.run_once_process is not None and self.run_once_process.poll() is None
            monitor_alive = self.process is not None and self.process.poll() is None
            return self.run_once_running or run_once_alive or monitor_alive

    def mark_run_once_started(self, cmd: list[str], root_dir: str, stream_url: str, room_name: str) -> None:
        with self._lock:
            self.run_once_running = True
            self.run_once_started_at = now_iso()
            self.run_once_finished_at = None
            self.run_once_exit_code = None
            self.run_once_stop_requested = False
            self.backend_state = "run_once_running"
            self.command = cmd
            self.root_dir = root_dir
            self.stream_url = stream_url
            self.room_name = room_name
            self.pending_tasks = 1
            self._reset_schedule_preview_locked()
            line = f"[立即一次] 已启动：{self.run_once_started_at}"
            self.logs.append(line)
            self.last_message = line

    def attach_run_once_process(self, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            self.run_once_process = proc

    def append_run_once_log(self, line: str) -> None:
        clean = line.rstrip("\n")
        if not clean:
            return
        with self._lock:
            wrapped = f"[立即一次] {clean}"
            self.logs.append(wrapped)
            self.last_message = wrapped

    def mark_run_once_finished(self, return_code: int, output_tail: list[str], append_tail: bool = True) -> None:
        with self._lock:
            self.run_once_running = False
            self.run_once_finished_at = now_iso()
            self.run_once_exit_code = return_code
            self.run_once_process = None
            self.pending_tasks = 0
            stop_requested = self.run_once_stop_requested
            if stop_requested:
                self.backend_state = "stopped"
                self.run_once_stop_requested = False
            elif self.process is not None and self.process.poll() is None:
                self.backend_state = "running"
            else:
                self.backend_state = "idle" if return_code == 0 else "error"

            if append_tail:
                for line in output_tail[-20:]:
                    if line.strip():
                        self.logs.append(f"[立即一次] {line.strip()}")

            summary = (
                f"[立即一次] 已手动停止，退出码={return_code}"
                if stop_requested
                else f"[立即一次] 完成，退出码={return_code}"
            )
            self.logs.append(summary)
            self.last_message = summary

    def _consume_stdout(self) -> None:
        proc = self.process
        if proc is None or proc.stdout is None:
            return

        for line in proc.stdout:
            self._append_log(line)

        return_code = proc.wait()
        with self._lock:
            self.exit_code = return_code
            self.stopped_at = now_iso()
            if self.stop_requested:
                self.backend_state = "stopped"
            else:
                self.backend_state = "stopped" if return_code == 0 else "error"
            self.process = None
            self.process_thread = None
            self.pending_tasks = 0
            self.stop_requested = False

    def start(self, req: MonitorStartRequest) -> dict[str, Any]:
        with self._lock:
            if self.run_once_running:
                raise RuntimeError("当前“立即执行一次”正在运行，请稍后再启动连续监控。")
            if self.process and self.process.poll() is None:
                raise RuntimeError("监控任务已在运行中，请先停止后再启动。")

            windows_file: Path | None = None
            if req.enableWindows:
                daily_windows = parse_windows_text(req.dailyWindows)
                date_windows: dict[str, list[str]] = {}
                for day_key, windows in req.dateWindows.items():
                    try:
                        datetime.strptime(day_key, "%Y-%m-%d")
                    except ValueError as exc:
                        raise ValueError(f"日期窗口 key 无效：{day_key}（应为 YYYY-MM-DD）") from exc
                    date_windows[day_key] = parse_windows_text(windows)

                if not daily_windows and not date_windows:
                    raise ValueError("已启用时间窗口，但未提供 dailyWindows 或 dateWindows。")

                windows_payload = {
                    "timezone": "Asia/Shanghai",
                    "daily_windows": daily_windows,
                    "date_windows": date_windows,
                }
                windows_file = ensure_runtime_dir() / "schedule_windows.active.json"
                windows_file.write_text(
                    json.dumps(windows_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )

            cmd: list[str] = [
                sys.executable,
                str(PHASE1_SCRIPT),
                "--stream-url",
                req.streamUrl,
                "--root-dir",
                req.rootDir,
                "--slot-minutes",
                str(req.intervalMinutes),
                "--tasks-per-slot",
                str(req.checksPerInterval),
                "--clip-seconds",
                str(req.clipMinutes * 60),
            ]
            if req.seed is not None:
                cmd.extend(["--seed", str(req.seed)])
            if windows_file:
                cmd.extend(["--windows-file", str(windows_file)])
            if req.roomName.strip():
                cmd.extend(["--room-name", req.roomName.strip()])

            proc = subprocess.Popen(
                cmd,
                cwd=str(BASE_DIR),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding=CHILD_OUTPUT_ENCODING,
                errors="replace",
                bufsize=1,
                env=build_child_env(),
            )

            self.process = proc
            self.started_at = now_iso()
            self.stopped_at = None
            self.exit_code = None
            self.command = cmd
            self.root_dir = req.rootDir
            self.stream_url = req.streamUrl
            self.room_name = req.roomName.strip()
            self.pending_tasks = 0
            self.backend_state = "running"
            self.stop_requested = False
            self.last_message = "监控任务已启动"
            self.logs.clear()
            self._reset_schedule_preview_locked()

            self.run_once_started_at = None
            self.run_once_finished_at = None
            self.run_once_exit_code = None
            self.run_once_stop_requested = False
            self.run_once_process = None
            self.windows_file = windows_file
            self.process_thread = threading.Thread(target=self._consume_stdout, daemon=True)
            self.process_thread.start()

        return self.status()

    def stop(self) -> dict[str, Any]:
        proc: subprocess.Popen[str] | None
        run_once_proc: subprocess.Popen[str] | None
        with self._lock:
            proc = self.process
            run_once_proc = self.run_once_process

        monitor_alive = proc is not None and proc.poll() is None
        run_once_alive = run_once_proc is not None and run_once_proc.poll() is None

        if not monitor_alive and not run_once_alive:
            with self._lock:
                self.run_once_running = False
                self.backend_state = "idle"
                self.pending_tasks = 0
            return self.status()

        if run_once_alive and run_once_proc is not None:
            with self._lock:
                self.run_once_stop_requested = True
            run_once_proc.terminate()
            try:
                run_once_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                run_once_proc.kill()
                run_once_proc.wait(timeout=5)
            with self._lock:
                self.run_once_running = False
                self.run_once_finished_at = now_iso()
                self.run_once_exit_code = run_once_proc.returncode
                self.run_once_process = None
                self.pending_tasks = 0
                if not monitor_alive:
                    self.backend_state = "stopped"
                    self.last_message = "立即执行任务已停止"

        if not monitor_alive:
            return self.status()

        if proc is None:
            return self.status()

        with self._lock:
            self.stop_requested = True
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)

        with self._lock:
            self.exit_code = proc.returncode
            self.stopped_at = now_iso()
            self.backend_state = "stopped"
            self.pending_tasks = 0
            self.process = None
            self.process_thread = None
            self.last_message = "监控任务已停止"
        return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            running = self.process is not None and self.process.poll() is None
            effective_state = "run_once_running" if self.run_once_running else self.backend_state
            if running or self.run_once_running:
                backend_state = effective_state
            else:
                backend_state = effective_state if effective_state != "idle" else "idle"
            return {
                "running": running,
                "runOnceRunning": self.run_once_running,
                "backendState": backend_state,
                "pendingTasks": self.pending_tasks,
                "pid": self.process.pid if running and self.process else None,
                "startedAt": self.started_at,
                "stoppedAt": self.stopped_at,
                "exitCode": self.exit_code,
                "runOnceStartedAt": self.run_once_started_at,
                "runOnceFinishedAt": self.run_once_finished_at,
                "runOnceExitCode": self.run_once_exit_code,
                "rootDir": self.root_dir,
                "streamUrl": self.stream_url,
                "roomName": self.room_name,
                "command": self.command,
                "lastMessage": self.last_message,
                "recentLogs": list(self.logs)[-120:],
            }


manager = MonitorManager()
app = FastAPI(title="直播监控 Dashboard API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "timestamp": now_iso()}


@app.get("/api/anchor/preview")
def anchor_preview(room_id: str = Query(..., min_length=6)) -> dict[str, str]:
    tail = room_id[-4:]
    return {
        "nickname": f"\u4e3b\u64ad {tail}",
        "avatar": f"https://api.dicebear.com/9.x/thumbs/svg?seed={room_id}",
    }


@app.get("/api/system/disk")
def system_disk(path: str = Query(str(DEFAULT_REPORT_ROOT))) -> dict[str, Any]:
    target = Path(path)
    probe = target
    if not probe.exists():
        drive = target.drive
        if drive:
            probe = Path(f"{drive}\\")
        else:
            probe = Path(path[:3]) if len(path) >= 2 and path[1] == ":" else Path(".")
    if not probe.exists():
        raise HTTPException(status_code=404, detail=f"路径不存在：{path}")

    usage = shutil.disk_usage(probe)
    total_gb = usage.total / (1024**3)
    free_gb = usage.free / (1024**3)
    free_percent = 0.0 if usage.total == 0 else (usage.free / usage.total * 100.0)
    return {
        "path": probe.drive or str(probe),
        "totalGb": round(total_gb, 2),
        "freeGb": round(free_gb, 2),
        "freePercent": round(free_percent, 2),
    }


@app.post("/api/system/pick-directory")
def pick_directory() -> JSONResponse:
    ps_ok, ps_value = pick_directory_with_powershell()
    if ps_ok and ps_value:
        return JSONResponse(content={"ok": True, "path": ps_value, "source": "powershell"})

    tk_error = ""
    selected = ""
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(title="选择报告输出目录")
        root.destroy()
    except Exception as exc:
        tk_error = str(exc)

    if not selected:
        detail = "未选择目录"
        if not ps_ok:
            detail = f"{detail} (PowerShell: {ps_value}; tkinter: {tk_error or '不可用'})"
        return JSONResponse(status_code=400, content={"ok": False, "detail": detail})
    return JSONResponse(content={"ok": True, "path": selected, "source": "tkinter"})


@app.get("/api/monitor/status")
def monitor_status() -> dict[str, Any]:
    return manager.status()


@app.post("/api/monitor/start")
def monitor_start(payload: MonitorStartRequest) -> dict[str, Any]:
    try:
        normalized_root = normalize_root_dir(payload.rootDir)
        effective_payload = payload.model_copy(
            update={
                "rootDir": str(normalized_root),
                "roomName": payload.roomName.strip(),
            }
        )
        return manager.start(effective_payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"启动监控失败：{exc}") from exc


@app.post("/api/monitor/stop")
def monitor_stop() -> dict[str, Any]:
    return manager.stop()


@app.post("/api/monitor/run-once")
def monitor_run_once(payload: MonitorRunOnceRequest) -> dict[str, Any]:
    if manager.is_busy():
        raise HTTPException(status_code=409, detail="当前已有任务运行中，请先停止或等待结束后再执行“立即一次”。")

    try:
        normalized_root = normalize_root_dir(payload.rootDir)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"目录参数无效：{exc}") from exc

    root_dir_str = str(normalized_root)
    root = normalized_root
    before_reports: set[str] = set()
    if root.exists():
        before_reports = {str(path.resolve()) for path in root.rglob("*_QC_Report.md")}

    cmd = [
        sys.executable,
        str(PHASE1_SCRIPT),
        "--stream-url",
        payload.streamUrl,
        "--root-dir",
        root_dir_str,
        "--slot-minutes",
        str(payload.intervalMinutes),
        "--tasks-per-slot",
        str(payload.checksPerInterval),
        "--clip-seconds",
        str(payload.clipMinutes * 60),
        "--download-once-now",
    ]
    if payload.seed is not None:
        cmd.extend(["--seed", str(payload.seed)])
    room_name = payload.roomName.strip()
    if room_name:
        cmd.extend(["--room-name", room_name])

    timeout_seconds = payload.clipMinutes * 60 + 480
    started_ts = time.time()
    manager.mark_run_once_started(cmd=cmd, root_dir=root_dir_str, stream_url=payload.streamUrl, room_name=room_name)
    output_lines: list[str] = []

    def _reader_loop(proc: subprocess.Popen[str]) -> None:
        if proc.stdout is None:
            return
        for line in proc.stdout:
            clean = line.rstrip("\n")
            if not clean.strip():
                continue
            output_lines.append(clean)
            manager.append_run_once_log(clean)

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding=CHILD_OUTPUT_ENCODING,
            errors="replace",
            bufsize=1,
            env=build_child_env(),
        )
        manager.attach_run_once_process(proc)

        reader = threading.Thread(target=_reader_loop, args=(proc,), daemon=True)
        reader.start()
        try:
            return_code = proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            try:
                proc.wait(timeout=5)
            except Exception:
                pass
            reader.join(timeout=2)
            timeout_line = f"执行超时（>{timeout_seconds}s）"
            output_lines.append(timeout_line)
            manager.append_run_once_log(timeout_line)
            manager.mark_run_once_finished(return_code=124, output_tail=[timeout_line], append_tail=False)
            raise HTTPException(status_code=504, detail=f"立即执行超时（>{timeout_seconds}s）") from exc

        reader.join(timeout=5)
        completed = subprocess.CompletedProcess(args=cmd, returncode=return_code, stdout="\n".join(output_lines), stderr="")
    except HTTPException:
        raise
    except Exception as exc:
        manager.mark_run_once_finished(return_code=1, output_tail=[f"执行失败：{exc}"], append_tail=False)
        raise HTTPException(status_code=500, detail=f"立即执行失败：{exc}") from exc

    merged_lines = [line for line in (completed.stdout or "").splitlines() if line.strip()]
    output_tail = merged_lines[-30:]
    manager.mark_run_once_finished(return_code=completed.returncode, output_tail=output_tail, append_tail=False)
    latest_item = collect_latest_created_item(root, before_reports, started_ts)
    run_stage = "completed"
    if latest_item and latest_item.get("isPlaceholderVideo"):
        run_stage = "capture_failed"
    elif not latest_item and completed.returncode != 0:
        run_stage = "execution_failed"
    elif not latest_item:
        run_stage = "no_artifact"

    return {
        "ok": completed.returncode == 0,
        "returnCode": completed.returncode,
        "runStage": run_stage,
        "failureHint": pick_failure_hint(output_tail),
        "outputTail": output_tail,
        "latestInspection": latest_item,
        "resolvedRootDir": root_dir_str,
    }


def extract_line(pattern: re.Pattern[str], content: str, fallback: str = "") -> str:
    match = pattern.search(content)
    return match.group(1).strip() if match else fallback


def parse_report_content(report_path: Path, content: str) -> dict[str, Any]:
    check_time = extract_line(CHECK_TIME_REGEX, content, report_path.stem)
    conclusion = extract_line(CONCLUSION_REGEX, content, "未知")
    capture_status = extract_line(CAPTURE_STATUS_REGEX, content, "")
    room_name = extract_line(ROOM_NAME_REGEX, content, "")
    video_path = report_path.with_name(report_path.name.replace("_QC_Report.md", "_QC.mp4"))
    transcript_path = report_path.with_name(report_path.name.replace("_QC_Report.md", "_QC_Transcript.txt"))

    transcript_text = ""
    if transcript_path.exists():
        transcript_text = transcript_path.read_text(encoding="utf-8", errors="replace")
    else:
        block_match = re.search(r"## 逐字稿原文（简体）\s+```text\s+([\s\S]*?)```", content, flags=re.MULTILINE)
        if block_match:
            transcript_text = block_match.group(1).strip()

    video_url = (
        f"/api/media/file?path={video_path.as_posix()}"
        if video_path.exists()
        else ""
    )
    video_size = video_path.stat().st_size if video_path.exists() else 0
    return {
        "id": report_path.stem,
        "time": check_time,
        "title": report_path.stem.replace("_QC_Report", ""),
        "roomName": room_name,
        "conclusion": conclusion,
        "captureStatus": capture_status,
        "videoUrl": video_url,
        "videoSizeBytes": video_size,
        "isPlaceholderVideo": video_size > 0 and video_size <= 128,
        "reportMarkdown": content,
        "transcript": transcript_text,
        "reportPath": str(report_path),
        "videoPath": str(video_path) if video_path.exists() else "",
        "transcriptPath": str(transcript_path) if transcript_path.exists() else "",
        "updatedAt": datetime.fromtimestamp(report_path.stat().st_mtime).isoformat(timespec="seconds"),
    }


def collect_inspection_items(active_root: Path, limit: int) -> list[dict[str, Any]]:
    reports = sorted(
        active_root.rglob("*_QC_Report.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:limit]

    items: list[dict[str, Any]] = []
    for report in reports:
        content = report.read_text(encoding="utf-8", errors="replace")
        items.append(parse_report_content(report, content))
    return items


@app.get("/api/inspections")
def inspections(
    limit: int = Query(20, ge=1, le=200),
    root_dir: str | None = Query(default=None),
) -> dict[str, Any]:
    active_root = Path(root_dir) if root_dir else Path(manager.root_dir or DEFAULT_REPORT_ROOT)
    if not active_root.exists():
        return {"rootDir": str(active_root), "items": []}
    items = collect_inspection_items(active_root, limit=limit)
    return {"rootDir": str(active_root), "items": items}


@app.get("/api/media/file")
def media_file(path: str = Query(...)) -> FileResponse:
    decoded = Path(unquote(path))
    if not decoded.exists() or not decoded.is_file():
        raise HTTPException(status_code=404, detail=f"文件不存在：{decoded}")
    return FileResponse(decoded)


@app.on_event("shutdown")
def on_shutdown() -> None:
    try:
        manager.stop()
    except Exception:
        pass


if FRONTEND_DIST_DIR.exists():
    app.mount("/", StaticFiles(directory=str(FRONTEND_DIST_DIR), html=True), name="frontend")


def pick_free_port(preferred_port: int, max_tries: int = 20) -> int:
    for candidate in range(preferred_port, preferred_port + max_tries):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", candidate))
            except OSError:
                continue
        return candidate
    return preferred_port


if __name__ == "__main__":
    import argparse
    import uvicorn

    parser = argparse.ArgumentParser(description="Dashboard API server launcher")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    selected_port = pick_free_port(args.port)
    if selected_port != args.port:
        print(f"[Dashboard] 端口 {args.port} 已占用，自动切换到 {selected_port}")

    uvicorn.run(
        "dashboard_api:app",
        host=args.host,
        port=selected_port,
        reload=False,
    )

