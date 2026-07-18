---
name: intake-skill
description: >-
  Install, verify, operate, and debug the Apple Voice Memos Intake Skill via python -m intake_skill.
disable-model-invocation: true
---

# Intake Skill

Use this skill when a user asks an AI agent to install or operate the Intake Skill repo. The expected user request is:

```text
Install Intake Skill from this delivered folder as a project-local skill.
```

The job is complete only after the delivered repo is placed as a project-local skill, the local CLI is installed, tests pass, real local ASR has been installed and verified, a sample audio file has gone through sync, MLX Qwen3 ASR, and Codex postprocessing end to end, the operator has been shown where the output files are, and the operator has made an explicit choice about the optional nightly automatic run.

When talking to the operator, keep the cognitive burden low. Prefer phrases like "nightly automatic run", "runs every night", or "daily background run" instead of leading with terms such as "LaunchAgent", "cron", "cron job", or "crontab". Use the technical terms only when showing exact commands, errors, or backup files. Explain setup as: "I can set this up to catch up automatically after your Mac wakes."

## Scope and Runtime Defaults

Intake Skill is Voice Memos only. It reads files that Apple Voice Memos has already synced to the Mac. Do not add microphone recording, non-Voice-Memos sources, speaker recognition, diarization, reference voices, or participant attribution.

Mock engines are retained for unit tests and explicit offline debugging. Functional setup and operation should use MLX Qwen3 ASR and Codex postprocessing by default. Claude Agent SDK postprocessing is optional for operators who explicitly want to use their own local Claude Code subscription or an Anthropic API key. Before processing real Voice Memos, verify the selected live postprocessor with a trivial non-private prompt and validate it on synthetic sample audio.

Sync is designed for interruption and collision safety. It publishes through temporary files, rebuilds incomplete destinations, and preserves multiple recordings from the same minute with deterministic second-precision or source-token fallback names. Archive and retention exclude transient ASR working audio from cold storage and remove it locally only after the durable day archive verifies.

## Install from the Delivered Folder

Start in the user's current workspace and install the delivered merged folder as a project-local skill, not as a standard global Codex skill. Until this merged version is published at a confirmed remote URL, do not clone either historical upstream because that would discard the merged changes. If `skills/intake-skill` already exists, inspect it rather than copying over it.

```bash
mkdir -p skills
cp -R /PATH/TO/intake-skill-merged skills/intake-skill
cd skills/intake-skill
uv venv .venv
source .venv/bin/activate
uv pip install -e '.[dev,qwen-asr,gmail]'
python -m pytest -q
python -m intake_skill --help
```

If `uv` is missing, install `uv` first by the user's normal package manager or mark setup blocked with the exact reason. Do not switch to a global `pip install` unless the user explicitly requests it.

If the operator asks for Claude Agent SDK support, install the optional extra in the same venv:

```bash
uv pip install -e '.[claude]'
claude auth status
```

For subscription-backed local use, `claude auth status` must report `loggedIn: true`. If it is false, run `claude auth login` in an interactive terminal and complete the Anthropic login. Do not package a personal Claude Free, Pro, or Max subscription as a third-party service for other users; use API key authentication for product or service use cases.

## First-Run Setup Gate

Run `doctor` and inspect the JSON before touching private audio:

```bash
python -m intake_skill doctor
```

Interpret the JSON directly:

- `status: ok` means the data parent exists. Continue checking individual fields.
- `checks.source_exists: true` means the configured source path exists.
- `checks.source_readable: true` means the running app or terminal has permission to read the Voice Memos source. If false, grant Full Disk Access or Files and Folders access to the app running the CLI, such as Codex.app, then rerun `doctor`.
- `checks.source_is_voice_memos_default: true` means the source is the standard macOS Voice Memos container.
- `checks.archive_parent_exists: true` means the configured iCloud Drive archive parent is available.
- `checks.ffmpeg_available: true` is required for `.qta` conversion and reliable `.m4a` sample generation.
- `checks.codex_available: true` is required only for Codex postprocessing.
- `checks.claude_agent_sdk_available: true`, `checks.claude_cli_available: true`, and `checks.claude_logged_in: true` are required for Claude subscription-backed postprocessing.

