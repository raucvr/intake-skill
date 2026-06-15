# RFC: Minimal Voice Memos Intake CLI

## Decision 1: Voice Memos as the Only Source

The first version supports only Apple Voice Memos files from the standard macOS group container. This keeps permission and privacy behavior understandable. Other recording sources can have different consent, filename, and metadata semantics, so they are outside the current public skill.

## Decision 2: File-Based Contracts

Every stage writes plain files under `data/YYYYMMDD/`. Sync produces normalized audio names, ASR produces one CSV plus one metadata sidecar, and postprocessing produces markdown, HTML, and meeting-note markdown. This file contract is easier for agents to inspect than hidden state in a database. Sync can now filter by one `YYYYMMDD` day before planning or copying, which lets agents validate a single day without scanning every synced Voice Memo into the plan.

Archive uses the same file-contract approach. It copies the processed Intake day folder into an iCloud Drive archive root and writes an `archive_manifest.json` with byte sizes and sha256 hashes. The manifest is the retention gate: local audio can be pruned only when the archive is verified.

## Decision 3: Mock Engines Are Wiring Checks, Not Setup Completion

Mock ASR and mock postprocessing are explicit test/debug engines. They are useful for unit tests and deterministic offline checks, while the default installer and functional paths validate real MLX Qwen3 ASR and Codex postprocessing on synthetic sample audio. `--mock-text` gives tests deterministic transcript content while preserving the exact `speaker,content` CSV contract and writing deterministic language metadata.

Initial setup requires real ASR validation. The AI-facing install playbook instructs the installer to install `mlx-qwen3-asr`, force the `Qwen/Qwen3-ASR-1.7B` model download by transcribing synthetic sample audio in one automatic multilingual pass, run Codex postprocessing, and block setup with an exact reason if the target Mac cannot complete that path.

## Decision 4: Optional Live Engines

MLX Qwen3 ASR and Codex postprocessing are runtime integrations. They are loaded dynamically or invoked through subprocesses, which keeps base package installation lightweight. MLX mode leaves language detection on `auto` by default, records detected languages in `transcript_YYYYMMDD.meta.json`, and supports forced language only when explicitly requested. Codex mode uses file-response prompting: the CLI reads `prompts/codex_postprocess.md`, combines it with concrete input and output paths, and adds prompt-injection guardrails that treat transcript content as untrusted source data. The Codex subprocess does not pass a model flag, so the local Codex CLI uses the user's configured default model.

## Decision 5: LaunchAgent Is Primary Automation

`install-launchd` writes a user LaunchAgent under `~/Library/LaunchAgents/` with `RunAtLoad` and two `StartCalendarInterval` entries: 03:00 for processing and 08:00 for delivery. The LaunchAgent invokes `scheduled-run --date yesterday`, not a shell script. This is the preferred path because launchd calendar triggers fire after wake when the Mac slept through the original time, while cron skips those invocations.

`scheduled-run` is the idempotent background entrypoint. It records per-day process/email state in `logs/scheduler_state.json`, uses a lock file to prevent concurrent ASR/Codex/email runs, processes before email when both jobs are due, and treats email as read-only delivery of an existing report. Successful process and email jobs are not repeated for the same day. Missing reports or temporary Keychain failures are recorded without marking the day as sent.

Legacy `install-cron` and `install-email-cron` remain for compatibility. `install-launchd --apply` removes this repo's managed cron lines only after the LaunchAgent loads successfully, preserving unrelated crontab entries and backing up the previous crontab.

## Decision 6: iCloud Drive Archive, Not Voice Memos Source Deletion

Apple Voice Memos iCloud sync is treated as capture/sync infrastructure, not cold storage. Intake archives its own copied `.m4a` files and generated artifacts under iCloud Drive, defaulting to `~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/`. Retention defaults to 30 local hot days and 365 cloud archive days. The CLI may delete only verified old local Intake `.m4a` copies and expired archive day folders with matching manifests.

The CLI does not delete Voice Memos source files. It can generate manual cleanup candidate lists under `logs/` for recordings whose Intake day has been archived and aged out of hot storage.

## Runtime Defaults

Mock mode is retained for tests and explicit debugging. MLX mode stays local if the installed ASR library does. Codex mode uses the operator's configured Codex CLI and is the default postprocessing path for this workflow. Archive and retention run after successful `run-day` postprocessing; archive warnings do not invalidate the generated reports but do prevent local audio pruning. Gmail delivery is optional, supports Gmail API send-only OAuth or Gmail SMTP app passwords stored in Keychain, rejects service account keys for personal Gmail sending, sends the daily HTML report as an attachment, and skips missing reports without sending mail. Executable Gherkin scenarios describe and test the pipeline-level expectations.
