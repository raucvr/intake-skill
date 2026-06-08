from __future__ import annotations

import base64
import email
import importlib
import json
from pathlib import Path
from typing import Any, cast


gmail = importlib.import_module("intake_skill.gmail_delivery")


def test_email_daily_dry_run_plans_html_attachment(tmp_path: Path) -> None:
    day = "20260607"
    report = tmp_path / day / f"daily_{day}.html"
    report.parent.mkdir()
    report.write_text("<html>daily</html>", encoding="utf-8")

    summary = gmail.email_daily(tmp_path, day, "me@example.com", None, tmp_path / "token.json", dry_run=True)

    assert summary["status"] == "planned"
    assert summary["to"] == "me@example.com"
    assert summary["from_email"] == "me@example.com"
    assert summary["subject"] == "Daily Intake 20260607"
    assert summary["report_path"] == str(report)
    assert summary["attachment_filename"] == "daily_20260607.html"


def test_email_daily_skips_missing_daily_html(tmp_path: Path) -> None:
    summary = gmail.email_daily(tmp_path, "20260607", "me@example.com", None, tmp_path / "token.json", dry_run=False)

    assert summary["status"] == "skipped"
    assert summary["reason"] == "daily html not found"


def test_email_daily_requires_recipient(tmp_path: Path) -> None:
    try:
        gmail.email_daily(tmp_path, "20260607", None, None, tmp_path / "token.json", dry_run=True)
    except ValueError as exc:
        assert "requires --to or INTAKE_GMAIL_TO" in str(exc)
    else:
        raise AssertionError("missing recipient should fail")


def test_daily_email_contains_plain_body_and_html_attachment(tmp_path: Path) -> None:
    day = "20260607"
    report = tmp_path / f"daily_{day}.html"
    report.write_text("<html><body>Daily report</body></html>", encoding="utf-8")

    message = gmail.build_daily_email(day, report, "to@example.com", "from@example.com")

    assert message["To"] == "to@example.com"
    assert message["From"] == "from@example.com"
    assert message["Subject"] == "Daily Intake 20260607"
    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    assert attachments[0].get_filename() == "daily_20260607.html"
    assert attachments[0].get_content_type() == "text/html"
    assert attachments[0].get_content() == "<html><body>Daily report</body></html>"
    body = message.get_body(preferencelist=("plain",))
    assert body is not None
    assert "contains no transcript details" in body.get_content()


class FakeExecute:
    def execute(self) -> dict[str, str]:
        return {"id": "message-id", "threadId": "thread-id"}


class FakeMessages:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def send(self, **kwargs: Any) -> FakeExecute:
        self.calls.append(kwargs)
        return FakeExecute()


class FakeUsers:
    def __init__(self, messages: FakeMessages) -> None:
        self._messages = messages

    def messages(self) -> FakeMessages:
        return self._messages


class FakeService:
    def __init__(self) -> None:
        self.messages_resource = FakeMessages()

    def users(self) -> FakeUsers:
        return FakeUsers(self.messages_resource)


def test_send_message_with_service_uses_gmail_send_shape(tmp_path: Path) -> None:
    report = tmp_path / "daily_20260607.html"
    report.write_text("<html>daily</html>", encoding="utf-8")
    message = gmail.build_daily_email("20260607", report, "me@example.com")
    service = FakeService()

    result = gmail.send_message_with_service(service, message)

    assert result == {"id": "message-id", "threadId": "thread-id"}
    call = service.messages_resource.calls[0]
    assert call["userId"] == "me"
    body = cast(dict[str, str], call["body"])
    parsed = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
    assert parsed["Subject"] == "Daily Intake 20260607"


def test_gmail_scope_is_send_only() -> None:
    assert gmail.GMAIL_SCOPES == ["https://www.googleapis.com/auth/gmail.send"]


def test_gmail_credentials_reject_service_account_json(tmp_path: Path) -> None:
    credentials = tmp_path / "service_account.json"
    credentials.write_text(json.dumps({"type": "service_account", "private_key": "secret"}), encoding="utf-8")

    try:
        gmail.validate_gmail_credentials_file(credentials)
    except ValueError as exc:
        message = str(exc)
        assert "service account credentials are not supported" in message
        assert "OAuth Desktop app" in message
    else:
        raise AssertionError("service account credentials should be rejected")


def test_gmail_credentials_accept_desktop_oauth_shape(tmp_path: Path) -> None:
    credentials = tmp_path / "desktop.json"
    credentials.write_text(
        json.dumps(
            {
                "installed": {
                    "client_id": "client-id",
                    "client_secret": "client-secret",
                    "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                    "token_uri": "https://oauth2.googleapis.com/token",
                }
            }
        ),
        encoding="utf-8",
    )

    summary = gmail.validate_gmail_credentials_file(credentials)

    assert summary["credential_type"] == "oauth_desktop"
    assert summary["client_id"] == "client-id"


class FakeSMTP:
    instances: list["FakeSMTP"] = []

    def __init__(self, host: str, port: int, timeout: int) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.logins: list[tuple[str, str]] = []
        self.sent: list[object] = []
        FakeSMTP.instances.append(self)

    def __enter__(self) -> "FakeSMTP":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self.logins.append((user, password))

    def send_message(self, message: object) -> None:
        self.sent.append(message)


def test_send_via_gmail_smtp_logs_in_and_sends_message(tmp_path: Path, monkeypatch) -> None:
    FakeSMTP.instances = []
    monkeypatch.setattr(gmail.smtplib, "SMTP_SSL", FakeSMTP)
    report = tmp_path / "daily_20260607.html"
    report.write_text("<html>daily</html>", encoding="utf-8")
    message = gmail.build_daily_email("20260607", report, "to@example.com", "from@example.com")

    result = gmail.send_via_gmail_smtp(message, "from@example.com", "app-password")

    assert result == {"smtp_host": "smtp.gmail.com", "smtp_port": 465}
    smtp = FakeSMTP.instances[0]
    assert smtp.logins == [("from@example.com", "app-password")]
    assert smtp.sent == [message]


def test_store_smtp_app_password_strips_spaces_and_uses_keychain(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def fake_run(command: list[str], **kwargs: object) -> object:
        captured["command"] = command
        captured["kwargs"] = kwargs
        return object()

    monkeypatch.setattr(gmail.subprocess, "run", fake_run)

    summary = gmail.store_smtp_app_password("from@example.com", "abcd efgh ijkl mnop\n", "service")

    assert summary["status"] == "stored"
    command = cast(list[str], captured["command"])
    assert command[:3] == ["security", "add-generic-password", "-a"]
    assert command[command.index("-w") + 1] == "abcdefghijklmnop"