The standard Voice Memos source is:

```text
~/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings/
```

If this path is absent or empty, do not invent another intake source. Open Voice Memos, let iCloud/local sync finish, and rerun `doctor` and `sync --dry-run`. If the user stores Voice Memos elsewhere, pass `--source` explicitly and document that choice.

## Install and Verify Real ASR

The mock engine is useful for offline tests, but initial setup must verify the real ASR path before declaring installation complete. Install MLX Qwen3 ASR dependencies inside the repo venv:

```bash
source .venv/bin/activate
python -c "import mlx_qwen3_asr; print('mlx-qwen3-asr import ok')"
```

Then force the model download and execution path by running ASR on a non-private sample through `--engine mlx`. The current CLI calls `mlx_qwen3_asr.transcribe()` with the explicit `Qwen/Qwen3-ASR-1.7B` model and automatic language detection by default. A successful run should download or initialize that local Qwen ASR model and produce a non-empty `transcript_YYYYMMDD.csv` with exactly `speaker,content` columns plus a `transcript_YYYYMMDD.meta.json` language metadata sidecar.

Before running this step, tell the user in plain language that the first transcription may take a while because the speech model may need to download or warm up locally. Do not make that pause sound like a failure.

If the Mac, Python version, package resolver, or network cannot install `mlx-qwen3-asr`, or if the model cannot download or execute, mark setup blocked. Include the exact command, exit code, and error text. Do not declare setup complete based on mock engines.

## Sample Audio End-to-End Validation

Use synthetic audio with no private content. This validates the same file contracts the nightly job uses.

```bash
source .venv/bin/activate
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
```

If `make-sample-audio` reports a `.wav` output instead of `.m4a`, install or fix `ffmpeg` and rerun the sample generation. Sync only processes `.m4a` and `.qta` files.

Verify these artifacts exist and contain expected content:

- `$VALIDATION_DATA/YYYYMMDD/YYYYMMDD_HHMM_watch.m4a`
- `$VALIDATION_DATA/YYYYMMDD/transcript_YYYYMMDD.csv`
- `$VALIDATION_DATA/YYYYMMDD/transcript_YYYYMMDD.meta.json`
- `$VALIDATION_DATA/YYYYMMDD/daily_YYYYMMDD.md`
- `$VALIDATION_DATA/YYYYMMDD/daily_YYYYMMDD.html`
- `$VALIDATION_DATA/YYYYMMDD/meetings/*.md`
- `$VALIDATION_ARCHIVE/YYYYMMDD/archive_manifest.json`

The inline Python check is part of the setup gate. Do not rely only on the ASR command exit code; confirm that the generated CSV path exists, the header is exactly `speaker,content`, at least one `content` cell is non-empty, and the metadata sidecar exists. If you inspect the CSV in a separate shell later, use the exact `output_path` and `metadata_path` printed by the ASR JSON or re-export `VALIDATION_DATA` and `VALIDATION_DAY` first. Open the Markdown and HTML reports and confirm they reflect the sample transcript. After validation succeeds, tell the user the exact output directory and, on macOS, open it in Finder when possible:

```bash
open "$VALIDATION_DATA/$VALIDATION_DAY"
```

If opening Finder fails, continue and give the user the path. If the user asks for a mock-only smoke test as a separate development check, run `run-day` with `--asr-engine mock --postprocess-engine mock`, but keep real MLX Qwen3 ASR and Codex postprocessing as the setup gate.

## Validate Codex During Setup

Codex uses the user's configured default model. The CLI must not pass a hardcoded `-m` model flag.

Before running real Voice Memos through Codex, verify the CLI with a trivial non-private prompt:

