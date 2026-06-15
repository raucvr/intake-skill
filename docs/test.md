# Test Plan

## Unit and CLI Tests

The pytest suite runs offline. It creates temporary `.m4a` files, temporary data directories, and fake transcript CSVs. It does not inspect the real Voice Memos folder.

Covered areas:

- Argument parsing and subcommand availability.
- Relative date aliases, including `today` and `yesterday`, resolving to concrete `YYYYMMDD` values at run time.
- Sync dry-run planning, date filtering, and idempotent skip behavior.
- Cron line generation with `--date yesterday`, dry-run output, and non-overwriting backup paths.
- Mock ASR transcript CSV shape with exactly `speaker,content` columns, controlled `--mock-text` content, and deterministic metadata sidecars.
- MLX ASR call shape for automatic multilingual detection and explicit forced-language hints.
- Codex driver prompt construction from the external prompt template with metadata sidecar paths, Chinese-report instructions, and prompt-injection guardrails.
- Mock postprocess markdown, HTML, and meeting-note artifacts.
- Archive dry-run, copy, manifest writing, sha256 verification, idempotent skips, and hash-mismatch failure behavior.
- Retention dry-run/apply behavior for verified old local `.m4a` files, unverified local audio, expired cloud archive day folders, and Voice Memos cleanup candidate lists.
- `run-day` across sync, mock ASR, mock postprocess, archive, and retention, including empty-day skip behavior and no archive on postprocess failure.
- `scheduled-run` catch-up behavior, scheduler state idempotency, lock handling, LaunchAgent plist construction, and migration away from managed cron lines.
- Gmail daily delivery dry-run, missing-report skip behavior, MIME HTML attachment construction, send-only OAuth scope, Gmail API `users.messages.send` call shape, and LaunchAgent email delivery command construction.
- Executable Gherkin scenarios under `features/` through pytest-bdd, covering doctor preflight, synthetic end-to-end catch-up, empty-day skip, LaunchAgent shape, cron migration planning, email skip behavior, idempotency, and retention gates.
- Executable Gherkin safety scenarios in `features/intake_safety.feature`, covering permission-blocked Voice Memos sources surfacing as errors instead of empty days, recording-stamp day filing, sync re-run idempotency, tampered-archive and missing-archive retention gates, postprocess failure blocking archive/email with retry on the next catch-up, active and stale scheduler locks, schedule-time gating with missed-window catch-up, transcript-free email bodies, service-account credential rejection, source Voice Memos never being deleted, and scheduled runs refusing to archive when the default iCloud Drive parent is unavailable.
- Empty-day delivery behavior: a genuinely empty day sends a no-attachment "no recordings" notice instead of silently skipping, the notice contains no transcript content, and a missed nightly run is healed at the 08:00 email trigger by processing first and attaching the real report.
- Scheduler state observability: per-job `completed_at`/`last_attempt_at` timestamps reflect when each job actually finished on the live clock instead of the run start time, and the Codex postprocess command uses `--sandbox workspace-write` with no deprecated flags.
- Dashboard status for LaunchAgent, scheduler state, archive root, hot/cloud retention defaults, verified archive count, and cleanup candidates.
- `doctor` JSON status with explicit path checks.
- Voice Memos source permission diagnostics so macOS privacy blocks report `source_readable: false` instead of silently looking like an empty day.

## Manual Validation

Run these commands from the repo root after installation. Unit tests may use mock engines for deterministic local assertions; the first-run setup guide in `skills/skill_intake.md` requires the sample to pass through real MLX Qwen3 ASR and Codex postprocessing before setup is complete.

