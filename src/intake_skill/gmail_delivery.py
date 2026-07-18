from __future__ import annotations

import base64
import json
import os
import smtplib
import subprocess
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from .util import validate_day


GMAIL_SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
GMAIL_SCOPES = [GMAIL_SEND_SCOPE]
REQUIRED_DESKTOP_OAUTH_FIELDS = ("client_id", "client_secret", "auth_uri", "token_uri")
DEFAULT_SMTP_HOST = "smtp.gmail.com"
DEFAULT_SMTP_PORT = 465


def _missing_google_dependency_error() -> RuntimeError:
    return RuntimeError("gmail delivery requires installing the optional gmail dependencies: uv pip install -e '.[gmail]'")


def _set_owner_only_permissions(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _ensure_private_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(path.parent, 0o700)
    except OSError:
        pass


def daily_html_path(data_dir: Path, day: str) -> Path:
    return data_dir / day / f"daily_{day}.html"


def validate_gmail_credentials_file(credentials_path: Path) -> dict[str, object]:
    if not credentials_path.exists():
        raise FileNotFoundError(f"gmail credentials file not found: {credentials_path}")
    try:
        payload = json.loads(credentials_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"gmail credentials file is not valid JSON: {credentials_path}") from exc
    if not isinstance(payload, dict):
        raise ValueError("gmail credentials file must contain a JSON object")
    if payload.get("type") == "service_account":
        raise ValueError("service account credentials are not supported for personal Gmail sending; use an OAuth Desktop app credentials JSON with an 'installed' client")
    installed = payload.get("installed")
    if not isinstance(installed, dict):
        raise ValueError("gmail credentials must be an OAuth Desktop app JSON containing an 'installed' client")
    missing = [field for field in REQUIRED_DESKTOP_OAUTH_FIELDS if not installed.get(field)]
    if missing:
        raise ValueError(f"gmail OAuth Desktop credentials are missing required fields: {', '.join(missing)}")
    return {
        "credentials_path": str(credentials_path),
        "credential_type": "oauth_desktop",
        "client_id": installed["client_id"],
    }


def build_daily_email(day: str, report_path: Path, to_email: str, from_email: str | None = None) -> EmailMessage:
    sender = from_email or to_email
    message = EmailMessage()
    message["To"] = to_email
    message["From"] = sender
    message["Subject"] = f"Daily Intake {day}"
    message.set_content(
        "\n".join(
            [
                f"Daily Intake {day} is attached as an HTML file.",
                "",
                "This email body intentionally contains no transcript details.",
            ]
        )
    )
    message.add_attachment(
        report_path.read_bytes(),
        maintype="text",
        subtype="html",
        filename=report_path.name,
    )
    return message


def build_empty_day_email(day: str, to_email: str, from_email: str | None = None) -> EmailMessage:
    sender = from_email or to_email
    message = EmailMessage()
    message["To"] = to_email
    message["From"] = sender
    message["Subject"] = f"Daily Intake {day}: no recordings"
    message.set_content(
        "\n".join(
            [
                f"No Voice Memos recordings were found for {day}, so no daily report was generated.",
                "",
                "This is an automatic notice with no report attachment.",
            ]
        )
    )
    return message


def encode_gmail_message(message: EmailMessage) -> str:
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def send_message_with_service(service: Any, message: EmailMessage) -> dict[str, object]:
    payload = {"raw": encode_gmail_message(message)}
    result = service.users().messages().send(userId="me", body=payload).execute()
    return dict(result or {})


def _load_credentials(token_path: Path) -> object:
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
    except ImportError as exc:
        raise _missing_google_dependency_error() from exc

    if not token_path.exists():
        raise FileNotFoundError(f"gmail token not found; run gmail-auth first: {token_path}")
    credentials = Credentials.from_authorized_user_file(str(token_path), GMAIL_SCOPES)
    if not credentials.valid:
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            _ensure_private_parent(token_path)
            token_path.write_text(credentials.to_json(), encoding="utf-8")
            _set_owner_only_permissions(token_path)
        else:
            raise RuntimeError("gmail token is invalid; run gmail-auth again")
    return credentials


def send_via_gmail_api(message: EmailMessage, token_path: Path) -> dict[str, object]:
    try:
        from googleapiclient.discovery import build
    except ImportError as exc:
        raise _missing_google_dependency_error() from exc

    credentials = _load_credentials(token_path)
    service = build("gmail", "v1", credentials=credentials)
    return send_message_with_service(service, message)


def store_smtp_app_password(smtp_user: str, password: str, service: str) -> dict[str, object]:
    if not smtp_user:
        raise ValueError("smtp-auth requires --user")
    normalized = password.replace(" ", "").strip()
    if not normalized:
        raise ValueError("smtp app password cannot be empty")
    subprocess.run(
        [
            "security",
            "add-generic-password",
            "-a",
            smtp_user,
            "-s",
            service,
            "-w",
            normalized,
            "-U",
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return {
        "command": "smtp-auth",
        "status": "stored",
        "smtp_user": smtp_user,
        "keychain_service": service,
    }


def load_smtp_app_password(smtp_user: str, service: str) -> str:
    result = subprocess.run(
        ["security", "find-generic-password", "-a", smtp_user, "-s", service, "-w"],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode != 0:
        raise FileNotFoundError(f"smtp app password not found in Keychain for {smtp_user}; run smtp-auth first")
    password = result.stdout.strip()
    if not password:
        raise RuntimeError(f"smtp app password in Keychain is empty for {smtp_user}")
    return password


def smtp_app_password_exists(smtp_user: str | None, service: str) -> bool:
    if not smtp_user:
        return False
    result = subprocess.run(
        ["security", "find-generic-password", "-a", smtp_user, "-s", service],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return result.returncode == 0


def send_via_gmail_smtp(
    message: EmailMessage,
    smtp_user: str,
    smtp_password: str,
    smtp_host: str = DEFAULT_SMTP_HOST,
    smtp_port: int = DEFAULT_SMTP_PORT,
) -> dict[str, object]:
    with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=60) as smtp:
        smtp.login(smtp_user, smtp_password)
        smtp.send_message(message)
    return {"smtp_host": smtp_host, "smtp_port": smtp_port}


def gmail_auth(credentials_path: Path, token_path: Path) -> dict[str, object]:
    credential_summary = validate_gmail_credentials_file(credentials_path)
    try:
        from google_auth_oauthlib.flow import InstalledAppFlow
    except ImportError as exc:
        raise _missing_google_dependency_error() from exc
    flow = InstalledAppFlow.from_client_secrets_file(str(credentials_path), GMAIL_SCOPES)
    credentials = flow.run_local_server(port=0)
    _ensure_private_parent(token_path)
    token_path.write_text(credentials.to_json(), encoding="utf-8")
    _set_owner_only_permissions(token_path)
    return {
        "command": "gmail-auth",
        "status": "authorized",
        "credentials_path": str(credentials_path),
        "credential_type": credential_summary["credential_type"],
        "token_path": str(token_path),
        "scopes": GMAIL_SCOPES,
    }


def _dispatch_email(
    message: EmailMessage,
    transport: str,
    token_path: Path,
    smtp_user: str | None,
    smtp_keychain_service: str | None,
) -> dict[str, object]:
    if transport == "gmail-api":
        result = send_via_gmail_api(message, token_path)
        return {"gmail_message_id": result.get("id"), "gmail_thread_id": result.get("threadId")}
    if transport == "smtp":
        if not smtp_user:
            raise ValueError("smtp transport requires --smtp-user or INTAKE_SMTP_USER")
        service = smtp_keychain_service or "intake_skill_gmail_smtp_app_password"
        smtp_password = load_smtp_app_password(smtp_user, service)
        result = send_via_gmail_smtp(message, smtp_user, smtp_password)
        return {"smtp_host": result.get("smtp_host"), "smtp_port": result.get("smtp_port")}
    raise ValueError(f"unsupported email transport: {transport}")


def email_daily(
    data_dir: Path,
    day: str,
    to_email: str | None,
    from_email: str | None,
    token_path: Path,
    transport: str = "gmail-api",
    smtp_user: str | None = None,
    smtp_keychain_service: str | None = None,
    dry_run: bool = False,
    empty_day_notice: bool = False,
) -> dict[str, object]:
    validate_day(day)
    if not to_email:
        raise ValueError("email-daily requires --to or INTAKE_GMAIL_TO")
    report_path = daily_html_path(data_dir, day)
    summary: dict[str, object] = {
        "command": "email-daily",
        "day": day,
        "dry_run": dry_run,
        "to": to_email,
        "from_email": from_email or smtp_user or to_email,
        "subject": f"Daily Intake {day}",
        "report_path": str(report_path),
        "attachment_filename": report_path.name,
        "transport": transport,
    }
    report_missing = not report_path.exists()
    if report_missing and not empty_day_notice:
        return {**summary, "status": "skipped", "reason": "daily html not found"}
    if report_missing:
        summary["subject"] = f"Daily Intake {day}: no recordings"
        summary["attachment_filename"] = None
        summary["empty_day_notice"] = True
    if dry_run:
        return {**summary, "status": "planned"}

    sender = from_email if transport == "gmail-api" else (from_email or smtp_user)
    if report_missing:
        message = build_empty_day_email(day, to_email, sender)
    else:
        message = build_daily_email(day, report_path, to_email, sender)
    result = _dispatch_email(message, transport, token_path, smtp_user, smtp_keychain_service)
    return {**summary, "status": "sent", **result}
