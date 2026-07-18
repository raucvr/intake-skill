from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path
from typing import Any

from .cron import (
    CRON_PATH,
    EMAIL_CRON_MARKER,
    CRON_MARKER,
    backup_path,
    managed_cron_lines,
    managed_email_cron_lines,
    read_current_crontab,
)


LAUNCHD_LABEL = "com.intake-skill.scheduler"
LAUNCHD_FILENAME = f"{LAUNCHD_LABEL}.plist"
DEFAULT_LAUNCHD_CATCHUP_DAYS = 3


def launch_agents_dir(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents"


def launchd_plist_path(home: Path | None = None) -> Path:
    return launch_agents_dir(home) / LAUNCHD_FILENAME


def _gui_domain(uid: int | None = None) -> str:
    return f"gui/{uid if uid is not None else os.getuid()}"


def build_program_arguments(
    repo_root: Path,
    to_email: str,
    from_email: str | None = None,
    transport: str = "gmail-api",
    smtp_user: str | None = None,
    postprocess_engine: str = "codex",
) -> list[str]:
    if not to_email:
        raise ValueError("install-launchd requires a recipient email address")
    if transport not in {"gmail-api", "smtp"}:
        raise ValueError("launchd email transport must be gmail-api or smtp")
    if transport == "smtp" and not smtp_user:
        raise ValueError("smtp launchd delivery requires smtp user")
    if postprocess_engine not in {"mock", "codex", "claude"}:
        raise ValueError("launchd postprocess engine must be mock, codex, or claude")
    args = [
        str(repo_root / ".venv" / "bin" / "python"),
        "-m",
        "intake_skill",
        "scheduled-run",
        "--date",
        "yesterday",
        "--catchup-days",
        str(DEFAULT_LAUNCHD_CATCHUP_DAYS),
        "--repo-root",
        str(repo_root),
        "--to",
        to_email,
        "--transport",
        transport,
        "--postprocess-engine",
        postprocess_engine,
    ]
    if smtp_user:
        args.extend(["--smtp-user", smtp_user])
    if from_email:
        args.extend(["--from-email", from_email])
    return args


def build_launchd_plist(
    repo_root: Path,
    to_email: str,
    from_email: str | None = None,
    transport: str = "gmail-api",
    smtp_user: str | None = None,
    postprocess_engine: str = "codex",
) -> dict[str, Any]:
    logs_dir = repo_root / "logs"
    return {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": build_program_arguments(repo_root, to_email, from_email=from_email, transport=transport, smtp_user=smtp_user, postprocess_engine=postprocess_engine),
        "WorkingDirectory": str(repo_root),
        "EnvironmentVariables": {"PATH": CRON_PATH},
        "RunAtLoad": True,
        "StartCalendarInterval": [
            {"Hour": 3, "Minute": 0},
            {"Hour": 8, "Minute": 0},
        ],
        "StandardOutPath": str(logs_dir / "intake_launchd.out.log"),
        "StandardErrorPath": str(logs_dir / "intake_launchd.err.log"),
    }


def plist_text(plist: dict[str, Any]) -> str:
    return plistlib.dumps(plist, sort_keys=True).decode("utf-8")


def _remove_managed_intake_cron(repo_root: Path, current: str) -> tuple[str, list[str]]:
    removed = [*managed_cron_lines(current, repo_root), *managed_email_cron_lines(current, repo_root)]
    removed_set = set(removed)
    preserved = [line for line in current.splitlines() if line not in removed_set]
    new_crontab = "\n".join(preserved).strip("\n")
    if new_crontab:
        new_crontab += "\n"
    return new_crontab, removed


def install_launchd(
    repo_root: Path,
    dry_run: bool,
    to_email: str | None,
    from_email: str | None = None,
    transport: str = "gmail-api",
    smtp_user: str | None = None,
    postprocess_engine: str = "codex",
    current_crontab: str | None = None,
    plist_path: Path | None = None,
) -> dict[str, object]:
    if not to_email:
        raise ValueError("install-launchd requires --to or INTAKE_GMAIL_TO")
    plist = build_launchd_plist(repo_root, to_email, from_email=from_email, transport=transport, smtp_user=smtp_user, postprocess_engine=postprocess_engine)
    path = plist_path or launchd_plist_path()
    current = (
        ("" if dry_run else read_current_crontab())
        if current_crontab is None
        else current_crontab
    )
    new_crontab, removed = _remove_managed_intake_cron(repo_root, current)
    cron_backup = backup_path(repo_root)
    summary: dict[str, object] = {
        "command": "install-launchd",
        "dry_run": dry_run,
        "label": LAUNCHD_LABEL,
        "plist_path": str(path),
        "program_arguments": plist["ProgramArguments"],
        "start_calendar_interval": plist["StartCalendarInterval"],
        "run_at_load": True,
        "to": to_email,
        "from_email": from_email,
        "transport": transport,
        "smtp_user": smtp_user,
        "postprocess_engine": postprocess_engine,
        "removed_cron_lines": removed,
        "cron_backup_path": str(cron_backup),
        "plist": plist_text(plist),
    }
    if dry_run:
        summary["new_crontab"] = new_crontab
        return summary

    repo_root.joinpath("logs").mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps(plist, sort_keys=True))

    domain = _gui_domain()
    subprocess.run(["launchctl", "bootout", domain, str(path)], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    subprocess.run(["launchctl", "bootstrap", domain, str(path)], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    subprocess.run(["launchctl", "enable", f"{domain}/{LAUNCHD_LABEL}"], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    cron_backup.parent.mkdir(parents=True, exist_ok=True)
    cron_backup.write_text(current, encoding="utf-8")
    subprocess.run(["crontab", "-"], input=new_crontab, text=True, check=True)
    return summary


def uninstall_launchd(repo_root: Path, dry_run: bool, plist_path: Path | None = None) -> dict[str, object]:
    path = plist_path or launchd_plist_path()
    summary: dict[str, object] = {
        "command": "uninstall-launchd",
        "dry_run": dry_run,
        "label": LAUNCHD_LABEL,
        "plist_path": str(path),
        "installed": path.exists(),
    }
    if dry_run:
        return summary
    domain = _gui_domain()
    subprocess.run(["launchctl", "bootout", domain, str(path)], check=False, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    path.unlink(missing_ok=True)
    return summary


def launchd_status(repo_root: Path, plist_path: Path | None = None) -> dict[str, object]:
    path = plist_path or launchd_plist_path()
    domain = _gui_domain()
    program_arguments: list[str] = []
    if path.exists():
        try:
            payload = plistlib.loads(path.read_bytes())
            args = payload.get("ProgramArguments", []) if isinstance(payload, dict) else []
            if isinstance(args, list):
                program_arguments = [str(arg) for arg in args]
        except (OSError, plistlib.InvalidFileException):
            program_arguments = []
    try:
        result = subprocess.run(
            ["launchctl", "print", f"{domain}/{LAUNCHD_LABEL}"],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        loaded = result.returncode == 0
        error = None if loaded else (result.stderr.strip() or result.stdout.strip() or None)
    except OSError as exc:
        loaded = False
        error = str(exc)
    return {
        "label": LAUNCHD_LABEL,
        "plist_path": str(path),
        "installed": path.exists(),
        "loaded": loaded,
        "domain": domain,
        "program_arguments": program_arguments,
        "stdout_path": str(repo_root / "logs" / "intake_launchd.out.log"),
        "stderr_path": str(repo_root / "logs" / "intake_launchd.err.log"),
        "error": error,
    }


def launchd_managed_cron_markers() -> tuple[str, str]:
    return (CRON_MARKER, EMAIL_CRON_MARKER)