```bash
codex exec --sandbox workspace-write -c model_reasoning_effort=low "Reply with exactly: intake codex ok"
```

If this fails, leave Codex disabled and record the exact failure. If it succeeds, continue with synthetic-sample Codex validation.

Then validate Codex on the synthetic sample:

```bash
python -m intake_skill postprocess --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY" --engine codex
```

Verify that Codex writes the same artifact contract: daily Markdown, daily HTML, and meeting-note Markdown under the requested day directory.

## Validate Claude Agent SDK During Setup

Claude Agent SDK is optional. Use it only when the operator explicitly requests Claude-backed postprocessing or wants to compare it with Codex. Install the extra and confirm local Claude Code authentication first:

```bash
uv pip install -e '.[claude]'
claude auth status
```

If `loggedIn` is false and the operator wants to use a Claude subscription, run:

```bash
claude auth login
```

After login, run a trivial non-private prompt through Claude Code:

```bash
claude -p --output-format json "Reply with exactly: intake claude ok"
```

Then validate the Intake postprocessor on the synthetic sample:

```bash
python -m intake_skill postprocess --data-dir "$VALIDATION_DATA" --date "$VALIDATION_DAY" --engine claude
```

The Claude engine uses `claude-agent-sdk`, the local `claude` CLI, and the same file-response prompt contract as Codex. It restricts the SDK tool set to `Read`, `Write`, and `Edit`, writes `claude_postprocess_prompt_YYYYMMDD.md`, and verifies daily Markdown, daily HTML, and meeting-note Markdown before reporting success.

## Real Voice Memos Operation

Preview first:

```bash
python -m intake_skill sync --date YYYYMMDD --dry-run
```

Inspect the JSON `items` array. Confirm sources are under the Voice Memos directory and destinations are under `data/YYYYMMDD/`. Then run the day:

```bash
python -m intake_skill run-day --date YYYYMMDD --asr-engine mlx --postprocess-engine codex
# Optional Claude-backed postprocessing after Claude validation:
python -m intake_skill run-day --date YYYYMMDD --asr-engine mlx --postprocess-engine claude
```

Use the real Voice Memos path only after the synthetic-sample MLX, selected live postprocessor, and archive validation succeeds. `run-day` archives the processed Intake day folder after ASR and postprocessing succeed, then applies retention. Archive warnings do not invalidate generated transcripts or reports, but they mean local audio will not be pruned.

The usual destination is `YYYYMMDD_HHMM_watch.m4a`. If two recordings share a minute, expect a second-precision or source-token fallback. A repeated sync must keep each source associated with its own destination. An impossible date such as `20261345` is an input error rather than an empty day.

## Audio Archive and Retention

The default archive root is:

```text
~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/
```

This is an iCloud Drive file archive for Intake's copied `.m4a` files and generated day artifacts. It is not the same as Apple Voice Memos iCloud sync. Keep Voice Memos as the capture/sync source and Intake's iCloud Drive archive as the cold-storage copy.

Preview or run one day archive:

```bash
python -m intake_skill archive-day --date YYYYMMDD --dry-run
python -m intake_skill archive-day --date YYYYMMDD
```

Preview or apply retention:

```bash
python -m intake_skill retention --dry-run
python -m intake_skill retention --apply
```

Retention defaults are 30 local hot days for Intake `.m4a` copies and 365 cloud archive days. Archive excludes hidden working paths such as `.asr_segments/`. Local retention deletes only `data/YYYYMMDD/*.m4a` and the corresponding `.asr_segments/` directory for days with a verified `archive_manifest.json`; it keeps transcripts, metadata, daily reports, HTML, and meeting notes. Cloud retention deletes only expired archive day folders that contain an archive manifest for the matching day.

Do not delete source files under the Voice Memos container. The retention command writes `logs/voice_memos_cleanup_candidates_YYYYMMDD.json` and `.md` during apply runs. These are review lists for manual cleanup in Apple Voice Memos, not deletion instructions for the filesystem.