```bash
python -m intake_skill --help
python -m intake_skill doctor --source examples/sample_audio --data-dir tmp/validation_data --repo-root .
python -m intake_skill make-sample-audio --output examples/sample_audio/sample.m4a --seconds 1
python -m intake_skill make-sample-audio --output examples/sample_audio/sample.wav --seconds 1
python -m intake_skill sync --source examples/sample_audio --data-dir tmp/validation_data --date 20260512 --dry-run
python -m intake_skill run-day --source examples/sample_audio --data-dir tmp/validation_data --archive-dir tmp/validation_archive --date 20260512 --asr-engine mock --asr-language auto --postprocess-engine mock --mock-text "Installer validation transcript."
python -m intake_skill archive-day --data-dir tmp/validation_data --archive-dir tmp/validation_archive --date 20260512 --dry-run
python -m intake_skill retention --source examples/sample_audio --data-dir tmp/validation_data --archive-dir tmp/validation_archive --repo-root . --dry-run
python -m intake_skill email-daily --data-dir tmp/validation_data --date 20260512 --to user@example.com --dry-run
python -m intake_skill scheduled-run --source examples/sample_audio --data-dir tmp/validation_data --archive-dir tmp/validation_archive --repo-root . --date 20260512 --asr-engine mock --postprocess-engine mock --mock-text "Installer validation transcript." --to user@example.com --force --email-dry-run
python -m intake_skill install-launchd --to user@example.com --dry-run
python -m intake_skill email-daily --data-dir tmp/validation_data --date 20260512 --to user@example.com --transport smtp --smtp-user sender@example.com --dry-run
python -m intake_skill install-launchd --to user@example.com --transport smtp --smtp-user sender@example.com --dry-run
.venv/bin/python -m pytest tests/bdd -q
```

The end-to-end mock validation should copy one sample `.m4a` into `tmp/validation_data/20260512/`, write `transcript_20260512.csv` and `transcript_20260512.meta.json`, write `daily_20260512.md`, `daily_20260512.html`, and `meetings/meeting_20260512.md`, then write `tmp/validation_archive/20260512/archive_manifest.json`. If the sample file timestamp is different from `20260512`, update the command date to the sample file's modification day before running the validation.

For setup validation, install `mlx-qwen3-asr` in the venv, generate a non-private `.m4a` sample, sync it or place it under `tmp/validation_data/YYYYMMDD/`, run `python -m intake_skill asr --data-dir tmp/validation_data --date YYYYMMDD --engine mlx --language auto`, and verify the CSV has exactly `speaker,content` columns with non-empty content plus a metadata sidecar. Then run `archive-day` against a temporary archive dir and verify the archive manifest. This run must force the `Qwen/Qwen3-ASR-1.7B` model download and execution path. If MLX Qwen3 ASR cannot install, download its model, or transcribe the sample on the target Mac, setup is blocked and the exact failing command should be recorded.

During setup, run a trivial non-private prompt through the user's configured Codex CLI:

```bash
codex exec --sandbox workspace-write -c model_reasoning_effort=low "Reply with exactly: intake codex ok"
```

The CLI intentionally omits a `-m` flag so Codex uses the user's configured default model. Codex validation on synthetic sample transcripts is part of the default installer flow.

For Gmail delivery setup, install `.[gmail]`, place a Gmail OAuth desktop credential at `~/.intake_skill/gmail_credentials.json`, run `gmail-auth`, then send one real `email-daily` test for a synthetic or already-generated day. Service account keys should be rejected before OAuth starts. If OAuth setup is unavailable, store a Gmail app password with `smtp-auth --password-stdin` and use `email-daily --transport smtp --smtp-user EMAIL`; the password must remain in Keychain and never appear in LaunchAgent plists, cron, or logs. Install `install-launchd --to EMAIL --apply` only after the operator confirms receipt. Offline tests must not use real Gmail credentials or send live mail.

For live Voice Memos use, run `sync --dry-run` first and inspect the planned destination paths before copying private audio.

## Integration Notes

No live integration tests are enabled by default. MLX Qwen3 ASR depends on operator-installed `mlx-qwen3-asr` and a locally downloaded `Qwen/Qwen3-ASR-1.7B` model. Codex postprocessing depends on a configured `codex` CLI. Gmail API delivery depends on operator-provided OAuth credentials and token files; Gmail SMTP delivery depends on a Keychain-stored app password. iCloud Drive archive validation in tests uses temporary archive directories, not the user's real CloudDocs folder. Offline tests validate the Qwen ASR call shape, language metadata sidecar, Codex prompt text, driver prompt, archive/retention safety, Gmail MIME/API/SMTP send shape, LaunchAgent plist shape, scheduler catch-up/idempotency, and command construction without invoking live integrations.
