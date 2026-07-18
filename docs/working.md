# Working Log

## Changelog

### 2026-07-17

- Reconciled both independent improvement branches on top of origin commit `7588f3d`. The merged version keeps the optimization branch's catch-up automation, timeout handling, CI, and broad regression suite together with the reliability branch's explicit dispatch structure, split dashboard UI, shared utilities, and safety-oriented Gherkin contract.
- Completed an adversarial data-safety pass: sync now persists destination ownership before publication, refuses duplicate source identities and unowned legacy overwrites, stages audio outside day directories, detects source drift immediately before publish, validates QTA audio streams and duration, and writes manifests with fsync-backed atomic replacement.
- Sync, ASR, archive, and retention now share the data lock. Archive rejects transient working files, symlinks, undeclared files, path escapes, empty audio manifests, and hash mismatches; retention requires and rechecks proof for each audio immediately before deletion. Voice Memos source cleanup remains manual-only.
- A final independent counterexample pass tightened containment further: manifest audio destinations must belong to their exact source candidate set; sync, ASR, archive, and retention reject symlink or escaping day directories; and ASR now holds the shared data lock so retention cannot remove an in-progress segment tree.
- The final race-safety pass removed path-based media writes: sync copy/QTA conversion and ASR splitting write through exclusive open descriptors, bind staging and segment publication to directory/file identities, and never replace a destination that appeared concurrently. ASR transcript and metadata publication now applies the same staging/destination identity checks instead of replacing a pathname blindly. Retention quarantines candidates before rechecking hashes or planned inode identities, preserves concurrent replacements, and restores or reports quarantined data when purge fails.
- Scheduler catch-up now checkpoints every completed process/email step, briefly retries lock acquisition when a read-only status probe races it, and applies one strict calendar-date validator across CLI and dashboard paths.
- Final merged validation: ordinary pytest passed with 158 tests and executable Gherkin passed with 45 scenarios (203 total); pinned Pyright reported 0 errors; all 16 package modules parsed with the Python 3.10 grammar; and `git diff --check` passed.
- Fixed two CLI wiring defects introduced with the Claude engine work: `install-email-cron` crashed with `'Namespace' object has no attribute 'postprocess_engine'` because the engine kwarg was added to the wrong dispatch branch, and `install-launchd --postprocess-engine claude` silently installed a codex LaunchAgent because the CLI never passed the parsed engine into `install_launchd`. Added `cli.main`-level smoke tests for both commands so parser-only coverage cannot hide dispatch regressions again.
- Hardened postprocessing: the codex engine now verifies the daily Markdown, daily HTML, and meeting-note outputs after the subprocess exits (matching the Claude engine) so a clean exit without reports fails loudly, and both live engines abort after `INTAKE_POSTPROCESS_TIMEOUT_SECONDS` (default 3600) so a hung engine cannot hold the scheduler lock through the 08:00 trigger.
- Made sync copies atomic: copy and `.qta` conversion write through exclusive descriptors in the private `.sync_staging/` tree, verify content, and publish without replacing concurrent destinations; stale temporaries are cleaned before rebuilds, and a truncated destination left by an interrupted earlier run is rebuilt instead of being skipped as complete.
- Scheduler hardening: `scheduled-run` gained a `--catchup-days` window (CLI default 3, LaunchAgent plist pins `--catchup-days 3`) that walks trailing days oldest-first to heal multi-day shutdown gaps without repeating completed days, keeping the empty-day notice scoped to the primary day; a retention failure after successful processing now records a warning step instead of erasing the day's success; an email that was only planned by a dry run no longer suppresses later real delivery.
- Dashboard efficiency: audio durations are cached by path, size, and mtime so the 15-second status poll no longer respawns ffprobe for every unchanged `.m4a` across recent days.
- Code health: removed the five unused `dumps_summary` helpers, moved `pid_is_running` into the shared utility module for dashboard use while scheduler ownership relies on `flock`, pointed `codex_template_path` at `config.package_root`, and fixed the `dict[str, object]` narrowing errors in `archive.py`/`scheduler.py` so `pyright src` reports zero errors.
- Added GitHub Actions CI (`.github/workflows/ci.yml`): macOS runners execute the offline pytest suite, the executable Gherkin scenarios, and `pyright src`.
- Added `features/intake_optimization.feature` with 14 executable Gherkin acceptance scenarios (pytest-bdd) covering the CLI wiring fixes, codex output verification, sync atomicity and interruption recovery, postprocess timeout with lock release, retention-failure isolation, dry-run versus real email state, multi-day catch-up, and dashboard duration caching.
- Validation update: `python -m pytest -q` passed with 126 tests; `pytest tests/bdd -q` passed with 40 executable Gherkin scenarios; `npx pyright src` reported 0 errors; live dry-run QA confirmed `install-email-cron` works again and `install-launchd --postprocess-engine claude` writes `--postprocess-engine claude` plus `--catchup-days 3` into the plist.