## Nightly Automatic Run

The nightly automatic run is optional. Install it only after the user confirms this Mac should run Intake Skill every night and send the report if email delivery is configured. In user-facing conversation, describe this as "a small background job that catches up after your Mac wakes"; do not lead with "LaunchAgent" or "cron".

First preview what would be installed and where the backup would go:

```bash
python -m intake_skill install-launchd --to USER_EMAIL --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --dry-run
```

If the operator does not want email, do not install automation yet; `scheduled-run` expects a recipient for the 08:00 delivery check. Keep using manual `run-day` until a delivery surface is chosen.

Before installing for real, back up the current schedule file yourself as an extra operator-visible checkpoint. This is for migration safety only; LaunchAgent is the primary automation path:

```bash
mkdir -p logs
crontab -l > logs/crontab_manual_backup_$(date +%Y%m%d_%H%M%S).txt 2>/dev/null || true
```

Then install only after confirmation:

```bash
python -m intake_skill install-launchd --to USER_EMAIL --apply
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --apply
python -m intake_skill scheduler-status
```

The CLI writes `~/Library/LaunchAgents/com.intake-skill.scheduler.plist`, schedules 03:00 processing and 08:00 email delivery, and removes this repo's managed cron lines only after the LaunchAgent loads. It also writes a timestamped crontab backup under `logs/crontab_backup_*.txt`. Never replace the user's whole crontab. Do not install the nightly run during tests or documentation-only changes.

Remind the operator that LaunchAgent can catch up after sleep, but the Mac still must eventually wake, the repo path and `.venv` must remain in place, Voice Memos must sync locally, and iCloud Drive should be enabled for archive storage.

## Gmail Daily Delivery

Gmail delivery is optional and is the primary reading surface only when the operator asks for email. It sends the already-generated `daily_YYYYMMDD.html` as an HTML attachment; it does not rerun ASR or Codex.

Default Gmail paths are outside the repo:

```text
~/.intake_skill/gmail_credentials.json
~/.intake_skill/gmail_token.json
```

The Gmail API path must use a Gmail OAuth desktop credential and the send-only Gmail scope. Do not use service accounts or broad mail scopes. If the provided JSON is a Google `service_account` key, stop and ask for an OAuth Desktop app credentials JSON; the CLI rejects service account keys for personal Gmail sending.

One-time Gmail API authorization:

```bash
python -m intake_skill gmail-auth --credentials ~/.intake_skill/gmail_credentials.json
```

If Google Cloud Console or OAuth setup is blocked, Gmail SMTP with an app password is an acceptable fallback. Store the app password in macOS Keychain only; never write it into the repo, logs, LaunchAgent plist, cron, or `.env`:

```bash
python -m intake_skill smtp-auth --user GMAIL_ADDRESS --password-stdin
```

Dry-run and then send a test email for an existing report. Use `--transport smtp --smtp-user GMAIL_ADDRESS` when using the app-password path:

```bash
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --dry-run
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --dry-run
python -m intake_skill email-daily --date YYYYMMDD --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS
```

Only after the operator confirms receiving the test email, install the LaunchAgent. It handles both 03:00 processing and 08:00 report delivery:

```bash
python -m intake_skill install-launchd --to USER_EMAIL --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --apply
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --transport smtp --smtp-user GMAIL_ADDRESS --apply
# Optional Claude-backed nightly postprocessing after Claude validation:
python -m intake_skill install-launchd --to USER_EMAIL --postprocess-engine claude --dry-run
python -m intake_skill install-launchd --to USER_EMAIL --postprocess-engine claude --apply
```

