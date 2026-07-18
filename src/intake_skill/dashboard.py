from __future__ import annotations

import json
import csv
import os
import secrets
import shutil
import signal
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, cast
from urllib.parse import urlparse

from .archive import DEFAULT_CLOUD_DAYS, DEFAULT_HOT_DAYS, archive_status, latest_cleanup_candidate_files, run_retention
from .asr import transcript_path
from .config import IntakeConfig, load_config
from .cron import CRON_MARKER, DEFAULT_SCHEDULE_TIME, cron_line, legacy_unmanaged_cron_lines, managed_cron_lines, read_current_crontab, remove_managed_cron, replace_managed_cron
from .dashboard_ui import DASHBOARD_HTML
from .launchd import launchd_status
from .scheduler import scheduler_status
from .sync import build_sync_plan
from .util import audio_duration_seconds as _probe_audio_duration
from .util import pid_is_running as _pid_is_running
from .util import validate_day


_AUDIO_DURATION_CACHE: dict[str, tuple[int, int, float | None]] = {}


def _audio_duration_seconds(path: Path) -> float | None:
    """Cache ffprobe results until the file's size or mtime changes."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = str(path)
    cached = _AUDIO_DURATION_CACHE.get(key)
    if cached is not None and cached[0] == stat.st_size and cached[1] == stat.st_mtime_ns:
        return cached[2]
    duration = _probe_audio_duration(path)
    _AUDIO_DURATION_CACHE[key] = (stat.st_size, stat.st_mtime_ns, duration)
    return duration


@dataclass(frozen=True)
class DashboardServer:
    host: str
    port: int
    url: str


def _mtime_iso(path: Path) -> str | None:
    if not path.exists():
        return None
    return datetime.fromtimestamp(path.stat().st_mtime).isoformat(timespec="seconds")


def _read_tail(path: Path, max_lines: int = 120) -> list[str]:
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return lines[-max_lines:]


def _text_chars(path: Path) -> int:
    if not path.exists():
        return 0
    return len(path.read_text(encoding="utf-8", errors="replace").strip())


def _int_value(value: object) -> int:
    if isinstance(value, int):
        return value
    if isinstance(value, float | str):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _float_value(value: object) -> float:
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def _next_daily_run(hour: int, minute: int, now: datetime | None = None) -> str:
    current = now or datetime.now()
    candidate = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= current:
        candidate += timedelta(days=1)
    return candidate.isoformat(timespec="seconds")


def _current_processes() -> list[dict[str, str]]:
    try:
        result = subprocess.run(["pgrep", "-fl", "intake_skill (scheduled-run|run-day|asr|postprocess)|codex exec|claude .*stream-json|mlx_qwen3_asr"], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    except OSError:
        return []
    processes: list[dict[str, str]] = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(maxsplit=1)
        if len(parts) == 2:
            processes.append({"pid": parts[0], "command": parts[1]})
    return processes


def _process_command(pid: int) -> str | None:
    result = subprocess.run(["ps", "-p", str(pid), "-o", "command="], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if result.returncode != 0:
        return None
    command = result.stdout.strip()
    return command or None


def _awake_pid_path(config: IntakeConfig) -> Path:
    return config.repo_root / "logs" / "intake_awake.pid"


def _read_awake_metadata(config: IntakeConfig) -> dict[str, object] | None:
    path = _awake_pid_path(config)
    if not path.exists():
        return None
    raw = path.read_text(encoding="utf-8").strip()
    try:
        metadata = json.loads(raw)
    except json.JSONDecodeError:
        try:
            return {"pid": int(raw), "command": ["caffeinate", "-i", "-s"], "legacy": True}
        except ValueError:
            path.unlink(missing_ok=True)
            return None
    if isinstance(metadata, dict):
        return dict(metadata)
    path.unlink(missing_ok=True)
    return None


def _is_expected_caffeinate(pid: int) -> bool:
    command = _process_command(pid)
    if command is None:
        return False
    return "caffeinate" in command and " -i" in f" {command}" and " -s" in f" {command}"


def _awake_status(config: IntakeConfig) -> dict[str, object]:
    path = _awake_pid_path(config)
    mode = "display may sleep, system stays awake"
    metadata = _read_awake_metadata(config)
    if metadata is None:
        return {"active": False, "pid": None, "mode": mode}
    pid_value = metadata.get("pid")
    if not isinstance(pid_value, int | str):
        path.unlink(missing_ok=True)
        return {"active": False, "pid": None, "mode": mode}
    pid = int(pid_value)
    if not _pid_is_running(pid) or not _is_expected_caffeinate(pid):
        path.unlink(missing_ok=True)
        return {"active": False, "pid": None, "mode": mode}
    return {"active": True, "pid": pid, "mode": mode}


def start_awake(config: IntakeConfig) -> dict[str, object]:
    current = _awake_status(config)
    if current["active"]:
        return {"ok": True, "changed": False, "awake": current}
    caffeinate = shutil.which("caffeinate")
    if not caffeinate:
        return {"ok": False, "error": "caffeinate command not found"}
    (config.repo_root / "logs").mkdir(parents=True, exist_ok=True)
    command = [caffeinate, "-i", "-s"]
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    metadata = {
        "pid": process.pid,
        "command": command,
        "started_at": datetime.now().isoformat(timespec="seconds"),
    }
    _awake_pid_path(config).write_text(json.dumps(metadata, indent=2, sort_keys=True), encoding="utf-8")
    return {"ok": True, "changed": True, "awake": _awake_status(config)}


def stop_awake(config: IntakeConfig) -> dict[str, object]:
    current = _awake_status(config)
    if not current["active"]:
        return {"ok": True, "changed": False, "awake": current}
    pid = _int_value(current.get("pid"))
    if not _is_expected_caffeinate(pid):
        _awake_pid_path(config).unlink(missing_ok=True)
        return {"ok": False, "error": "recorded pid is not the expected caffeinate process", "awake": _awake_status(config)}
    try:
        os.killpg(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    _awake_pid_path(config).unlink(missing_ok=True)
    return {"ok": True, "changed": True, "awake": _awake_status(config)}


def _validate_day(day: str) -> str:
    return validate_day(day)


def _is_day_directory(path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        validate_day(path.name)
    except ValueError:
        return False
    return True


def run_now(config: IntakeConfig) -> dict[str, object]:
    if _current_processes():
        return {"ok": False, "error": "intake is already running"}
    (config.repo_root / "logs").mkdir(parents=True, exist_ok=True)
    log_path = config.repo_root / "logs" / "intake_cron.log"
    python_path = config.repo_root / ".venv" / "bin" / "python"
    command = [str(python_path), "-m", "intake_skill", "run-day", "--asr-engine", "mlx", "--postprocess-engine", "codex"]
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"\n=== manual run started {datetime.now().isoformat(timespec='seconds')} day=today ===\n")
        process = subprocess.Popen(command, cwd=config.repo_root, stdout=log, stderr=subprocess.STDOUT)
    return {"ok": True, "pid": process.pid, "day": "today", "log_path": str(log_path)}


def cleanup_tmp(config: IntakeConfig) -> dict[str, object]:
    tmp_dir = config.repo_root / "tmp"
    if not tmp_dir.exists():
        return {"ok": True, "removed_entries": 0, "removed_bytes": 0}
    removed_entries = 0
    removed_bytes = 0
    for child in tmp_dir.iterdir():
        if child.is_dir():
            removed_bytes += sum(path.stat().st_size for path in child.rglob("*") if path.is_file())
            shutil.rmtree(child)
        else:
            removed_bytes += child.stat().st_size
            child.unlink()
        removed_entries += 1
    return {"ok": True, "removed_entries": removed_entries, "removed_bytes": removed_bytes}


def apply_retention(config: IntakeConfig) -> dict[str, object]:
    return {"ok": True, **run_retention(config.data_dir, config.source_dir, config.archive_dir, config.repo_root / "logs", dry_run=False)}


def open_archive_dir(config: IntakeConfig) -> dict[str, object]:
    if not config.archive_dir.exists():
        return {"ok": False, "error": f"archive directory does not exist: {config.archive_dir}"}
    subprocess.run(["open", str(config.archive_dir)], check=True)
    return {"ok": True, "path": str(config.archive_dir)}


def open_cleanup_candidates(config: IntakeConfig) -> dict[str, object]:
    latest = latest_cleanup_candidate_files(config.repo_root / "logs")
    path = latest.get("markdown_path") or latest.get("json_path")
    if not path:
        return {"ok": False, "error": "no Voice Memos cleanup candidate file exists yet"}
    subprocess.run(["open", str(path)], check=True)
    return {"ok": True, "path": str(path)}


def _tmp_status(config: IntakeConfig) -> dict[str, object]:
    tmp_dir = config.repo_root / "tmp"
    if not tmp_dir.exists():
        return {"exists": False, "entries": 0, "bytes": 0}
    entries = list(tmp_dir.iterdir())
    total_bytes = 0
    for entry in entries:
        if entry.is_dir():
            total_bytes += sum(path.stat().st_size for path in entry.rglob("*") if path.is_file())
        elif entry.is_file():
            total_bytes += entry.stat().st_size
    return {"exists": True, "entries": len(entries), "bytes": total_bytes}


def _log_summary(lines: list[str], running: bool) -> dict[str, object]:
    if running:
        status = "running"
    elif not lines:
        status = "not run yet"
    else:
        marker_index = next((index for index in range(len(lines) - 1, -1, -1) if lines[index].startswith("===")), -1)
        recent = lines[marker_index + 1 :] if marker_index >= 0 else lines[-80:]
        status = "needs review" if any(_looks_like_error(line) for line in recent) else "last log ok"
    last_marker = next((line for line in reversed(lines) if line.startswith("===")), None)
    if last_marker:
        marker_index = max(index for index, line in enumerate(lines) if line == last_marker)
        error_lines = lines[marker_index + 1 :]
    else:
        error_lines = lines
    last_error = next((line for line in reversed(error_lines) if _looks_like_error(line)), None)
    return {"status": status, "last_error": last_error, "last_marker": last_marker}


def _looks_like_error(line: str) -> bool:
    lowered = line.lower()
    return any(token in lowered for token in ["error", "traceback", "exception", "failed", "status\": \"error"])


def _transcript_stats(path: Path) -> dict[str, object]:
    if not path.exists():
        return {"exists": False, "rows": 0, "non_empty_rows": 0, "content_chars": 0}
    rows = 0
    non_empty = 0
    content_chars = 0
    with path.open(newline="", encoding="utf-8", errors="replace") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            content = row.get("content", "").strip()
            rows += 1
            content_chars += len(content)
            if content:
                non_empty += 1
    return {"exists": True, "rows": rows, "non_empty_rows": non_empty, "content_chars": content_chars}


def _generated_text_stats(directory: Path, day: str) -> dict[str, object]:
    daily_md = directory / f"daily_{day}.md"
    meetings_dir = directory / "meetings"
    meeting_files = sorted(meetings_dir.glob("*.md")) if meetings_dir.exists() else []
    meeting_chars = sum(_text_chars(path) for path in meeting_files)
    daily_chars = _text_chars(daily_md)
    return {
        "daily_md_chars": daily_chars,
        "meeting_md_chars": meeting_chars,
        "total_chars": daily_chars + meeting_chars,
    }


def _day_summaries(data_dir: Path, limit: int = 14) -> list[dict[str, object]]:
    if not data_dir.exists():
        return []
    days = sorted((path for path in data_dir.iterdir() if _is_day_directory(path)), key=lambda item: item.name, reverse=True)
    summaries: list[dict[str, object]] = []
    for directory in days[:limit]:
        day = directory.name
        audio_files = sorted(directory.glob("*.m4a"))
        durations = [_audio_duration_seconds(path) for path in audio_files]
        known_duration = [duration for duration in durations if duration is not None]
        meetings_dir = directory / "meetings"
        meeting_files = sorted(meetings_dir.glob("*.md")) if meetings_dir.exists() else []
        mtimes = [path.stat().st_mtime for path in directory.rglob("*") if path.is_file()]
        transcript = transcript_path(data_dir, day)
        transcript_stats = _transcript_stats(transcript)
        generated_text = _generated_text_stats(directory, day)
        transcript_chars = _int_value(transcript_stats.get("content_chars"))
        generated_chars = _int_value(generated_text.get("total_chars"))
        summaries.append(
            {
                "day": day,
                "audio_count": len(audio_files),
                "audio_duration_seconds": round(sum(known_duration), 3) if known_duration else None,
                "audio_duration_known": len(known_duration),
                "transcript": transcript_stats,
                "generated_text": generated_text,
                "total_text_chars": transcript_chars + generated_chars,
                "daily_md_exists": (directory / f"daily_{day}.md").exists(),
                "daily_html_exists": (directory / f"daily_{day}.html").exists(),
                "meeting_count": len(meeting_files),
                "latest_update": datetime.fromtimestamp(max(mtimes)).isoformat(timespec="seconds") if mtimes else None,
            }
        )
    return summaries


def _cron_status(config: IntakeConfig) -> dict[str, object]:
    try:
        current = read_current_crontab()
        error = None
    except Exception as exc:
        current = ""
        error = str(exc)
    expected = cron_line(config.repo_root)
    matching = managed_cron_lines(current, config.repo_root)
    legacy = legacy_unmanaged_cron_lines(current, config.repo_root)
    active = bool(matching)
    schedule_time = None
    next_run = None
    if matching:
        fields = matching[0].split()
        if len(fields) >= 2 and fields[0].isdigit() and fields[1].isdigit():
            minute = int(fields[0])
            hour = int(fields[1])
            schedule_time = f"{hour:02d}:{minute:02d}"
            next_run = _next_daily_run(hour, minute)
    return {
        "active": active,
        "error": error,
        "marker": CRON_MARKER,
        "expected_line": expected,
        "matching_lines": matching,
        "legacy_unmanaged_lines": legacy,
        "schedule_time": schedule_time,
        "next_run": next_run,
    }


def _sync_preview(config: IntakeConfig, day: str) -> dict[str, object]:
    try:
        plan = build_sync_plan(config.source_dir, config.data_dir, day=day)
        items = [asdict(item) for item in plan]
        counts = {"copy": 0, "convert": 0, "skip": 0}
        for item in plan:
            counts[item.action] = counts.get(item.action, 0) + 1
        return {"ok": True, "error": None, "counts": counts, "items": items}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "counts": {"copy": 0, "convert": 0, "skip": 0}, "items": []}


def collect_status(config: IntakeConfig | None = None, now: datetime | None = None) -> dict[str, object]:
    config = config or load_config()
    current = now or datetime.now()
    today = current.strftime("%Y%m%d")
    cron_log_path = config.repo_root / "logs" / "intake_cron.log"
    launchd_log_path = config.repo_root / "logs" / "intake_launchd.out.log"
    log_path = launchd_log_path if launchd_log_path.exists() else cron_log_path
    log_tail = _read_tail(log_path)
    processes = _current_processes()
    cron = _cron_status(config)
    launchd = launchd_status(config.repo_root)
    scheduler = scheduler_status(config.repo_root)
    days = _day_summaries(config.data_dir)
    totals = {
        "days": len(days),
        "audio_count": sum(_int_value(day.get("audio_count")) for day in days),
        "audio_duration_seconds": round(sum(_float_value(day.get("audio_duration_seconds")) for day in days), 3),
        "transcript_rows": sum(_int_value(cast(dict[str, object], day.get("transcript", {})).get("rows")) for day in days),
        "transcript_chars": sum(_int_value(cast(dict[str, object], day.get("transcript", {})).get("content_chars")) for day in days),
        "generated_text_chars": sum(_int_value(cast(dict[str, object], day.get("generated_text", {})).get("total_chars")) for day in days),
        "total_text_chars": sum(_int_value(day.get("total_text_chars")) for day in days),
    }
    return {
        "generated_at": current.isoformat(timespec="seconds"),
        "today": today,
        "paths": {
            "repo_root": str(config.repo_root),
            "source_dir": str(config.source_dir),
            "data_dir": str(config.data_dir),
            "archive_dir": str(config.archive_dir),
            "log_path": str(log_path),
            "cron_log_path": str(cron_log_path),
            "launchd_stdout_path": str(launchd_log_path),
            "launchd_stderr_path": str(config.repo_root / "logs" / "intake_launchd.err.log"),
        },
        "source": {
            "exists": config.source_dir.exists(),
            "sync_preview": _sync_preview(config, today),
        },
        "cron": cron,
        "launchd": launchd,
        "scheduler": scheduler,
        "runtime": {
            "running": bool(processes),
            "processes": processes,
        },
        "awake": _awake_status(config),
        "archive": archive_status(config.archive_dir, config.repo_root / "logs", DEFAULT_HOT_DAYS, DEFAULT_CLOUD_DAYS),
        "totals": totals,
        "log": {
            "exists": log_path.exists(),
            "latest_update": _mtime_iso(log_path),
            "tail": log_tail,
            "summary": _log_summary(log_tail, bool(processes)),
        },
        "tmp": _tmp_status(config),
        "days": days,
    }




class DashboardHandler(BaseHTTPRequestHandler):
    dashboard_config: ClassVar[IntakeConfig | None] = None
    dashboard_token: ClassVar[str] = ""

    def log_message(self, format: str, *args: object) -> None:
        return

    def _send(self, status: int, content_type: str, body: str, extra_headers: dict[str, str] | None = None) -> None:
        payload = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        try:
            self._handle_get()
        except ValueError as exc:
            self._send(400, "text/plain; charset=utf-8", f"bad request: {exc}\n")
        except Exception as exc:
            self._send(500, "text/plain; charset=utf-8", f"internal error: {exc}\n")

    def _handle_get(self) -> None:
        path = urlparse(self.path).path
        if path == "/":
            html = DASHBOARD_HTML.replace("__DASHBOARD_TOKEN__", self.dashboard_token)
            self._send(200, "text/html; charset=utf-8", html)
            return
        if path == "/api/status":
            self._send(200, "application/json; charset=utf-8", json.dumps(self.get_status(), indent=2, sort_keys=True))
            return
        if path == "/favicon.ico":
            self._send(204, "image/x-icon", "")
            return
        if path.startswith("/reports/") and path.endswith("/daily.html"):
            parts = [part for part in path.split("/") if part]
            if len(parts) == 3:
                day = _validate_day(parts[1])
                report = self._config().data_dir / day / f"daily_{day}.html"
                if report.exists():
                    self._send(
                        200,
                        "text/html; charset=utf-8",
                        report.read_text(encoding="utf-8", errors="replace"),
                        {
                            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src 'self' data:; base-uri 'none'; form-action 'none'",
                            "X-Content-Type-Options": "nosniff",
                        },
                    )
                    return
            self._send(404, "text/plain; charset=utf-8", "report not found\n")
            return
        self._send(404, "text/plain; charset=utf-8", "not found\n")

    def _json_payload(self) -> dict[str, object]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length).decode("utf-8") if length else ""
        if not raw:
            return {}
        payload = json.loads(raw)
        if isinstance(payload, dict):
            return dict(payload)
        raise ValueError("request body must be a JSON object")

    def _config(self) -> IntakeConfig:
        return self.dashboard_config or load_config()

    def get_status(self) -> dict[str, object]:
        return collect_status(self.dashboard_config)

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        host = self.headers.get("Host")
        if not host:
            return False
        return origin == f"http://{host}"

    def _authorized_post(self) -> bool:
        if not self._same_origin():
            return False
        token = self.headers.get("X-Intake-Dashboard-Token")
        return bool(token) and secrets.compare_digest(token, self.dashboard_token)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        if not path.startswith("/api/"):
            self._send(404, "application/json; charset=utf-8", json.dumps({"ok": False, "error": "not found"}))
            return
        if not self._authorized_post():
            self._send(403, "application/json; charset=utf-8", json.dumps({"ok": False, "error": "forbidden"}))
            return
        content_type = self.headers.get("Content-Type", "")
        if content_type and "application/json" not in content_type:
            self._send(415, "application/json; charset=utf-8", json.dumps({"ok": False, "error": "application/json required"}))
            return
        config = self._config()
        try:
            if path == "/api/run-now":
                payload = run_now(config)
            elif path == "/api/awake/start":
                payload = start_awake(config)
            elif path == "/api/awake/stop":
                payload = stop_awake(config)
            elif path == "/api/cron/schedule":
                form = self._json_payload()
                schedule_time = str(form.get("time", DEFAULT_SCHEDULE_TIME))
                payload = {"ok": True, **replace_managed_cron(config.repo_root, schedule_time=schedule_time)}
            elif path == "/api/cron/disable":
                payload = {"ok": True, **remove_managed_cron(config.repo_root)}
            elif path == "/api/tmp/cleanup":
                payload = cleanup_tmp(config)
            elif path == "/api/retention/apply":
                payload = apply_retention(config)
            elif path == "/api/archive/open":
                payload = open_archive_dir(config)
            elif path == "/api/cleanup-list/open":
                payload = open_cleanup_candidates(config)
            else:
                self._send(404, "application/json; charset=utf-8", json.dumps({"ok": False, "error": "not found"}))
                return
        except Exception as exc:
            self._send(400, "application/json; charset=utf-8", json.dumps({"ok": False, "error": str(exc)}))
            return
        self._send(200, "application/json; charset=utf-8", json.dumps(payload, indent=2, sort_keys=True))

    def do_OPTIONS(self) -> None:
        self._send(403, "application/json; charset=utf-8", json.dumps({"ok": False, "error": "forbidden"}))


def serve_dashboard(host: str = "127.0.0.1", port: int = 8765, config: IntakeConfig | None = None) -> DashboardServer:
    status_provider = (lambda: collect_status(config)) if config else collect_status

    class Handler(DashboardHandler):
        dashboard_config = config
        dashboard_token = secrets.token_urlsafe(32)

        def get_status(self) -> dict[str, object]:
            return status_provider()
    server = ThreadingHTTPServer((host, port), Handler)
    actual_host, actual_port = server.server_address[:2]
    url = f"http://{actual_host}:{actual_port}"
    print(f"Intake Skill Dashboard: {url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return DashboardServer(host=str(actual_host), port=int(actual_port), url=url)
