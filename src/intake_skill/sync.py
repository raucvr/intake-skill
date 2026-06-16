from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path


SUPPORTED_EXTENSIONS = {".m4a", ".qta"}
VOICE_MEMO_STAMP = re.compile(r"^(?P<date>\d{8}) (?P<time>\d{6})-[A-Za-z0-9]+")
DEFAULT_VOICE_MEMOS_SOURCE_SUFFIX = "Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings"
VOICE_MEMOS_APP_PATH = Path("/System/Applications/VoiceMemos.app")
VOICE_MEMOS_REFRESH_WAIT_SECONDS = 15


@dataclass(frozen=True)
class SyncItem:
    source: str
    destination: str
    action: str
    reason: str


def voice_memos_permission_message(source_dir: Path) -> str:
    return (
        f"cannot read Voice Memos source directory: {source_dir}. "
        "Grant Full Disk Access or Files and Folders access to the app/terminal running Intake Skill, then rerun sync."
    )


def check_source_readable(source_dir: Path) -> dict[str, object]:
    if not source_dir.exists():
        return {"exists": False, "readable": False, "error": None}
    try:
        _ = next(iter(source_dir.iterdir()), None)
    except PermissionError as exc:
        return {"exists": True, "readable": False, "error": voice_memos_permission_message(source_dir)}
    return {"exists": True, "readable": True, "error": None}


def ensure_source_readable(source_dir: Path) -> None:
    status = check_source_readable(source_dir)
    if status["exists"] and not status["readable"]:
        raise PermissionError(str(status["error"]))


def is_default_voice_memos_source(source_dir: Path) -> bool:
    normalized = str(source_dir.expanduser().resolve())
    return normalized.endswith(DEFAULT_VOICE_MEMOS_SOURCE_SUFFIX)


def refresh_voice_memos_source(source_dir: Path, wait_seconds: int = VOICE_MEMOS_REFRESH_WAIT_SECONDS) -> dict[str, object]:
    if os.environ.get("INTAKE_DISABLE_VOICE_MEMOS_REFRESH") == "1":
        return {"command": "refresh-source", "status": "skipped", "reason": "disabled by INTAKE_DISABLE_VOICE_MEMOS_REFRESH"}
    if not is_default_voice_memos_source(source_dir):
        return {"command": "refresh-source", "status": "skipped", "reason": "non-default source"}
    if not VOICE_MEMOS_APP_PATH.exists():
        return {"command": "refresh-source", "status": "warning", "reason": "VoiceMemos.app not found"}
    result = subprocess.run(
        ["open", str(VOICE_MEMOS_APP_PATH)],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        return {"command": "refresh-source", "status": "warning", "reason": result.stderr.strip() or "open failed"}
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    return {"command": "refresh-source", "status": "opened", "wait_seconds": wait_seconds}


def recording_timestamp(path: Path) -> datetime:
    match = VOICE_MEMO_STAMP.match(path.stem)
    if match:
        return datetime.strptime(f"{match.group('date')}{match.group('time')}", "%Y%m%d%H%M%S")
    return datetime.fromtimestamp(path.stat().st_mtime)


def recording_day(path: Path) -> str:
    return recording_timestamp(path).strftime("%Y%m%d")


def destination_for(source: Path, data_dir: Path) -> Path:
    stamp = recording_timestamp(source)
    day = stamp.strftime("%Y%m%d")
    name = f"{stamp.strftime('%Y%m%d_%H%M')}_watch.m4a"
    return data_dir / day / name


def discover_voice_memos(source_dir: Path) -> list[Path]:
    if not source_dir.exists():
        return []
    ensure_source_readable(source_dir)
    files = [path for path in source_dir.rglob("*") if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS]
    return sorted(files, key=lambda item: (recording_timestamp(item), str(item)))


def build_sync_plan(source_dir: Path, data_dir: Path, day: str | None = None) -> list[SyncItem]:
    items: list[SyncItem] = []
    for source in discover_voice_memos(source_dir):
        if day is not None and recording_day(source) != day:
            continue
        destination = destination_for(source, data_dir)
        if destination.exists():
            action = "skip"
            reason = "destination exists"
        elif source.suffix.lower() == ".qta":
            action = "convert"
            reason = "qta source requires m4a conversion"
        else:
            action = "copy"
            reason = "new m4a source"
        items.append(SyncItem(str(source), str(destination), action, reason))
    return items


def execute_sync_plan(plan: list[SyncItem], dry_run: bool = False) -> list[SyncItem]:
    if dry_run:
        return plan
    executed: list[SyncItem] = []
    for item in plan:
        if item.action == "skip":
            executed.append(item)
            continue
        source = Path(item.source)
        destination = Path(item.destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if item.action == "copy":
            shutil.copy2(source, destination)
        elif item.action == "convert":
            convert_qta_to_m4a(source, destination)
        else:
            raise ValueError(f"unknown sync action: {item.action}")
        executed.append(item)
    return executed


def convert_qta_to_m4a(source: Path, destination: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("syncing .qta files requires ffmpeg so the output is a real .m4a file")
    subprocess.run(
        [ffmpeg, "-y", "-i", str(source), "-c:a", "aac", str(destination)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def sync_voice_memos(
    source_dir: Path,
    data_dir: Path,
    dry_run: bool = False,
    day: str | None = None,
    refresh_source: bool = False,
) -> dict[str, object]:
    refresh_summary = refresh_voice_memos_source(source_dir) if refresh_source and not dry_run else None
    plan = build_sync_plan(source_dir, data_dir, day=day)
    execute_sync_plan(plan, dry_run=dry_run)
    counts = {"copy": 0, "convert": 0, "skip": 0}
    for item in plan:
        counts[item.action] = counts.get(item.action, 0) + 1
    return {
        "command": "sync",
        "dry_run": dry_run,
        "source_dir": str(source_dir),
        "data_dir": str(data_dir),
        "day": day,
        "counts": counts,
        "items": [asdict(item) for item in plan],
        "source_refresh": refresh_summary,
    }


def dumps_summary(summary: dict[str, object]) -> str:
    return json.dumps(summary, indent=2, sort_keys=True)