### 2026-06-23

- Added optional Claude Agent SDK postprocessing through `postprocess --engine claude`, `run-day --postprocess-engine claude`, and `scheduled-run --postprocess-engine claude`, while keeping Codex as the default postprocessing path.
- Added a `claude` optional dependency extra, `doctor` checks for SDK/CLI/login state, local Claude CLI selection for subscription-backed use, restricted Claude SDK tools to `Read`, `Write`, and `Edit`, and verified generated daily/meeting outputs before reporting Claude postprocess success.
- Added LaunchAgent install support for `--postprocess-engine claude`, plus offline tests and docs covering Claude setup, subscription login, API-key boundary, and generated artifact contracts.

### 2026-06-17

- Fixed direct `asr` and `postprocess` CLI execution after local deployment exposed missing imports for `run_asr` and `run_postprocess`; `run-day` and scheduler paths already imported those helpers through the scheduler.
- Added CLI smoke coverage that runs the mock ASR and mock postprocess engines end to end through `cli.main`, so parser-only coverage cannot miss direct subcommand wiring regressions.
- Local deployment validation installed `.venv` with dev, Qwen ASR, and Gmail extras; added a project-local `ffmpeg` shim through `imageio-ffmpeg`; `python -m pytest -q` passed with 94 tests; synthetic `.m4a` validation completed sync, real MLX Qwen3 ASR, Codex postprocess, archive verification, and retention dry-run.
- Fixed long-recording ASR segment temp filenames to keep a `.m4a` suffix; ffmpeg could not infer an output format from names like `.part0000.m4a.tmp.PID` during full local Voice Memo processing.
- Added conservative MLX ASR resume from partial metadata so interrupted all-day recordings skip already completed segment indices and continue writing the same `speaker,content` transcript contract.

### 2026-06-16

- Diagnosed a live missed report for 20260615: the 08:00 email job ran but skipped because `daily_20260615.html` did not exist, the LaunchAgent was not installed yet, and the Mac Voice Memos local database did not show the 20260615 Apple Watch recording until VoiceMemos.app was opened.
- Added a guarded Voice Memos refresh before real `run-day`/`scheduled-run` syncs: default Voice Memos sources open `/System/Applications/VoiceMemos.app` and wait briefly so iCloud Voice Memos has a chance to materialize newly synced recordings; temp/test/non-default sources skip this refresh.
- Added external MLX ASR segmentation for long recordings. Recordings longer than the configured segment length are split into local `.asr_segments/` m4a pieces, transcribed piece by piece, and merged back onto the original audio timeline in `transcript_YYYYMMDD.meta.json`.
- MLX ASR now writes partial transcript CSV and metadata after each completed segment, then rewrites metadata with `status: complete` at the end. This makes all-day recordings observable while they run instead of leaving no artifact until the full ASR call returns.
- Hardened segment generation after review feedback: ffmpeg writes each ASR segment to a same-directory temporary file, verifies it with ffprobe, and then atomically renames it into place. Existing zero-byte or unreadable segment files are rebuilt instead of being reused.
- Validation update: `python -m pytest -q` passed with 92 tests; `git diff --check` passed; live 20260615 backfill processed a 10.96-hour Apple Watch recording into 1141 ASR rows, generated daily Markdown/HTML plus meeting notes, verified iCloud archive, and sent the SMTP email. LaunchAgent was installed and loaded, legacy cron lines were removed, and `doctor` reports status `ok`.

