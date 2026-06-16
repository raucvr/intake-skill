from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator

from .archive import archive_day, run_retention
from .asr import audio_files_for_day, run_asr
from .config import IntakeConfig
from .cron import DEFAULT_EMAIL_SCHEDULE_TIME, DEFAULT_SCHEDULE_TIME, validate_schedule_time
from .gmail_delivery import email_daily
from .postprocess import run_postprocess
from .sync import sync_voice_memos


SCHEDULER_STATE = "scheduler_state.json"
SCHEDULER_LOCK = "intake_scheduler.lock"


def state_path(repo_root: Path) -> Path:
    return repo_root / "logs" / SCHEDULER_STATE


def lock_path(repo_root: Path) -> Path:
    return repo_root / "logs" / SCHEDULER_LOCK


def _now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now()).isoformat(timespec="seconds")


def _read_state(path: Path) -> dict[str, object]:
    if not path.exists():
        return {"version": 1, "days": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {"version": 1, "days": {}, "state_error": "state file is not valid JSON"}
    if not isinstance(payload, dict):
        return {"version": 1, "days": {}, "state_error": "state file is not a JSON object"}
    payload.setdefault("version", 1)
    payload.setdefault("days", {})
    if not isinstance(payload["days"], dict):
        payload["days"] = {}
    return payload


def _write_state(path: Path, state: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _day_entry(state: dict[str, object], day: str) -> dict[str, object]:
    days = state.setdefault("days", {})
    if not isinstance(days, dict):
        state["days"] = {}
        days = state["days"]
    entry = days.setdefault(day, {})
    if not isinstance(entry, dict):
        days[day] = {}
        entry = days[day]
    return entry


def _job_entry(state: dict[str, object], day: str, job: str) -> dict[str, object]:
    entry = _day_entry(state, day)
    job_state = entry.setdefault(job, {})
    if not isinstance(job_state, dict):
        entry[job] = {}
        job_state = entry[job]
    return job_state


def _status(state: dict[str, object], day: str, job: str) -> str | None:
    value = _job_entry(state, day, job).get("status")
    return str(value) if value else None


def _process_done(state: dict[str, object], day: str) -> bool:
    return _status(state, day, "process") == "success"


def _email_done(state: dict[str, object], day: str) -> bool:
    return _status(state, day, "email") in {"sent", "planned"}


def _update_job(state: dict[str, object], day: str, job: str, status: str, summary: dict[str, object], now: datetime | None = None) -> None:
    job_state = _job_entry(state, day, job)
    attempts = int(job_state.get("attempts", 0) or 0)
    job_state.update(
        {
            "status": status,
            "attempts": attempts + 1,
            "last_attempt_at": _now_iso(now),
            "summary": _safe_summary(summary),
        }
    )
    if status in {"success", "sent", "planned"}:
        job_state["completed_at"] = _now_iso(now)
    else:
        job_state.pop("completed_at", None)


def _safe_summary(value: object) -> object:
    if isinstance(value, dict):
        safe: dict[str, object] = {}
        allowed = {
            "audio_count",
            "attachment_filename",
            "command",
            "counts",
            "day",
            "detected_languages",
            "dry_run",
            "empty_day_notice",
            "engine",
            "error",
            "from_email",
            "language_mode",
            "metadata_path",
            "output_dir",
            "output_path",
            "reason",
            "report_path",
            "row_count",
            "schedule_time",
            "status",
            "subject",
            "to",
            "transport",
        }
        for key, item in value.items():
            if key == "steps" and isinstance(item, list):
                safe[key] = [_safe_summary(step) for step in item]
            elif key == "counts" and isinstance(item, dict):
                safe[key] = {
                    str(count_key): count_value
                    for count_key, count_value in item.items()
                    if isinstance(count_value, int | float | str)
                }
            elif key in allowed:
                safe[key] = _safe_summary(item)
        return safe
    if isinstance(value, list):
        return [_safe_summary(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


def _pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@contextmanager
def scheduler_lock(repo_root: Path) -> Iterator[None]:
    path = lock_path(repo_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    while True:
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            break
        except FileExistsError:
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                pid = int(payload.get("pid", 0))
            except (OSError, ValueError, json.JSONDecodeError, TypeError):
                pid = 0
            if pid and _pid_is_running(pid):
                raise RuntimeError(f"scheduler lock is active for pid {pid}")
            path.unlink(missing_ok=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"pid": os.getpid(), "created_at": _now_iso()}, sort_keys=True))
        yield
    finally:
        path.unlink(missing_ok=True)


def _time_due(schedule_time: str, now: datetime, force: bool) -> bool:
    if force:
        return True
    hour, minute = validate_schedule_time(schedule_time)
    current = now.time()
    return (current.hour, current.minute) >= (hour, minute)


def _archive_dir_explicit_from_env() -> bool:
    return bool(os.environ.get("INTAKE_ARCHIVE_DIR"))


def _archive_step(config: IntakeConfig, day: str, archive_dir_explicit: bool) -> dict[str, object]:
    try:
        return archive_day(config.data_dir, day, config.archive_dir, dry_run=False, require_archive_parent=not archive_dir_explicit)
    except Exception as exc:
        return {"command": "archive-day", "status": "warning", "day": day, "error": str(exc), "archive_dir": str(config.archive_dir)}


def _retention_step(config: IntakeConfig, archive_summary: dict[str, object], now: datetime | None = None) -> dict[str, object]:
    if archive_summary.get("status") != "verified":
        return {"command": "retention", "status": "skipped", "reason": "archive did not verify"}
    return run_retention(config.data_dir, config.source_dir, config.archive_dir, config.repo_root / "logs", dry_run=False, now=now)


def run_day_pipeline(
    config: IntakeConfig,
    day: str,
    asr_engine: str = "mlx",
    postprocess_engine: str = "codex",
    asr_language: str = "auto",
    mock_text: str | None = None,
    dry_run_sync: bool = False,
    archive_dir_explicit: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    sync_summary = sync_voice_memos(config.source_dir, config.data_dir, dry_run=dry_run_sync, day=day, refresh_source=not dry_run_sync)
    if not audio_files_for_day(config.data_dir, day):
        skipped = {"command": "skip", "status": "skipped", "day": day, "reason": "no audio files for day", "audio_count": 0}
        return {"command": "run-day", "day": day, "steps": [sync_summary, skipped]}
    asr_summary = run_asr(config.data_dir, day, engine=asr_engine, mock_text=mock_text, language=asr_language)
    post_summary = run_postprocess(config.data_dir, day, engine=postprocess_engine)
    archive_summary = _archive_step(config, day, archive_dir_explicit or _archive_dir_explicit_from_env())
    retention_summary = _retention_step(config, archive_summary, now=now)
    return {"command": "run-day", "day": day, "steps": [sync_summary, asr_summary, post_summary, archive_summary, retention_summary]}


def _process_status(summary: dict[str, object]) -> str:
    steps = summary.get("steps")
    if isinstance(steps, list) and len(steps) > 1 and isinstance(steps[1], dict) and steps[1].get("command") == "skip":
        return "skipped"
    return "success"


def scheduled_run(
    config: IntakeConfig,
    day: str,
    to_email: str | None,
    from_email: str | None,
    token_path: Path,
    transport: str = "gmail-api",
    smtp_user: str | None = None,
    smtp_keychain_service: str | None = None,
    asr_engine: str = "mlx",
    postprocess_engine: str = "codex",
    asr_language: str = "auto",
    mock_text: str | None = None,
    process_after: str = DEFAULT_SCHEDULE_TIME,
    email_after: str = DEFAULT_EMAIL_SCHEDULE_TIME,
    force: bool = False,
    email_dry_run: bool = False,
    archive_dir_explicit: bool = False,
    now: datetime | None = None,
) -> dict[str, object]:
    current = now or datetime.now()
    path = state_path(config.repo_root)
    with scheduler_lock(config.repo_root):
        state = _read_state(path)
        steps: list[dict[str, object]] = []
        status = "ok"

        if _time_due(process_after, current, force):
            if _process_done(state, day):
                steps.append({"command": "process", "status": "skipped", "reason": "already processed", "day": day})
            else:
                try:
                    process_summary = run_day_pipeline(
                        config,
                        day,
                        asr_engine=asr_engine,
                        postprocess_engine=postprocess_engine,
                        asr_language=asr_language,
                        mock_text=mock_text,
                        archive_dir_explicit=archive_dir_explicit,
                        now=current,
                    )
                    process_status = _process_status(process_summary)
                    _update_job(state, day, "process", process_status, process_summary, now=now)
                    steps.append({"command": "process", "status": process_status, "summary": _safe_summary(process_summary)})
                except Exception as exc:
                    status = "error"
                    error_summary = {"command": "process", "status": "error", "day": day, "error": str(exc)}
                    _update_job(state, day, "process", "error", error_summary, now=now)
                    steps.append(error_summary)
        else:
            steps.append({"command": "process", "status": "skipped", "reason": f"not due until {process_after}", "day": day})

        if status != "error" and _time_due(email_after, current, force):
            if _email_done(state, day):
                steps.append({"command": "email", "status": "skipped", "reason": "already sent", "day": day})
            else:
                try:
                    email_summary = email_daily(
                        config.data_dir,
                        day,
                        to_email=to_email,
                        from_email=from_email,
                        token_path=token_path,
                        transport=transport,
                        smtp_user=smtp_user,
                        smtp_keychain_service=smtp_keychain_service,
                        dry_run=email_dry_run,
                        empty_day_notice=_status(state, day, "process") == "skipped",
                    )
                    email_status = str(email_summary.get("status", "unknown"))
                    _update_job(state, day, "email", email_status, email_summary, now=now)
                    steps.append({"command": "email", "status": email_status, "summary": _safe_summary(email_summary)})
                except Exception as exc:
                    status = "error"
                    error_summary = {"command": "email", "status": "error", "day": day, "error": str(exc)}
                    _update_job(state, day, "email", "error", error_summary, now=now)
                    steps.append(error_summary)
        elif status != "error":
            steps.append({"command": "email", "status": "skipped", "reason": f"not due until {email_after}", "day": day})

        state["updated_at"] = _now_iso(now)
        _write_state(path, state)

    return {
        "command": "scheduled-run",
        "status": status,
        "day": day,
        "force": force,
        "process_after": process_after,
        "email_after": email_after,
        "state_path": str(path),
        "steps": steps,
    }


def scheduler_status(repo_root: Path) -> dict[str, object]:
    path = state_path(repo_root)
    lock = lock_path(repo_root)
    state = _read_state(path)
    days = state.get("days") if isinstance(state.get("days"), dict) else {}
    latest_days = sorted(days.keys(), reverse=True)[:7] if isinstance(days, dict) else []
    lock_active = False
    lock_pid = None
    if lock.exists():
        try:
            payload = json.loads(lock.read_text(encoding="utf-8"))
            lock_pid = int(payload.get("pid", 0))
            lock_active = bool(lock_pid and _pid_is_running(lock_pid))
        except (OSError, ValueError, json.JSONDecodeError, TypeError):
            lock_active = True
    return {
        "state_path": str(path),
        "state_exists": path.exists(),
        "updated_at": state.get("updated_at"),
        "latest_days": latest_days,
        "lock_path": str(lock),
        "lock_exists": lock.exists(),
        "lock_active": lock_active,
        "lock_pid": lock_pid,
        "days": {day: days[day] for day in latest_days} if isinstance(days, dict) else {},
    }