The LaunchAgent invokes `scheduled-run --date yesterday --catchup-days 3`. At or after 03:00 it processes yesterday; at or after 08:00 it sends the existing daily HTML. The 3-day catch-up window also processes and delivers the two days before yesterday when the Mac was off through their triggers, without repeating days whose scheduler state already records success. A non-blocking kernel-backed file lock prevents overlapping runs and is released automatically if its owning process exits; the persistent file's PID metadata is diagnostic only. In SMTP mode the plist includes the sender account but not the app password; the password is read from Keychain at send time. If the report is missing because processing skipped or failed, `email-daily` returns `status: skipped` and sends nothing. A dry-run email plan does not suppress a later real send. Codex and Claude postprocessing verify that the daily Markdown, daily HTML, and meeting-note files exist before reporting success, and both engines abort with an error after `INTAKE_POSTPROCESS_TIMEOUT_SECONDS` (default 3600) so a hung engine cannot hold the scheduler lock through the 08:00 trigger.

## Debug Playbook

### `doctor` JSON shows warnings

Read the specific `checks` keys. `data_parent_exists: false` means create or choose a valid parent directory. `archive_parent_exists: false` means the default iCloud Drive archive parent is unavailable or a custom `--archive-dir` is needed. `source_exists: false` means Voice Memos has not synced locally or the source path override is wrong. `source_readable: false` means macOS privacy permissions are blocking the CLI even if Voice Memos itself shows recordings; grant Full Disk Access or Files and Folders access to the app running the CLI. `ffmpeg_available: false` affects `.qta` conversion and `.m4a` sample generation. `codex_available: false` affects only Codex postprocessing. `claude_agent_sdk_available: false` means install `.[claude]`; `claude_cli_available: false` means install Claude Code; `claude_logged_in: false` means run `claude auth login` before subscription-backed Claude postprocessing.

### Voice Memos source is empty

Confirm the default path exists, Voice Memos is open, iCloud sync is enabled if the user relies on it, and recordings are visible in the app. Rerun `sync --dry-run`. Do not switch to microphone recording or another audio directory as a workaround.

### Voice Memos visible in the app but sync says blocked

Run `python -m intake_skill doctor` and inspect `checks.source_readable`. If it is false, the CLI cannot read `~/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings/` because of macOS privacy controls. Grant Full Disk Access to the host app, usually Codex.app for this workflow, restart the host app if macOS asks, then rerun `doctor` and `sync --dry-run`.

### `ffmpeg` is missing

Install it with the user's normal package manager, then rerun `doctor`. Without `ffmpeg`, `.qta` conversion fails and sample `.m4a` generation may fall back to `.wav`, which sync ignores.

### MLX install or model download fails

Rerun `source .venv/bin/activate`, `uv pip install mlx-qwen3-asr`, and the `python -c "import mlx_qwen3_asr"` check. Then rerun ASR on the synthetic sample. If package install, import, model download, or transcribe fails, setup is blocked. Report the exact failing command and error text.

### ASR CSV missing or wrong schema

Confirm `data/YYYYMMDD/` contains at least one `.m4a`. Run `python -m intake_skill asr --data-dir DATA --date YYYYMMDD --engine mlx --language auto`. Open `transcript_YYYYMMDD.csv`; the header must be exactly `speaker,content`. If the header differs, treat it as a contract failure. If rows are empty, check that audio files exist and the MLX transcribe call returned text.

### Sync was interrupted or two recordings share a minute

Run `sync --dry-run` and inspect every source/destination pair. Same-minute recordings should have distinct minute, second-precision, or source-token destinations. Re-running the plan must keep those destinations distinct. A failed copy should leave no published partial file; the next sync should plan or perform a fresh copy. If two different sources map to the same destination, stop before ASR or retention and report it as a sync-contract failure.

### Codex unavailable

Run `which codex` and the trivial `codex exec --sandbox workspace-write -c model_reasoning_effort=low "Reply with exactly: intake codex ok"` prompt. If either fails, keep `postprocess --engine codex` disabled. Mock postprocess remains available for local validation.

### Claude unavailable

