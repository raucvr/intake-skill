from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from .archive import DEFAULT_ARCHIVE_DIR, expand_archive_dir


DEFAULT_SOURCE_DIR = "~/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings/"
DEFAULT_GMAIL_CREDENTIALS = "~/.intake_skill/gmail_credentials.json"
DEFAULT_GMAIL_TOKEN = "~/.intake_skill/gmail_token.json"
DEFAULT_SMTP_KEYCHAIN_SERVICE = "intake_skill_gmail_smtp_app_password"


@dataclass(frozen=True)
class IntakeConfig:
    source_dir: Path
    data_dir: Path
    repo_root: Path
    archive_dir: Path = field(default_factory=expand_archive_dir)
    gmail_to: str | None = None
    gmail_from: str | None = None
    gmail_credentials: Path = field(default_factory=lambda: expand_path(DEFAULT_GMAIL_CREDENTIALS))
    gmail_token: Path = field(default_factory=lambda: expand_path(DEFAULT_GMAIL_TOKEN))
    smtp_user: str | None = None
    smtp_keychain_service: str = DEFAULT_SMTP_KEYCHAIN_SERVICE


def package_root() -> Path:
    return Path(__file__).resolve().parents[2]


def expand_path(value: str | Path) -> Path:
    return Path(value).expanduser().resolve()


def load_config(
    source_dir: str | Path | None = None,
    data_dir: str | Path | None = None,
    repo_root: str | Path | None = None,
    archive_dir: str | Path | None = None,
) -> IntakeConfig:
    root = expand_path(repo_root or os.environ.get("INTAKE_REPO_ROOT") or package_root())
    source = expand_path(source_dir or os.environ.get("INTAKE_SOURCE_DIR") or DEFAULT_SOURCE_DIR)
    data = expand_path(data_dir or os.environ.get("INTAKE_DATA_DIR") or root / "data")
    archive = expand_archive_dir(archive_dir or os.environ.get("INTAKE_ARCHIVE_DIR") or DEFAULT_ARCHIVE_DIR)
    gmail_to = os.environ.get("INTAKE_GMAIL_TO") or None
    gmail_from = os.environ.get("INTAKE_GMAIL_FROM") or None
    gmail_credentials = expand_path(os.environ.get("INTAKE_GMAIL_CREDENTIALS") or DEFAULT_GMAIL_CREDENTIALS)
    gmail_token = expand_path(os.environ.get("INTAKE_GMAIL_TOKEN") or DEFAULT_GMAIL_TOKEN)
    smtp_user = os.environ.get("INTAKE_SMTP_USER") or None
    smtp_keychain_service = os.environ.get("INTAKE_SMTP_KEYCHAIN_SERVICE") or DEFAULT_SMTP_KEYCHAIN_SERVICE
    return IntakeConfig(
        source_dir=source,
        data_dir=data,
        repo_root=root,
        archive_dir=archive,
        gmail_to=gmail_to,
        gmail_from=gmail_from,
        gmail_credentials=gmail_credentials,
        gmail_token=gmail_token,
        smtp_user=smtp_user,
        smtp_keychain_service=smtp_keychain_service,
    )
