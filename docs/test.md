# Test Plan

## Unit and CLI Tests

The pytest suite runs offline. It creates temporary `.m4a` files, temporary data directories, and fake transcript CSVs. It does not inspect the real Voice Memos folder.

Covered areas:

- Argument parsing, parser/handler registry parity, and an offline dispatch smoke test for every subcommand.
- Relative date aliases, including `today` and `yesterday`, resolving to concrete `YYYYMMDD` values at run time, plus rejection of impossible calendar dates.
- Sync dry-run planning, strict date filtering, stable same-minute collision fallbacks, duplicate source-ID refusal before writes, manifest destinations constrained to the exact source candidate set, persisted source-to-destination ownership, symlink-day refusal, truncated-destination rebuilds, source-drift refusal before publication, external staging cleanup after interruption, descriptor-bound staging writes, staging-symlink swap refusal, and fsync-backed no-replace atomic publication.
- Cron line generation with `--date yesterday`, dry-run output, and non-overwriting backup paths.
- Mock ASR transcript CSV shape with exactly `speaker,content` columns, controlled `--mock-text` content, and deterministic metadata sidecars.
- MLX ASR call shape for automatic multilingual detection and explicit forced-language hints.
- Codex driver prompt construction from the external prompt template with metadata sidecar paths, Chinese-report instructions, and prompt-injection guardrails.
- Claude Agent SDK driver wiring with restricted `Read`, `Write`, and `Edit` tools, local Claude CLI selection, subscription-auth summary, and generated-output verification.
- Mock postprocess markdown, HTML, and meeting-note artifacts.
- QTA conversion requires an audio stream, source/output duration consistency, explicit ffmpeg audio mapping, and persistent destination ownership across a publish-before-manifest interruption.
- Archive dry-run, shared data-lock exclusion, source/destination symlink refusal, `.asr_segments/` and stale atomic-temporary exclusion, exact manifest tree verification, sha256 verification, idempotent skips, and hash-mismatch failure behavior.
- ASR sharing the data lock with retention, refusing symlink day directories, binding segment directories and files to opened descriptors, writing ffmpeg output through an exclusive file descriptor, refusing concurrent or symlink-based segment replacement, and publishing transcript/metadata outputs only when their staging and destination identities still match.
- Retention dry-run/apply behavior with per-audio archive proof, direct non-symlink day containment, quarantine-first deletion, deletion-time proof/hash rechecks, planned inode binding for working and cloud directories, purge-failure recovery, verified old `.asr_segments/`, unverified local audio and working segments, expired exact cloud archive day folders, and Voice Memos cleanup candidate lists.
- `run-day` across sync, mock ASR, mock postprocess, archive, and retention, including empty-day skip behavior and no archive on postprocess failure.
- `scheduled-run` multi-day catch-up behavior, per-step state checkpoints before a later interruption, scheduler state idempotency, real cross-process kernel-lock contention, transient status-probe retry, reuse of unlocked empty/corrupt lock files, automatic release after holder exit, LaunchAgent plist construction, and migration away from managed cron lines.
- Gmail daily delivery dry-run, missing-report skip behavior, MIME HTML attachment construction, send-only OAuth scope, Gmail API `users.messages.send` call shape, and LaunchAgent email delivery command construction.
- Executable Gherkin scenarios under `features/` through pytest-bdd, covering doctor preflight, synthetic end-to-end catch-up, empty-day skip, LaunchAgent shape, cron migration planning, email skip behavior, idempotency, and retention gates.
- Executable Gherkin safety scenarios in `features/intake_safety.feature`, covering permission-blocked Voice Memos sources surfacing as errors instead of empty days, recording-stamp day filing, sync re-run idempotency, tampered-archive and missing-archive retention gates, postprocess failure blocking archive/email with retry on the next catch-up, active and stale scheduler locks, schedule-time gating with missed-window catch-up, transcript-free email bodies, service-account credential rejection, source Voice Memos never being deleted, and scheduled runs refusing to archive when the default iCloud Drive parent is unavailable.
- Empty-day delivery behavior: a genuinely empty day sends a no-attachment "no recordings" notice instead of silently skipping, the notice contains no transcript content, and a missed nightly run is healed at the 08:00 email trigger by processing first and attaching the real report.
- Scheduler state observability: per-job `completed_at`/`last_attempt_at` timestamps reflect when each job actually finished on the live clock instead of the run start time, and the Codex postprocess command uses `--sandbox workspace-write` with no deprecated flags.
- Dashboard status for LaunchAgent, scheduler state, archive root, hot/cloud retention defaults, verified archive count, and cleanup candidates.
- `doctor` JSON status with explicit path checks.
- Voice Memos source permission diagnostics so macOS privacy blocks report `source_readable: false` instead of silently looking like an empty day.
- CLI wiring smoke coverage that executes every parser subcommand through the command-handler table without touching host services, plus `cli.main` coverage for `install-email-cron --dry-run` and `install-launchd --dry-run` that asserts the selected postprocess engine reaches the LaunchAgent program arguments and plist.
- Codex postprocess hardening: missing daily reports fail the run even when the codex CLI exits 0, `INTAKE_POSTPROCESS_TIMEOUT_SECONDS` parsing, and timeout errors for both codex and claude engines that name the setting.
- Atomic and collision-safe sync behavior: multiple recordings from one minute remain distinct across re-runs and late arrivals, truncated destinations are rebuilt, interrupted copies leave no visible partial destination, and undersized copies fail before publishing.
- Scheduler hardening: multi-day catch-up windows process missed days oldest-first without repeating completed days, a retention failure downgrades to a warning while the process day stays successful, and a dry-run planned email does not suppress later real delivery.
- Dashboard audio-duration caching keyed by path, size, and mtime so unchanged files are probed once and changed files re-probe.
- Executable Gherkin optimization scenarios in `features/intake_optimization.feature`, covering the CLI wiring fixes, codex output verification, sync atomicity, postprocess timeout with lock release, retention-failure isolation, dry-run versus real email state, multi-day catch-up, and dashboard duration caching.
- Executable Gherkin reliability scenarios in `features/intake_reliability.feature`, covering same-minute recording preservation, ASR working-segment archive/retention boundaries, unlocked scheduler-lock-file reuse, and real calendar-date validation. Interrupted-copy recovery, missing postprocess artifacts, and active lock exclusion remain covered by the optimization and safety features.