Run `uv pip install -e '.[claude]'`, `claude auth status`, and `claude -p --output-format json "Reply with exactly: intake claude ok"`. If the SDK import fails, install the optional extra. If `claude auth status` reports `loggedIn: false`, run `claude auth login` in an interactive terminal for subscription-backed use. If this is a product or service for other users, use Anthropic API key authentication instead of routing through a personal subscription.

### Nightly Run Did Not Run

Run `python -m intake_skill scheduler-status` and inspect `logs/scheduler_state.json`, `logs/intake_launchd.out.log`, and `logs/intake_launchd.err.log`. Confirm `~/Library/LaunchAgents/com.intake-skill.scheduler.plist` exists, `launchctl print gui/$(id -u)/com.intake-skill.scheduler` can see it, the repo `.venv/bin/python` path still exists, and Voice Memos synced files for the target day. Trust `scheduler-status.lock_active`, not the persistent lock file's mere existence or PID text; an inactive empty or malformed file is reusable. If legacy cron markers still exist, rerun `install-launchd --dry-run` and compare what it will remove; do not replace the whole crontab.

### Output files are missing

Trace the pipeline in order: sync should produce `.m4a` files under `data/YYYYMMDD/`; ASR should produce `transcript_YYYYMMDD.csv`; postprocess should produce `daily_YYYYMMDD.md`, `daily_YYYYMMDD.html`, and files under `meetings/`. Rerun the first missing stage with explicit `--data-dir`, `--source`, and `--date` arguments.

### Archive or retention warning

Inspect the relevant `archive-day` or `retention` JSON step. If the archive parent is unavailable, enable iCloud Drive or pass an explicit `--archive-dir`. If a destination hash differs, do not delete local audio; inspect the conflicting file and rerun only after the mismatch is understood. Retention must not prune local `.m4a` files unless the day has a verified archive manifest. Voice Memos source cleanup remains manual through the generated cleanup candidate list.

## Command Reference

```bash
python -m intake_skill doctor [--source PATH] [--data-dir PATH] [--repo-root PATH] [--archive-dir PATH]
python -m intake_skill sync [--source PATH] [--data-dir PATH] [--date YYYYMMDD|today|yesterday] [--dry-run]
python -m intake_skill asr [--data-dir PATH] [--date YYYYMMDD|today|yesterday] [--engine mock|mlx] [--language auto|LANG] [--mock-text TEXT]
python -m intake_skill postprocess [--data-dir PATH] [--date YYYYMMDD|today|yesterday] [--engine mock|codex|claude]
python -m intake_skill run-day [--source PATH] [--data-dir PATH] [--archive-dir PATH] [--date YYYYMMDD|today|yesterday] [--asr-engine mock|mlx] [--asr-language auto|LANG] [--postprocess-engine mock|codex|claude] [--mock-text TEXT] [--dry-run-sync]
python -m intake_skill scheduled-run [--source PATH] [--data-dir PATH] [--archive-dir PATH] [--date YYYYMMDD|today|yesterday] [--catchup-days N] [--process-after HH:MM] [--email-after HH:MM] [--force] [--asr-engine mock|mlx] [--postprocess-engine mock|codex|claude] [--email-dry-run] [--to EMAIL] [--transport gmail-api|smtp] [--smtp-user EMAIL]
python -m intake_skill archive-day [--data-dir PATH] [--archive-dir PATH] [--date YYYYMMDD|today|yesterday] [--dry-run]
python -m intake_skill retention [--source PATH] [--data-dir PATH] [--archive-dir PATH] [--hot-days N] [--cloud-days N] (--dry-run|--apply)
python -m intake_skill install-cron [--repo-root PATH] [--dry-run]
python -m intake_skill gmail-auth [--credentials PATH] [--token PATH]
python -m intake_skill smtp-auth --user EMAIL [--keychain-service NAME] --password-stdin
python -m intake_skill email-daily [--data-dir PATH] [--date YYYYMMDD|today|yesterday] [--to EMAIL] [--from-email EMAIL] [--token PATH] [--transport gmail-api|smtp] [--smtp-user EMAIL] [--dry-run]
python -m intake_skill install-email-cron [--repo-root PATH] [--to EMAIL] [--from-email EMAIL] [--transport gmail-api|smtp] [--smtp-user EMAIL] (--dry-run|--apply)
python -m intake_skill install-launchd [--repo-root PATH] [--to EMAIL] [--from-email EMAIL] [--transport gmail-api|smtp] [--smtp-user EMAIL] [--postprocess-engine mock|codex|claude] (--dry-run|--apply)
python -m intake_skill scheduler-status [--repo-root PATH]
python -m intake_skill uninstall-launchd [--repo-root PATH] (--dry-run|--apply)
python -m intake_skill dashboard [--source PATH] [--data-dir PATH] [--archive-dir PATH] [--repo-root PATH] [--host HOST] [--port N]
python -m intake_skill make-sample-audio --output PATH [--seconds N]
```