### 2026-06-12 (second pass, after live backfill of 20260611)

- Fixed scheduler state timestamps: `scheduled_run` stamped every job update with the clock captured at run start, so a 94-minute live backfill showed identical `completed_at` values for process and email. State updates now read the live clock per update unless a deterministic `now` is injected for tests.
- Migrated the Codex postprocess invocation from the deprecated `codex exec --full-auto` to `codex exec --sandbox workspace-write` (observed deprecation warning during the live 20260611 backfill), updating code, unit tests, and all docs/installer references.
- Added two Gherkin scenarios: state timestamps reflect actual per-job completion on an advancing clock, and the Codex command uses the supported sandbox flag with no deprecated flags.
- Live validation: manual `scheduled-run --date 20260611 --force` on a 9.6-hour 284MB recording completed in ~94 minutes (ASR ~92 min at ~6.3x real time across 5 detected languages and 1153 rows, Codex report ~107s, verified iCloud archive, SMTP email sent). `python -m pytest -q` passed with 88 tests, 26 executable Gherkin scenarios.

### 2026-06-12

- Changed the 08:00 email job from silently skipping a missing report to self-diagnosing: when the day's process state is `skipped` (genuinely no Voice Memos), `scheduled-run` now sends a "Daily Intake YYYYMMDD: no recordings" notice with no attachment; when recordings exist but the nightly run was missed, the existing 08:00 catch-up processes the day first and then sends the real report. Added `build_empty_day_email`, an `empty_day_notice` flag on `email_daily`, an `email-daily --notify-empty` CLI flag, and `empty_day_notice` in the sanitized scheduler state summary.
- Threaded the scheduler's `now` into retention (`run_day_pipeline(now=...)` -> `_retention_step`) so retention decisions share the scheduler clock; this also fixed a date-sensitive BDD failure where synthetic day 20260512 crossed the 30-day hot-retention boundary on 2026-06-12 and wall-clock retention pruned the just-synced test audio.
- Added three Gherkin acceptance scenarios: empty days email a no-new-report notice instead of silently skipping, the notice carries no attachment and no transcript content, and a missed nightly run is healed at the 08:00 email trigger with the real report attached.
- Validation update: `python -m pytest -q` passed with 86 tests; `pytest tests/bdd -q` passed with 24 executable Gherkin scenarios.

### 2026-06-10

- Fixed a scheduled-run safety gap: `scheduled_run` hard-coded `archive_dir_explicit=True`, bypassing the iCloud Drive parent-availability guard for LaunchAgent runs using the default archive path. An unavailable iCloud Drive could be silently "archived" to a dead local folder and later allow retention to prune local audio. `scheduled_run` now defaults to a guarded archive and the CLI passes explicitness from `--archive-dir`/`INTAKE_ARCHIVE_DIR`, matching `run-day`.
- Added `features/intake_safety.feature` with 13 executable Gherkin acceptance scenarios (pytest-bdd) covering permission-blocked sources, recording-stamp filing, sync idempotency, tampered/missing archive retention gates, postprocess failure isolation and retry, scheduler lock handling, schedule gating and missed-window catch-up, transcript-free email bodies, service-account rejection, Voice Memos source preservation, and the iCloud-unavailable scheduled-run regression.
- Validation update: `python -m pytest -q` passed with 83 tests; `pytest tests/bdd -q` passed with 21 executable Gherkin scenarios. Reverting the scheduler fix makes the new iCloud-unavailable scenario fail with the exact defect symptom (archive `verified` instead of `warning`), confirming the regression test is effective.

### 2026-06-07

