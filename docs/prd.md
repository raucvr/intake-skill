# Product Requirements Document

## Purpose

`intake_skill` gives AI agents a predictable project-local interface for processing Apple Voice Memos into daily artifacts. The primary user is an installer or maintenance agent, not a human clicking through a desktop app.

The project deliberately starts with a narrow scope. It reads files that Voice Memos has already synced to the Mac, normalizes them into dated folders, creates a transcript CSV through a selected ASR engine, and turns that transcript into daily markdown, HTML, and meeting-note files.

## Users

The direct user is an AI coding or operations agent that needs a stable terminal contract. The human operator benefits from predictable local files, dry-run sync, offline tests, and clear runtime defaults.

## Requirements

The CLI must expose `doctor`, `sync`, `asr`, `postprocess`, `archive-day`, `retention`, `run-day`, `install-cron`, `gmail-auth`, `email-daily`, `install-email-cron`, and `make-sample-audio`. Commands should print JSON summaries. The normal installation path validates synthetic sample audio end to end through real MLX Qwen3 ASR, Codex postprocessing, and archive manifest verification before touching real Voice Memos.

Sync is Voice Memos only. The default source is `~/Library/Group Containers/group.com.apple.VoiceMemos.shared/Recordings/`. It discovers `.qta` and `.m4a` files and writes them to `data/YYYYMMDD/YYYYMMDD_HHMM_watch.m4a`. Repeated runs must skip existing outputs rather than overwrite them.

ASR writes `transcript_YYYYMMDD.csv` with exactly `speaker,content` columns and `transcript_YYYYMMDD.meta.json` with language metadata. There is no speaker recognition. Mock ASR must work offline and write deterministic metadata. MLX Qwen3 ASR defaults to one automatic multilingual pass for mixed Chinese, English, Japanese, and other supported languages; forced language is available only as an explicit debugging or special-case option. First-run setup must also verify the real MLX Qwen3 ASR path by installing `mlx-qwen3-asr`, downloading or initializing `Qwen/Qwen3-ASR-1.7B` through a synthetic sample transcription, and confirming the transcript CSV and metadata sidecar contracts. If the target Mac cannot complete that path, setup should be marked blocked with the exact reason.

Postprocessing supports `codex` as the functional summarization path and keeps `mock` for unit tests and explicit offline debugging. Codex mode is the default summarization path and calls the operator's configured Codex CLI through `codex exec --full-auto -c model_reasoning_effort=low`. The CLI must not pass a hardcoded Codex model flag, so Codex uses the user's configured default model. Codex reports should be written in Chinese while preserving original-language transcript anchors.

Archive writes the processed Intake day folder to iCloud Drive, defaulting to `~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/`. Each archived day must include `archive_manifest.json` with file paths, byte sizes, sha256 hashes, and verification timestamps. Archive is copy-then-verify; destination hash mismatches are hard errors.

Retention defaults to 30 local hot days for Intake `.m4a` files and 365 days for cloud archive day folders. Local retention may delete only `data/YYYYMMDD/*.m4a` for days with verified archive manifests and must keep transcripts, metadata, daily reports, HTML, and meeting notes. Voice Memos source recordings are never deleted by the CLI; retention may write manual cleanup candidate lists under `logs/`.

Cron installation must back up the current crontab and append one 03:00 line that runs `run-day --date yesterday --asr-engine mlx --postprocess-engine codex`. It must support `--dry-run` and never overwrite backup files. If `run-day` finds no `.m4a` files for the target day after sync, it should skip ASR, postprocessing, archive, and retention rather than generating empty artifacts.

Gmail delivery is optional. The Gmail API path must use a Gmail OAuth desktop credential with only the `https://www.googleapis.com/auth/gmail.send` scope and store tokens outside the repo by default under `~/.intake_skill/`. Service account keys are unsupported for personal Gmail sending and must be rejected before any token is written. The SMTP fallback may use a Gmail app password stored only in macOS Keychain through `smtp-auth`; passwords must never appear in cron, logs, or repo files. `email-daily` sends `daily_YYYYMMDD.html` as an HTML attachment and skips without sending if the report is missing. `install-email-cron` must append a separate 08:00 line that runs `email-daily --date yesterday --to EMAIL`, preserving the 03:00 processing line and unrelated crontab entries.

## Success Criteria

`uv pip install -e '.[dev]'` and `python -m pytest -q` run offline from a clean checkout with cached packaging tools. `doctor`, `sync --dry-run`, mock ASR, mock postprocess, archive/retention against temporary directories, and mock `run-day` can be exercised without private Voice Memos data. Installer agents additionally validate real MLX Qwen3 ASR on synthetic sample audio before declaring setup complete.

## Non-Goals

This project does not record microphone audio. It does not import private life-record code or copy private examples into the repo. It does not add diarization, speaker recognition, reference voices, or any feature that makes identity claims about voices. It does not treat Apple Voice Memos iCloud sync as cold storage and does not directly delete files inside the Voice Memos source container.
