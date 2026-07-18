from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable

from . import __version__
from .archive import DEFAULT_CLOUD_DAYS, DEFAULT_HOT_DAYS, archive_day, run_retention
from .asr import ASR_ENGINES, run_asr
from .audio import make_sample_audio
from .config import DEFAULT_GMAIL_CREDENTIALS, DEFAULT_GMAIL_TOKEN, DEFAULT_SMTP_KEYCHAIN_SERVICE, DEFAULT_SOURCE_DIR, IntakeConfig, load_config
from .cron import append_cron, legacy_unmanaged_cron_lines, managed_cron_lines, managed_email_cron_lines, read_current_crontab, replace_managed_email_cron
from .dashboard import serve_dashboard
from .gmail_delivery import email_daily, gmail_auth, smtp_app_password_exists, store_smtp_app_password
from .launchd import install_launchd, launchd_status, uninstall_launchd
from .postprocess import POSTPROCESS_ENGINES, claude_agent_sdk_available, claude_auth_status, claude_cli_path, run_postprocess
from .scheduler import run_day_pipeline, scheduled_run, scheduler_status
from .sync import check_source_readable, sync_voice_memos
from .util import validate_day


def today() -> str:
    return datetime.now().strftime("%Y%m%d")


def resolve_day(value: str | None, now: datetime | None = None) -> str | None:
    if value is None:
        return None
    current = now or datetime.now()
    normalized = value.strip().lower()
    if normalized == "today":
        return current.strftime("%Y%m%d")
    if normalized == "yesterday":
        return (current - timedelta(days=1)).strftime("%Y%m%d")
    if len(normalized) == 8 and normalized.isdigit():
        try:
            validate_day(normalized)
        except ValueError:
            raise ValueError(f"date {normalized} is not a real calendar day; expected YYYYMMDD, today, or yesterday") from None
        return normalized
    raise ValueError("date must be YYYYMMDD, today, or yesterday")


def json_print(payload: dict[str, object]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=True))