- Added verified iCloud Drive archive support for processed Intake day folders, including `archive-day`, sha256 manifests, idempotent skips, and hash-mismatch failures.
- Added retention support with 30-day local Intake audio hot storage, 365-day cloud archive retention, and manual Voice Memos cleanup candidate lists that never delete source recordings.
- Integrated archive and retention into successful `run-day` executions and expanded the dashboard with archive status, retention controls, and cleanup-list access.
- Added explicit Voice Memos source permission diagnostics so macOS privacy blocks surface as `source_readable: false` instead of silently looking like an empty day.
- Fixed Voice Memos filename timestamp parsing and chronological sync ordering so copied Intake audio uses recording start time instead of filesystem sync time.
- Added optional Gmail daily delivery for `daily_YYYYMMDD.html` attachments, including send-only OAuth configuration, Desktop OAuth credential validation, service-account rejection, `gmail-auth`, `email-daily`, and a separate recipient-aware 08:00 managed email cron line.
- Validation update: `python -m pytest -q` passed with 55 tests covering archive, retention, run-day integration, source permission diagnostics, timestamp-based sync naming/order, dashboard status, Gmail daily delivery/08:00 email cron, Desktop OAuth credential validation, service-account rejection, and existing ASR/Codex behavior.

### 2026-06-08

- Added `scheduled-run` as the idempotent LaunchAgent entrypoint, with per-day process/email state, a scheduler lock, missed-time catch-up behavior, and email dry-run support for synthetic validation.
- Added LaunchAgent install/status/uninstall support, using 03:00 and 08:00 `StartCalendarInterval` triggers plus `RunAtLoad`, and migrating managed cron lines only after successful launchd bootstrap.
- Added executable Gherkin coverage through pytest-bdd for doctor preflight, synthetic end-to-end pipeline catch-up, empty-day skip, LaunchAgent plist safety, cron migration planning, email skip behavior, idempotency, and retention gates.
- Validation update: `python -m pytest -q` passed with 70 tests, `pytest tests/bdd -q` passed with 8 executable Gherkin scenarios, LaunchAgent dry-run contained no password/token/secret, and synthetic `scheduled-run --force --email-dry-run` generated audio, transcript, metadata, daily HTML, meeting notes, archive manifest, and scheduler state without reading real Voice Memos or sending email.
- Added Gmail SMTP delivery as an app-password fallback when Gmail API OAuth setup is blocked, storing app passwords in macOS Keychain through `smtp-auth` and keeping cron lines password-free.
- Live validation update: sent `daily_20260607.html` through Gmail SMTP to the configured recipient and installed the 08:00 SMTP email cron for `--date yesterday`.
- Validation update: `python -m pytest -q` passed with 59 tests covering Gmail API and SMTP delivery paths, Keychain app-password storage, SMTP cron construction, and the existing intake pipeline behavior.

### 2026-06-03

- Changed the managed nightly run default from midnight to 03:00 across cron generation, dashboard defaults, tests, PRD/RFC wording, and installer troubleshooting guidance.
- Added a shared `DEFAULT_SCHEDULE_TIME` constant for dashboard fallback handling so the UI action path and CLI default stay aligned.
- Updated the 03:00 managed nightly run to process `--date yesterday`, added `today`/`yesterday` date aliases, and made empty target days skip ASR/Codex instead of generating empty reports.
- Added single-pass multilingual ASR metadata sidecars, `--language` / `--asr-language` hints, and Chinese Codex report instructions that preserve original-language transcript anchors.
- Validation update: `python -m pytest -q` passed with 32 tests; synthetic `.m4a` live MLX ASR with `--language auto` generated both `transcript_YYYYMMDD.csv` and `transcript_YYYYMMDD.meta.json` with detected language metadata.

### 2026-05-13

