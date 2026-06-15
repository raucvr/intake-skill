# Intake Skill

Intake Skill turns Apple Voice Memos that have already synced to a Mac into dated local intake artifacts: normalized audio files, transcript CSVs, daily Markdown and HTML reports, meeting-note Markdown files, verified iCloud Drive archives of the Intake audio copies, and optional Gmail delivery of the daily HTML report.

This repo is meant to be installed by an AI agent as a project-local skill, not as a standard global Codex skill. Give the agent this URL from the workspace where you want the skill to live:

```text
https://github.com/raucvr/intake-skill
```

Ask it: "Install this repo for me: https://github.com/raucvr/intake-skill". The agent should clone the repo under the current folder, normally at `skills/intake-skill`, install Python dependencies, install `mlx-qwen3-asr`, tell the user that the first speech-model download may take a little while, transcribe synthetic sample audio, run sync, ASR, and Codex postprocessing end to end, show where the sample outputs were written, and then explain the optional nightly automatic run in plain language.

The detailed installer and operating guide lives in [`skills/skill_intake.md`](skills/skill_intake.md). Human readers normally do not need to run commands from this README; the skill file contains the exact playbook an AI agent should follow.

## What It Does

Intake Skill is intentionally narrow. It reads Apple Voice Memos files from the standard macOS Voice Memos container, copies or converts them into `data/YYYYMMDD/`, transcribes them into `transcript_YYYYMMDD.csv` plus a language metadata sidecar, generates daily artifacts from that transcript, can archive the processed Intake day folder to iCloud Drive, and can send the daily HTML report through Gmail.

It does not record microphone audio. It does not add non-Voice-Memos intake. It does not perform speaker recognition, diarization, reference voice matching, or participant attribution. It does not delete Apple Voice Memos source recordings in the background; it only writes cleanup candidate lists after verified archiving.

The runtime pipeline is:

```text
Apple Voice Memos synced to this Mac
  -> sync local audio into data/YYYYMMDD/
  -> transcribe with MLX Qwen3 ASR using single-pass automatic language detection
  -> generate daily Markdown, HTML, and meeting notes with Codex
  -> archive the processed Intake day folder to iCloud Drive
  -> prune only verified old local Intake .m4a copies after the hot-retention window
  -> optionally send yesterday's daily HTML attachment by Gmail at 08:00
```

The main commands are:

```bash
python -m intake_skill doctor
python -m intake_skill sync --date YYYYMMDD --dry-run
python -m intake_skill run-day --date YYYYMMDD --asr-engine mlx --postprocess-engine codex
python -m intake_skill archive-day --date YYYYMMDD --dry-run
python -m intake_skill retention --dry-run
python -m intake_skill email-daily --date YYYYMMDD --to you@example.com --dry-run
python -m intake_skill scheduled-run --force --email-dry-run --to you@example.com
python -m intake_skill install-launchd --to you@example.com --dry-run
python -m intake_skill scheduler-status
python -m intake_skill dashboard
```

Most operators use one of two modes:

- manual mode: run `run-day` when they want the latest Voice Memos processed
- scheduled mode: install the LaunchAgent once, then use `scheduler-status` or the dashboard to monitor catch-up state

Generated files live under:

```text
data/YYYYMMDD/
  YYYYMMDD_HHMM_watch.m4a
  transcript_YYYYMMDD.csv
  transcript_YYYYMMDD.meta.json
  daily_YYYYMMDD.md
  daily_YYYYMMDD.html
  meetings/*.md
```

Verified cloud archive files live under:

```text
~/Library/Mobile Documents/com~apple~CloudDocs/IntakeSkillArchive/YYYYMMDD/
  archive_manifest.json
  ...copied day artifacts...
```

## Runtime Boundary

MLX Qwen3 ASR is intended to run locally after `mlx-qwen3-asr` and the `Qwen/Qwen3-ASR-1.7B` model are installed. The default ASR path uses one automatic multilingual pass, so mixed Chinese, English, and Japanese notes do not need three separate transcriptions. Codex postprocessing is the default AI summarization path for this workflow and uses the operator's configured local Codex CLI. Installer agents should validate Codex postprocessing on synthetic sample audio during setup.