All commands print JSON summaries. Prefer parsing JSON fields instead of scraping prose.

## Artifact Contract

Sync reads only `.qta` and `.m4a` files. It writes normalized audio files under:

```text
data/YYYYMMDD/YYYYMMDD_HHMM_watch.m4a
data/YYYYMMDD/YYYYMMDD_HHMMSS_watch.m4a
data/YYYYMMDD/YYYYMMDD_HHMMSS_SOURCE_TOKEN_watch.m4a
```

The minute-precision form is the default; the source-token form is the stable fallback for new collisions, while matching legacy second-precision files can be adopted. Sync writes copies and conversions through exclusive descriptors in the private `.sync_staging/` tree, validates them, and atomically publishes without replacing a destination that appeared concurrently. Complete destinations are skipped, while incomplete destinations are rebuilt. Re-runs must not collapse multiple sources onto one destination.

ASR writes one CSV per day:

```text
data/YYYYMMDD/transcript_YYYYMMDD.csv
data/YYYYMMDD/transcript_YYYYMMDD.meta.json
```

The CSV header is exactly:

```csv
speaker,content
```

The `speaker` column is blank in current engines. This skill does not infer identity.

The metadata sidecar records the ASR engine, model, language mode, detected languages, audio file paths, and chunk-level `audio_file`, `chunk_index`, `language`, `start`, `end`, and `content`. MLX Qwen3 ASR defaults to `--language auto`, which is a single multilingual pass suitable for Chinese, English, Japanese, and mixed-language notes. Do not run separate per-language passes unless the operator explicitly asks for a debugging comparison.

Postprocess writes:

```text
data/YYYYMMDD/daily_YYYYMMDD.md
data/YYYYMMDD/daily_YYYYMMDD.html
data/YYYYMMDD/meetings/*.md
```

Existing complete synced audio destinations are skipped rather than overwritten. LaunchAgent schedule state lives in `logs/scheduler_state.json`; background output goes to `logs/intake_launchd.out.log` and `logs/intake_launchd.err.log`. Legacy cron backups live under `logs/crontab_backup_*.txt`.

Archive writes:

```text
~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/YYYYMMDD/archive_manifest.json
```

The manifest records each durable copied file's relative path, source path, destination path, byte size, and sha256. Hidden ASR working paths such as `.asr_segments/` are excluded. Repeating an archive with identical destination files skips them; a destination hash mismatch is a hard error. Retention writes Voice Memos cleanup candidate lists under `logs/` but never deletes source Voice Memos files.

Gmail delivery reads `data/YYYYMMDD/daily_YYYYMMDD.html` and sends it as an attachment named `daily_YYYYMMDD.html`. OAuth credentials and tokens default to `~/.intake_skill/`, not the repo. LaunchAgent delivery output goes through the scheduler logs; direct `email-daily` still prints JSON for manual runs.