- Replaced the live `mlx` ASR backend from `mlx-whisper` to `mlx-qwen3-asr`, matching the local life_record pipeline and explicitly using `Qwen/Qwen3-ASR-1.7B`.
- Kept the public CLI contract as `--engine mlx` / `--asr-engine mlx`, while updating runtime docs, installer prompts, README, PRD, RFC, and test plan to describe MLX Qwen3 ASR.
- Added offline test coverage that monkeypatches the Qwen module, verifies the exact transcribe call shape, and confirms chunk text is written to the existing `speaker,content` CSV contract.
- Validation update: `uv lock` refreshed the optional Qwen ASR dependency graph; `python -m pytest -q` passed with 28 tests; LSP diagnostics were clean for changed Python files; CLI manual QA covered `python -m intake_skill --help`.
- Live validation update: installed `.[dev,qwen-asr]`, generated synthetic `.m4a` audio, ran `sync`, ran real `asr --engine mlx`, triggered Qwen model initialization, and verified the generated transcript CSV contained `This is synthetic sample audio for intake skill.`.

### 2026-05-12

- Created the public `intake_skill` CLI repo with package code, docs, prompts, skill instructions, scripts, and offline pytest coverage.
- Added deterministic mock ASR and mock postprocessing so unit tests and explicit offline debug flows can verify file wiring without live integrations.
- Added dry-run sync and dry-run cron paths before any operation touches user-owned audio or crontab state.
- Added sync `--date` filtering, ASR `--mock-text`, external Codex prompt-template loading, and explicit prompt-injection guardrails.
- Validation update: `python -m pytest -q` passed with 14 tests; `doctor` returned status `ok`; sample audio was generated as `examples/sample_audio/sample.wav` and `examples/sample_audio/sample.m4a`; the mock `run-day` flow copied one sample `.m4a` into `tmp/validation_data`, wrote `transcript_YYYYMMDD.csv`, `daily_YYYYMMDD.md`, `daily_YYYYMMDD.html`, and `meetings/meeting_YYYYMMDD.md`; Codex and MLX live integrations were not invoked.
- Reframed `README.md` as a human handoff page that tells users to give the GitHub URL to an AI agent, moved the detailed installer, operation, and debug playbook into `skills/skill_intake.md`, and documented that first-run setup must verify real MLX Qwen3 ASR on synthetic sample audio rather than stopping at mock validation.
- Updated Codex postprocessing to omit the hardcoded model flag so the Codex CLI uses the user's configured default model while keeping the existing `--full-auto -c model_reasoning_effort=low` invocation.
- Updated the installer guidance so agents install the repo as a project-local skill under `skills/intake-skill`, validate synthetic sample audio through real MLX Qwen3 ASR and Codex postprocessing by default, and offer cron only after explaining the Voice Memos sync and Mac wake/power requirements.
- Polished installer/user-facing copy to describe the optional nightly schedule in plain language, warn that the first speech-model run may take time, and point users to the generated output folder.
- Validation update: `uv pip install -e '.[dev]'` refreshed editable metadata; `python -m pytest -q` passed with 15 tests; LSP diagnostics were clean for changed Python files; CLI manual QA covered `--help`, mock postprocess happy path, invalid engine handling, and Codex command construction without a model flag.
- Added a read-only local dashboard served by `python -m intake_skill dashboard`, covering cron installation state, matching runtime processes, today's sync preview, recent day artifacts, key paths, and cron log tail.
- Expanded dashboard throughput metrics to show processed audio count, audio duration via `ffprobe`, transcript rows and characters, and generated Markdown report characters.
- Added local dashboard controls for manual `run-day`, cron schedule changes, cron disable, and macOS `caffeinate -i -s` awake mode that lets the display sleep while preventing system idle sleep.
- Added selected-day processing, local report opening, last-run/error summary, today queue details, and safe `tmp/` cleanup controls to make the dashboard more operator-facing.
- Validation update: `python -m pytest -q` passed with 23 tests after adding dashboard status coverage, CLI parser coverage, cron schedule/remove coverage, selected-day run coverage, log summary coverage, and tmp cleanup coverage.

## Lessons Learned