def add_common_paths(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--source", default=None, help=f"Voice Memos source directory. Default: {DEFAULT_SOURCE_DIR}")
    parser.add_argument("--data-dir", default=None, help="Local intake data directory. Default: ./data")
    parser.add_argument("--repo-root", default=None, help="Repository root. Default: installed package repository root")
    parser.add_argument("--archive-dir", default=None, help="iCloud Drive archive directory. Default: ~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="intake-skill", description="Voice Memos intake CLI for AI agents")
    parser.add_argument("--version", action="version", version=f"intake-skill {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    doctor = subparsers.add_parser("doctor", help="Check local environment and paths")
    add_common_paths(doctor)

    sync = subparsers.add_parser("sync", help="Copy or convert Voice Memos into dated intake folders")
    add_common_paths(sync)
    sync.add_argument("--date", default=None, help="Limit sync to one day as YYYYMMDD, today, or yesterday")
    sync.add_argument("--dry-run", action="store_true", help="Plan sync without writing files")

    asr = subparsers.add_parser("asr", help="Transcribe one day of synced audio")
    add_common_paths(asr)
    asr.add_argument("--date", default="today", help="Day to transcribe as YYYYMMDD, today, or yesterday")
    asr.add_argument("--engine", choices=ASR_ENGINES, default="mlx")
    asr.add_argument("--language", default="auto", help="ASR language hint: auto or a Qwen language name/code such as Chinese, English, or Japanese")
    asr.add_argument("--mock-text", default=None, help="Use this exact content for each mock transcript row")

    post = subparsers.add_parser("postprocess", help="Generate daily reports from a transcript")
    add_common_paths(post)
    post.add_argument("--date", default="today", help="Day to postprocess as YYYYMMDD, today, or yesterday")
    post.add_argument("--engine", choices=POSTPROCESS_ENGINES, default="codex")

    run_day = subparsers.add_parser("run-day", help="Run sync, ASR, and postprocess for one day")
    add_common_paths(run_day)
    run_day.add_argument("--date", default="today", help="Day to process as YYYYMMDD, today, or yesterday")
    run_day.add_argument("--asr-engine", choices=ASR_ENGINES, default="mlx")
    run_day.add_argument("--asr-language", default="auto", help="ASR language hint: auto or a Qwen language name/code such as Chinese, English, or Japanese")
    run_day.add_argument("--postprocess-engine", choices=POSTPROCESS_ENGINES, default="codex")
    run_day.add_argument("--mock-text", default=None, help="Use this exact content for mock ASR during run-day")
    run_day.add_argument("--dry-run-sync", action="store_true", help="Plan sync only; ASR and postprocess still run against existing data")

    archive = subparsers.add_parser("archive-day", help="Archive one processed day to iCloud Drive")
    add_common_paths(archive)
    archive.add_argument("--date", default="today", help="Day to archive as YYYYMMDD, today, or yesterday")
    archive.add_argument("--dry-run", action="store_true", help="Plan archive without writing files")

    retention = subparsers.add_parser("retention", help="Apply or preview local/cloud audio retention")
    add_common_paths(retention)
    mode = retention.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true", help="Plan retention without deleting files")
    mode.add_argument("--apply", action="store_true", help="Delete eligible local audio and expired cloud archives")
    retention.add_argument("--hot-days", type=int, default=DEFAULT_HOT_DAYS, help="Local audio hot retention days")
    retention.add_argument("--cloud-days", type=int, default=DEFAULT_CLOUD_DAYS, help="Cloud archive retention days")

    cron = subparsers.add_parser("install-cron", help="Set up the optional nightly run")
    add_common_paths(cron)
    cron.add_argument("--dry-run", action="store_true")

    gmail = subparsers.add_parser("gmail-auth", help="Authorize Gmail sending for Daily Intake delivery")
    gmail.add_argument("--credentials", default=None, help=f"OAuth desktop credentials JSON. Default: {DEFAULT_GMAIL_CREDENTIALS}")
    gmail.add_argument("--token", default=None, help=f"OAuth token output path. Default: {DEFAULT_GMAIL_TOKEN}")

    email = subparsers.add_parser("email-daily", help="Send one Daily Intake HTML report through Gmail")
    add_common_paths(email)
    email.add_argument("--date", default="today", help="Day to email as YYYYMMDD, today, or yesterday")
    email.add_argument("--to", default=None, help="Recipient email address. Default: INTAKE_GMAIL_TO")
    email.add_argument("--from-email", default=None, help="From header. Default: INTAKE_GMAIL_FROM or recipient")
    email.add_argument("--token", default=None, help=f"OAuth token path. Default: {DEFAULT_GMAIL_TOKEN}")
    email.add_argument("--transport", choices=["gmail-api", "smtp"], default="gmail-api", help="Email transport. Default: gmail-api")
    email.add_argument("--smtp-user", default=None, help="Gmail SMTP login email. Default: INTAKE_SMTP_USER")
    email.add_argument("--smtp-keychain-service", default=DEFAULT_SMTP_KEYCHAIN_SERVICE, help="macOS Keychain service for the SMTP app password")
    email.add_argument("--dry-run", action="store_true", help="Plan the email without calling Gmail")
    email.add_argument("--notify-empty", action="store_true", help="If the daily HTML is missing, send a no-recordings notice instead of skipping")

    smtp = subparsers.add_parser("smtp-auth", help="Store a Gmail SMTP app password in macOS Keychain")
    smtp.add_argument("--user", required=True, help="Gmail address that owns the app password")
    smtp.add_argument("--keychain-service", default=DEFAULT_SMTP_KEYCHAIN_SERVICE, help="macOS Keychain service name")
    smtp.add_argument("--password-stdin", action="store_true", help="Read the app password from stdin")

    email_cron = subparsers.add_parser("install-email-cron", help="Set up the optional 08:00 Daily Intake email")
    add_common_paths(email_cron)
    email_cron.add_argument("--to", default=None, help="Recipient email address. Default: INTAKE_GMAIL_TO")
    email_cron.add_argument("--from-email", default=None, help="From header. Default: INTAKE_GMAIL_FROM or recipient")
    email_cron.add_argument("--transport", choices=["gmail-api", "smtp"], default="gmail-api", help="Email transport. Default: gmail-api")
    email_cron.add_argument("--smtp-user", default=None, help="Gmail SMTP login email. Default: INTAKE_SMTP_USER")
    email_cron_mode = email_cron.add_mutually_exclusive_group(required=True)
    email_cron_mode.add_argument("--dry-run", action="store_true")
    email_cron_mode.add_argument("--apply", action="store_true")

    scheduled = subparsers.add_parser("scheduled-run", help="Run missed/due background process and email jobs")
    add_common_paths(scheduled)
    scheduled.add_argument("--date", default="yesterday", help="Day to process/email as YYYYMMDD, today, or yesterday")
    scheduled.add_argument("--catchup-days", type=int, default=3, help="Process this many trailing days ending at --date; 1 disables the multi-day window")
    scheduled.add_argument("--process-after", default="03:00", help="Local time after which processing is due")
    scheduled.add_argument("--email-after", default="08:00", help="Local time after which email delivery is due")
    scheduled.add_argument("--force", action="store_true", help="Bypass schedule time gates while preserving per-day idempotency")
    scheduled.add_argument("--asr-engine", choices=ASR_ENGINES, default="mlx")
    scheduled.add_argument("--asr-language", default="auto")
    scheduled.add_argument("--postprocess-engine", choices=POSTPROCESS_ENGINES, default="codex")
    scheduled.add_argument("--mock-text", default=None)
    scheduled.add_argument("--to", default=None, help="Recipient email address. Default: INTAKE_GMAIL_TO")
    scheduled.add_argument("--from-email", default=None, help="From header. Default: INTAKE_GMAIL_FROM or recipient")
    scheduled.add_argument("--token", default=None, help=f"OAuth token path. Default: {DEFAULT_GMAIL_TOKEN}")
    scheduled.add_argument("--transport", choices=["gmail-api", "smtp"], default="gmail-api")
    scheduled.add_argument("--smtp-user", default=None, help="Gmail SMTP login email. Default: INTAKE_SMTP_USER")
    scheduled.add_argument("--smtp-keychain-service", default=DEFAULT_SMTP_KEYCHAIN_SERVICE)
    scheduled.add_argument("--email-dry-run", action="store_true", help="Plan due email without calling Gmail")

    launchd = subparsers.add_parser("install-launchd", help="Install the LaunchAgent scheduler")
    add_common_paths(launchd)
    launchd.add_argument("--to", default=None, help="Recipient email address. Default: INTAKE_GMAIL_TO")
    launchd.add_argument("--from-email", default=None, help="From header. Default: INTAKE_GMAIL_FROM or recipient")
    launchd.add_argument("--transport", choices=["gmail-api", "smtp"], default="gmail-api")
    launchd.add_argument("--smtp-user", default=None, help="Gmail SMTP login email. Default: INTAKE_SMTP_USER")
    launchd.add_argument("--postprocess-engine", choices=POSTPROCESS_ENGINES, default="codex")
    launchd_mode = launchd.add_mutually_exclusive_group(required=True)
    launchd_mode.add_argument("--dry-run", action="store_true")
    launchd_mode.add_argument("--apply", action="store_true")

    launchd_status_parser = subparsers.add_parser("scheduler-status", help="Show LaunchAgent and scheduler state")
    add_common_paths(launchd_status_parser)

    uninstall = subparsers.add_parser("uninstall-launchd", help="Remove the LaunchAgent scheduler")
    add_common_paths(uninstall)
    uninstall_mode = uninstall.add_mutually_exclusive_group(required=True)
    uninstall_mode.add_argument("--dry-run", action="store_true")
    uninstall_mode.add_argument("--apply", action="store_true")

    dashboard = subparsers.add_parser("dashboard", help="Serve a local read-only monitoring dashboard")
    add_common_paths(dashboard)
    dashboard.add_argument("--host", default="127.0.0.1", help="Dashboard bind host")
    dashboard.add_argument("--port", type=int, default=8765, help="Dashboard port")

    sample = subparsers.add_parser("make-sample-audio", help="Create synthetic sample audio with no private content")
    add_common_paths(sample)
    sample.add_argument("--output", default="examples/sample.wav")
    sample.add_argument("--seconds", type=float, default=10.0)
    return parser


def _archive_dir_explicit(args: argparse.Namespace) -> bool:
    return bool(getattr(args, "archive_dir", None) or os.environ.get("INTAKE_ARCHIVE_DIR"))


def doctor_payload(source: str | None = None, data_dir: str | None = None, repo_root: str | None = None, archive_dir: str | None = None) -> dict[str, object]:
    config = load_config(source, data_dir, repo_root, archive_dir)
    data_parent = config.data_dir if config.data_dir.exists() else config.data_dir.parent
    archive_parent = config.archive_dir if config.archive_dir.exists() else config.archive_dir.parent
    source_access = check_source_readable(config.source_dir)
    launch = launchd_status(config.repo_root)
    scheduler = scheduler_status(config.repo_root)
    claude_status = claude_auth_status()
    launch_args = launch.get("program_arguments", [])
    launch_smtp_user = None
    if isinstance(launch_args, list) and "--smtp-user" in launch_args:
        index = launch_args.index("--smtp-user")
        if index + 1 < len(launch_args):
            launch_smtp_user = str(launch_args[index + 1])
    smtp_user_for_check = config.smtp_user or launch_smtp_user
    try:
        crontab = read_current_crontab()
        legacy_cron_count = len(managed_cron_lines(crontab, config.repo_root)) + len(managed_email_cron_lines(crontab, config.repo_root)) + len(legacy_unmanaged_cron_lines(crontab, config.repo_root))
        crontab_error = None
    except Exception as exc:
        legacy_cron_count = 0
        crontab_error = str(exc)
    checks = {
        "source_exists": config.source_dir.exists(),
        "source_readable": bool(source_access["readable"]),
        "source_is_voice_memos_default": str(config.source_dir) == str(Path(DEFAULT_SOURCE_DIR).expanduser().resolve()),
        "data_parent_exists": data_parent.exists(),
        "archive_parent_exists": archive_parent.exists(),
        "archive_dir_exists": config.archive_dir.exists(),
        "gmail_to_configured": bool(config.gmail_to),
        "gmail_credentials_exists": config.gmail_credentials.exists(),
        "gmail_token_exists": config.gmail_token.exists(),
        "smtp_app_password_exists": smtp_app_password_exists(smtp_user_for_check, config.smtp_keychain_service),
        "launchd_installed": bool(launch["installed"]),
        "launchd_loaded": bool(launch["loaded"]),
        "scheduler_state_exists": bool(scheduler["state_exists"]),
        "legacy_cron_lines": legacy_cron_count,
        "ffmpeg_available": shutil.which("ffmpeg") is not None,
        "say_available": shutil.which("say") is not None,
        "codex_available": shutil.which("codex") is not None,
        "claude_agent_sdk_available": claude_agent_sdk_available(),
        "claude_cli_available": claude_cli_path() is not None,
        "claude_logged_in": bool(claude_status["logged_in"]),
    }
    return {
        "command": "doctor",
        "status": "ok" if checks["data_parent_exists"] and checks["archive_parent_exists"] and checks["source_readable"] else "warning",
        "repo_root": str(config.repo_root),
        "source_dir": str(config.source_dir),
        "source_error": source_access["error"],
        "data_dir": str(config.data_dir),
        "archive_dir": str(config.archive_dir),
        "gmail_credentials": str(config.gmail_credentials),
        "gmail_token": str(config.gmail_token),
        "launchd": launch,
        "scheduler": scheduler,
        "claude": claude_status,
        "crontab_error": crontab_error,
        "checks": checks,
    }


def _require_day(args: argparse.Namespace, command: str) -> str:
    day = resolve_day(args.date)
    if day is None:
        raise ValueError(f"{command} requires a day")
    return day


def _cmd_doctor(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return doctor_payload(args.source, args.data_dir, args.repo_root, args.archive_dir)


def _cmd_sync(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return sync_voice_memos(config.source_dir, config.data_dir, dry_run=args.dry_run, day=resolve_day(args.date))


def _cmd_asr(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return run_asr(config.data_dir, _require_day(args, "asr"), engine=args.engine, mock_text=args.mock_text, language=args.language)


def _cmd_postprocess(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return run_postprocess(config.data_dir, _require_day(args, "postprocess"), engine=args.engine)


def _cmd_run_day(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return run_day_pipeline(
        config,
        _require_day(args, "run-day"),
        asr_engine=args.asr_engine,
        postprocess_engine=args.postprocess_engine,
        asr_language=args.asr_language,
        mock_text=args.mock_text,
        dry_run_sync=args.dry_run_sync,
        archive_dir_explicit=_archive_dir_explicit(args),
    )


def _cmd_archive_day(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return archive_day(config.data_dir, _require_day(args, "archive-day"), config.archive_dir, dry_run=args.dry_run, require_archive_parent=not _archive_dir_explicit(args))


def _cmd_retention(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return run_retention(
        config.data_dir,
        config.source_dir,
        config.archive_dir,
        config.repo_root / "logs",
        dry_run=not args.apply,
        hot_days=args.hot_days,
        cloud_days=args.cloud_days,
    )


def _cmd_install_cron(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return append_cron(config.repo_root, dry_run=args.dry_run)


def _cmd_install_email_cron(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return replace_managed_email_cron(
        config.repo_root,
        dry_run=args.dry_run,
        to_email=args.to or config.gmail_to,
        from_email=args.from_email or config.gmail_from,
        transport=args.transport,
        smtp_user=args.smtp_user or config.smtp_user,
    )


def _cmd_gmail_auth(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    credentials = Path(args.credentials).expanduser().resolve() if args.credentials else config.gmail_credentials
    token = Path(args.token).expanduser().resolve() if args.token else config.gmail_token
    return gmail_auth(credentials, token)


def _cmd_smtp_auth(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    if not args.password_stdin:
        raise ValueError("smtp-auth requires --password-stdin")
    password = sys.stdin.read()
    return store_smtp_app_password(args.user, password, args.keychain_service)


def _cmd_email_daily(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    token = Path(args.token).expanduser().resolve() if args.token else config.gmail_token
    return email_daily(
        config.data_dir,
        _require_day(args, "email-daily"),
        to_email=args.to or config.gmail_to,
        from_email=args.from_email or config.gmail_from,
        token_path=token,
        transport=args.transport,
        smtp_user=args.smtp_user or config.smtp_user,
        smtp_keychain_service=args.smtp_keychain_service or config.smtp_keychain_service,
        dry_run=args.dry_run,
        empty_day_notice=args.notify_empty,
    )


def _cmd_scheduled_run(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    token = Path(args.token).expanduser().resolve() if args.token else config.gmail_token
    return scheduled_run(
        config,
        _require_day(args, "scheduled-run"),
        to_email=args.to or config.gmail_to,
        from_email=args.from_email or config.gmail_from,
        token_path=token,
        transport=args.transport,
        smtp_user=args.smtp_user or config.smtp_user,
        smtp_keychain_service=args.smtp_keychain_service or config.smtp_keychain_service,
        asr_engine=args.asr_engine,
        postprocess_engine=args.postprocess_engine,
        asr_language=args.asr_language,
        mock_text=args.mock_text,
        process_after=args.process_after,
        email_after=args.email_after,
        force=args.force,
        email_dry_run=args.email_dry_run,
        archive_dir_explicit=_archive_dir_explicit(args),
        catchup_days=args.catchup_days,
    )


def _cmd_install_launchd(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return install_launchd(
        config.repo_root,
        dry_run=args.dry_run,
        to_email=args.to or config.gmail_to,
        from_email=args.from_email or config.gmail_from,
        transport=args.transport,
        smtp_user=args.smtp_user or config.smtp_user,
        postprocess_engine=args.postprocess_engine,
    )


def _cmd_scheduler_status(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return {
        "command": "scheduler-status",
        "launchd": launchd_status(config.repo_root),
        "scheduler": scheduler_status(config.repo_root),
    }


def _cmd_uninstall_launchd(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return uninstall_launchd(config.repo_root, dry_run=args.dry_run)


def _cmd_dashboard(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    server = serve_dashboard(args.host, args.port, config=config)
    return {"command": "dashboard", "url": server.url}


def _cmd_make_sample_audio(config: IntakeConfig, args: argparse.Namespace) -> dict[str, object]:
    return make_sample_audio(Path(args.output).expanduser().resolve(), seconds=args.seconds)


CommandHandler = Callable[[IntakeConfig, argparse.Namespace], dict[str, object]]


COMMAND_HANDLERS: dict[str, CommandHandler] = {
    "doctor": _cmd_doctor,
    "sync": _cmd_sync,
    "asr": _cmd_asr,
    "postprocess": _cmd_postprocess,
    "run-day": _cmd_run_day,
    "archive-day": _cmd_archive_day,
    "retention": _cmd_retention,
    "install-cron": _cmd_install_cron,
    "install-email-cron": _cmd_install_email_cron,
    "gmail-auth": _cmd_gmail_auth,
    "smtp-auth": _cmd_smtp_auth,
    "email-daily": _cmd_email_daily,
    "scheduled-run": _cmd_scheduled_run,
    "install-launchd": _cmd_install_launchd,
    "scheduler-status": _cmd_scheduler_status,
    "uninstall-launchd": _cmd_uninstall_launchd,
    "dashboard": _cmd_dashboard,
    "make-sample-audio": _cmd_make_sample_audio,
}


def run(args: argparse.Namespace) -> dict[str, object]:
    handler = COMMAND_HANDLERS.get(args.command)
    if handler is None:
        raise ValueError(f"unsupported command: {args.command}")
    config = load_config(
        getattr(args, "source", None),
        getattr(args, "data_dir", None),
        getattr(args, "repo_root", None),
        getattr(args, "archive_dir", None),
    )
    return handler(config, args)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        json_print(run(args))
        return 0
    except Exception as exc:
        print(json.dumps({"status": "error", "error": str(exc)}, indent=2, sort_keys=True), file=sys.stderr)
        return 1
