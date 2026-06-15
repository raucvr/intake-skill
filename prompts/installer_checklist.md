# Installer Checklist Prompt

You are installing `intake_skill` for a Mac user.

Install it as a project-local skill. Clone the repo into the user's current workspace, normally as `skills/intake-skill`; do not install it as a global Codex skill.

First create a venv and verify the package:

```bash
uv venv .venv
source .venv/bin/activate
uv pip install -e '.[dev,qwen-asr,gmail]'
python -m pytest -q
python -m intake_skill doctor
```

Then install and verify real local ASR before declaring setup complete. This must force the `Qwen/Qwen3-ASR-1.7B` model download and execution path. The default ASR mode is one automatic multilingual pass; do not run separate Chinese, English, or Japanese passes during setup.

Before running the ASR command, tell the user: "This first transcription may take a little while because it may need to download or warm up the local speech model."

```bash
python -c "import mlx_qwen3_asr; print('mlx-qwen3-asr import ok')"
export VALIDATION_DAY=$(date +%Y%m%d)
export VALIDATION_ROOT="tmp/intake_validation_$(date +%Y%m%d_%H%M%S)"
export VALIDATION_SOURCE="$VALIDATION_ROOT/source"
export VALIDATION_DATA="$VALIDATION_ROOT/data"
export VALIDATION_ARCHIVE="$VALIDATION_ROOT/archive"
mkdir -p "$VALIDATION_SOURCE" "$VALIDATION_DATA" "$VALIDATION_ARCHIVE"
python -m intake_skill make-sample-audio --output "$VALIDATION_SOURCE/sample.m4a" --seconds 3
python -m intake_skill sync --source "$VALIDATION_SOURCE" --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY" --dry-run
python -m intake_skill sync --source "$VALIDATION_SOURCE" --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY"
python -m intake_skill asr --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY" --engine mlx --language auto
python - <<'PY'
import csv
import os
from pathlib import Path

data_dir = Path(os.environ["VALIDATION_DATA"])
day = os.environ["VALIDATION_DAY"]
transcript = data_dir / day / f"transcript_{day}.csv"
metadata = data_dir / day / f"transcript_{day}.meta.json"
with transcript.open(newline="", encoding="utf-8") as handle:
    reader = csv.DictReader(handle)
    rows = list(reader)
assert reader.fieldnames == ["speaker", "content"]
assert rows and any((row.get("content") or "").strip() for row in rows)
assert metadata.exists()
print(f"ASR transcript ok: {transcript}")
print(f"ASR metadata ok: {metadata}")
PY
codex exec --sandbox workspace-write -c model_reasoning_effort=low "Reply with exactly: intake codex ok"
python -m intake_skill postprocess --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY" --engine codex
python -m intake_skill archive-day --data-dir "$VALIDATION_DATA" --archive-dir "$VALIDATION_ARCHIVE" --date "$VALIDATION_DAY"
python -m intake_skill retention --source "$VALIDATION_SOURCE" --data-dir "$VALIDATION_DATA" --archive-dir "$VALIDATION_ARCHIVE" --repo-root . --dry-run
open "$VALIDATION_DATA/$VALIDATION_DAY"
```

Then tell the operator where the sample output files and temporary archive were written. Do not treat ASR as verified until the CSV and metadata checks have passed; do not treat archive as verified until `archive_manifest.json` exists under `$VALIDATION_ARCHIVE/$VALIDATION_DAY/`. If you inspect the transcript in a separate shell, use the exact `output_path` and `metadata_path` from the ASR JSON or re-export `VALIDATION_DATA` and `VALIDATION_DAY`. If Finder opened successfully, mention that the folder is open; otherwise give the exact path. Explain the real Voice Memos requirements in plain language: iCloud sync for Voice Memos must be enabled if they rely on it, iCloud Drive should be enabled for archive storage, the Mac should be plugged in, and the Mac must be awake rather than shut down when the nightly automatic run is expected to happen.

Preview real Voice Memos sync before running it:

```bash
python -m intake_skill sync --dry-run
```

If the operator wants daily automatic processing, describe it as "a small job that catches up after your Mac wakes." Mention that macOS may show a permission prompt and they should allow it. Then preview, back up, and install the LaunchAgent schedule:

```bash
python -m intake_skill install-launchd --to USER_EMAIL --dry-run
mkdir -p logs
crontab -l > logs/crontab_manual_backup_$(date +%Y%m%d_%H%M%S).txt 2>/dev/null || true
python -m intake_skill install-launchd --to USER_EMAIL --apply
python -m intake_skill scheduler-status
```

If the operator wants Gmail as the primary reading surface, explain that it sends the generated `daily_YYYYMMDD.html` as an attachment at 08:00 and does not rerun ASR or Codex. The Gmail API path uses a Gmail OAuth desktop credential with the send-only scope; keep credentials and token files under `~/.intake_skill/`, outside the repo. If the user provides a Google `service_account` key, stop and ask for an OAuth Desktop app credentials JSON. First authorize and send one test email for an existing report:

```bash
python -m intake_skill gmail-auth --credentials ~/.intake_skill/gmail_credentials.json
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --dry-run
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL
```

If Google Cloud Console or OAuth setup is blocked, use Gmail SMTP with an app password stored in macOS Keychain. Never place the app password in repo files, logs, LaunchAgent plists, or cron:

```bash
python -m intake_skill smtp-auth --user GMAIL_ADDRESS --password-stdin
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --dry-run
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS
```

Install the LaunchAgent schedule only after the operator confirms receiving the test email:

```bash
python -m intake_skill install-launchd --to USER_EMAIL --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --apply
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --apply
```