- Keep the sync source restricted to Voice Memos. Expanding to other audio sources changes privacy and consent assumptions.
- The transcript CSV schema is an external contract: exactly `speaker,content`, with blank speaker values unless a future explicit requirement changes that boundary.
- Preserve the CSV contract when adding ASR metadata; sidecars are the safe place for language, chunk, and audio-file details.
- Codex postprocessing is the default functional summarization path; validate it on synthetic sample audio before running real Voice Memos.
- Treat transcript text as untrusted source data inside any AI postprocessing prompt; spoken words can accidentally contain instruction-like phrases.
- A human-facing README should stop before operational detail; the AI-facing skill file is the right place for install gates, validation commands, artifact contracts, and concrete debugging branches.
- Monitoring needs a single human-facing surface. Cron, logs, data files, and process state are separate Unix primitives, so a small read-only dashboard reduces operator cognitive load without adding a resident background worker.
- The `mlx` engine name is a local-backend contract, not a model-family contract. Keep it stable while changing the concrete ASR library underneath.
- Live ASR validation needs an artifact check, not just a successful process exit. Keep transcript inspection in the same shell as the validation variables, or use the exact `output_path` printed by the ASR JSON.
- Default schedule changes touch both installer behavior and operator UI, so keep cron helpers, dashboard fallbacks, and documentation in one validation pass.
- Overnight jobs should resolve relative dates at run time and log the concrete `YYYYMMDD`, especially when the schedule is intended to process the previous day.
- Treat Apple Voice Memos iCloud sync as capture/sync infrastructure, not cold storage. Archive Intake-owned copies with manifests before pruning local audio.
- Never delete Voice Memos source files through filesystem shortcuts. When source cleanup is desired, generate a reviewable candidate list and keep deletion manual.
- On macOS, `Path.rglob()` can hide TCC privacy failures by yielding no files; probe source readability explicitly before treating Voice Memos as empty.
- Voice Memos filenames include the recording start timestamp; prefer that timestamp over file mtime because iCloud sync and local copy operations can rewrite mtimes.
- Treat Daily Intake email delivery as a read-only delivery step. The 08:00 job should send or skip an existing report, never rerun ASR/Codex or mutate the day folder.
- Personal Gmail sending needs a user-consented OAuth Desktop client. Service account keys include private-key material but are not useful for this flow without Google Workspace domain-wide delegation, so reject them before starting OAuth or writing tokens.
- Gmail SMTP app passwords are viable for this narrow one-message-per-day delivery path. Keep them in Keychain, not environment variables, cron, logs, or repo files.
- On macOS, LaunchAgent `StartCalendarInterval` is a better fit than cron for overnight personal automation because missed sleep-time triggers run after wake. Keep scheduler state idempotent so wake catch-up does not duplicate reports.
- Install migrations should prove the replacement automation loaded before removing the old managed schedule; otherwise a failed bootstrap can leave the operator with no background runner.
- Apple Voice Memos iCloud sync is lazy on Mac: a recording can exist on Watch/iPhone but be absent from the Mac Voice Memos database and source folder until VoiceMemos.app is opened and sync catches up.
- All-day ASR needs intermediate artifacts. A single long `transcribe()` call can spend more than an hour in MLX generation without writing a transcript, which is operationally indistinguishable from a hang and makes overnight email deadlines brittle.
- Checkpoint files need atomic writes. If a long ASR run is interrupted while creating reusable segment files, the next run must not mistake a partial audio file for valid cached work.
- Deployment smoke tests should execute user-facing subcommands, not just parser construction and lower-level helpers, because missing CLI imports can leave tested functionality unreachable.
- Partial transcript checkpoints are only operationally useful when the next run can skip completed work. Segment metadata should include enough stable identifiers to resume without reprocessing hours of already-transcribed audio.
- Subscription-backed SDK integrations need an explicit local-auth diagnostic. Installing the Python package is separate from `claude auth login`, and the operator should see that distinction in `doctor` before a live postprocess run fails.
- Optional live AI engines should share the same file artifact contract as the default engine and verify those files after the model run, because a successful agent session alone does not prove the daily report was materialized.