The nightly automatic run is optional and should be enabled only after the operator confirms it. The primary managed automation is a macOS LaunchAgent. It checks at 03:00 local time, processes the previous day's Voice Memos, archives verified outputs, and applies retention after successful postprocessing. It checks again at 08:00 to send the previous day's daily HTML report. LaunchAgent calendar triggers run after the Mac wakes if the scheduled time was missed, and `scheduled-run` records per-day state under `logs/scheduler_state.json` so successful work is not duplicated. Local Intake audio defaults to 30 hot days; verified iCloud Drive archives default to 365 days. If archive verification fails or the iCloud Drive path is unavailable, the run records a warning and does not delete local audio.

Optional Gmail delivery sends the previous day's `daily_YYYYMMDD.html` as an HTML attachment at 08:00. It can use the Gmail API with the send-only OAuth scope, or Gmail SMTP with an app password stored in macOS Keychain. Personal Gmail API sending requires an OAuth Desktop app credentials JSON; service account keys are rejected. The email job does not rerun ASR or Codex; it only sends an already-generated report and skips if the HTML file is missing.

Legacy cron commands remain for compatibility, but the recommended automation path is LaunchAgent because cron skips jobs while the Mac is asleep. The LaunchAgent uses a stable `PATH` that includes common Homebrew locations so tools such as `ffmpeg` and `ffprobe` can be found during scheduled runs.

## Local Dashboard

After installation, operators can start a local browser dashboard:

```bash
cd skills/intake-skill
source .venv/bin/activate
python -m intake_skill dashboard
```

The dashboard binds to `127.0.0.1:8765` by default. It is a local control surface for understanding how the pieces fit together:

- LaunchAgent installation/loading state, scheduler state, and any legacy cron warning
- whether an intake, MLX Qwen3 ASR, or Codex postprocess process is currently running
- today's Voice Memos sync queue, including copy, convert, and skip actions
- recent processed days, audio counts, total audio duration, transcript rows and characters, generated report text, and report availability
- archive root, verified archive count, retention defaults, and latest Voice Memos cleanup candidate count
- key local paths for source Voice Memos, generated data, archive, and logs
- automation log tail plus a simple last-run status and last error summary
- temporary workspace size under `tmp/`

The dashboard also includes local controls:

- `Generate now`: run today's full `sync -> ASR -> Codex postprocess` pipeline immediately
- report links: open generated daily HTML reports from the recent-days table
- legacy cron controls: change or remove older managed cron entries while preserving unrelated crontab lines
- `Keep Mac awake`: start `caffeinate -i -s`, allowing the display to sleep while preventing system idle sleep
- `Stop awake mode`: stop the dashboard-managed `caffeinate` process
- `Apply retention`: prune only verified old local Intake `.m4a` copies and expired cloud archive day folders
- `Open archive`: open the iCloud Drive archive folder in Finder
- `Open cleanup list`: open the latest manual Voice Memos cleanup candidate list
- `Clean tmp`: remove temporary files under this repo's `tmp/` directory without deleting `data/`

The dashboard is not a cloud service and does not run unless started. Its controls operate on local macOS primitives: LaunchAgent/launchctl status, `crontab` compatibility controls, `caffeinate`, local files, and the repo's Python CLI. Once installed, the LaunchAgent can run the pipeline even if the dashboard and Codex app are closed.

Dashboard binding guidance:

- `127.0.0.1` is the safe default and should be used on work or shared networks.
- Binding to a trusted home LAN or Tailscale address can be useful when the operator understands that anyone who can reach that address can try to access the dashboard.
- Do not expose this dashboard to the public internet.

The dashboard uses a per-server CSRF token for state-changing actions and serves generated report HTML with a restrictive Content Security Policy. Those protections reduce accidental cross-site control risk, but they do not turn the dashboard into an internet-facing application.

## For AI Agents

Use [`skills/skill_intake.md`](skills/skill_intake.md) as the source of truth for installation, verification, operation, debugging, command reference, and artifact contracts.
