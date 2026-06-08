# Working Log

## Changelog

### 2026-06-07

- Added verified iCloud Drive archive support for processed Intake day folders, including `archive-day`, sha256 manifests, idempotent skips, and hash-mismatch failures.
- Added retention support with 30-day local Intake audio hot storage, 365-day cloud archive retention, and manual Voice Memos cleanup candidate lists that never delete source recordings.
- Integrated archive and retention into successful `run-day` executions and expanded the dashboard with archive status, retention controls, and cleanup-list access.
- Added explicit Voice Memos source permission diagnostics so macOS privacy blocks surface as `source_readable: false` instead of silently looking like an empty day.
- Fixed Voice Memos filename timestamp parsing and chronological sync ordering so copied Intake audio uses recording start time instead of filesystem sync time.
- Added optional Gmail daily delivery for `daily_YYYYMMDD.html` attachments, including send-only OAuth configuration, Desktop OAuth credential validation, service-account rejection, `gmail-auth`, `email-daily`, and a separate recipient-aware 08:00 managed email cron line.
- Validation update: `python -m pytest -q` passed with 55 tests covering archive, retention, run-day integration, source permission diagnostics, timestamp-based sync naming/order, dashboard status, Gmail daily delivery/08:00 email cron, Desktop OAuth credential validation, service-account rejection, and existing ASR/Codex behavior.

### 2026-06-08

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