GitHub Actions runs ordinary tests and BDD separately on macOS with Python 3.10 and 3.12, then runs pinned Pyright against `src`. Separating `tests/bdd` from the ordinary-test command avoids executing the Gherkin suite twice.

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
python -m intake_skill scheduled-run --source examples/sample_audio --data-dir tmp/validation_data --archive-dir tmp/validation_archive --repo-root . --date 20260512 --catchup-days 3 --asr-engine mock --postprocess-engine mock --mock-text "Installer validation transcript." --to user@example.com --force --email-dry-run
python -m intake_skill install-launchd --to user@example.com --dry-run
python -m intake_skill email-daily --data-dir tmp/validation_data --date 20260512 --to user@example.com --transport smtp --smtp-user sender@example.com --dry-run
python -m intake_skill install-launchd --to user@example.com --transport smtp --smtp-user sender@example.com --dry-run
python -m pytest tests --ignore=tests/bdd -q
python -m pytest tests/bdd -q
npx --yes pyright@1.1.402 --pythonpath "$(which python)" src
```

The end-to-end mock validation should copy one sample `.m4a` into `tmp/validation_data/20260512/`, write `transcript_20260512.csv` and `transcript_20260512.meta.json`, write `daily_20260512.md`, `daily_20260512.html`, and `meetings/meeting_20260512.md`, then write `tmp/validation_archive/20260512/archive_manifest.json`. If the sample file timestamp is different from `20260512`, update the command date to the sample file's modification day before running the validation.

For setup validation, install `mlx-qwen3-asr` in the venv, generate a non-private `.m4a` sample, sync it or place it under `tmp/validation_data/YYYYMMDD/`, run `python -m intake_skill asr --data-dir tmp/validation_data --date YYYYMMDD --engine mlx --language auto`, and verify the CSV has exactly `speaker,content` columns with non-empty content plus a metadata sidecar. Then run `archive-day` against a temporary archive dir and verify the archive manifest. This run must force the `Qwen/Qwen3-ASR-1.7B` model download and execution path. If MLX Qwen3 ASR cannot install, download its model, or transcribe the sample on the target Mac, setup is blocked and the exact failing command should be recorded.

During setup, run a trivial non-private prompt through the user's configured Codex CLI:

```bash
codex exec --sandbox workspace-write -c model_reasoning_effort=low "Reply with exactly: intake codex ok"
```

The CLI intentionally omits a `-m` flag so Codex uses the user's configured default model. Codex validation on synthetic sample transcripts is part of the default installer flow.

Claude Agent SDK validation is optional and should be run only when the operator requests Claude-backed postprocessing:

```bash
uv pip install -e '.[claude]'
claude auth status
claude -p --output-format json "Reply with exactly: intake claude ok"
python -m intake_skill postprocess --data-dir tmp/validation_data --date YYYYMMDD --engine claude
```

For subscription-backed local use, `claude auth status` must report `loggedIn: true`; otherwise run `claude auth login` interactively and retry. Claude mode writes `claude_postprocess_prompt_YYYYMMDD.md` and must create the same daily Markdown, daily HTML, and meeting-note Markdown contract as Codex.

For Gmail delivery setup, install `.[gmail]`, place a Gmail OAuth desktop credential at `~/.intake_skill/gmail_credentials.json`, run `gmail-auth`, then send one real `email-daily` test for a synthetic or already-generated day. Service account keys should be rejected before OAuth starts. If OAuth setup is unavailable, store a Gmail app password with `smtp-auth --password-stdin` and use `email-daily --transport smtp --smtp-user EMAIL`; the password must remain in Keychain and never appear in LaunchAgent plists, cron, or logs. Install `install-launchd --to EMAIL --apply` only after the operator confirms receipt. Offline tests must not use real Gmail credentials or send live mail.

For live Voice Memos use, run `sync --dry-run` first and inspect the planned destination paths before copying private audio.

## Integration Notes

No live integration tests are enabled by default. MLX Qwen3 ASR depends on operator-installed `mlx-qwen3-asr` and a locally downloaded `Qwen/Qwen3-ASR-1.7B` model. Codex postprocessing depends on a configured `codex` CLI. Claude postprocessing depends on the optional `claude-agent-sdk` package and a configured `claude` CLI or Anthropic API key. Gmail API delivery depends on operator-provided OAuth credentials and token files; Gmail SMTP delivery depends on a Keychain-stored app password. iCloud Drive archive validation in tests uses temporary archive directories, not the user's real CloudDocs folder. Offline tests validate the Qwen ASR call shape, language metadata sidecar, Codex and Claude prompt drivers, archive/retention safety, Gmail MIME/API/SMTP send shape, LaunchAgent plist shape, scheduler catch-up/idempotency, and command construction without invoking live integrations.
