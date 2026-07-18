from __future__ import annotations

import importlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenarios, then, when

from intake_skill import cli
from intake_skill.config import IntakeConfig
from intake_skill.scheduler import lock_path, scheduled_run, scheduler_status, state_path
from intake_skill.sync import build_sync_plan, sync_voice_memos


dashboard = importlib.import_module("intake_skill.dashboard")

scenarios("intake_optimization.feature")


MOCK_TEXT = "Synthetic optimization transcript SECRETMARKER."
RUN_NOW = datetime(2026, 5, 13, 9, 0, 0)


def _common_cli_paths(ctx: dict[str, Any]) -> list[str]:
    return [
        "--source",
        str(ctx["source"]),
        "--data-dir",
        str(ctx["data"]),
        "--repo-root",
        str(ctx["repo"]),
        "--archive-dir",
        str(ctx["archive"]),
    ]


def _run_catchup(
    ctx: dict[str, Any],
    postprocess_engine: str = "mock",
    email_dry_run: bool = True,
    catchup_days: int = 1,
    day: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    return scheduled_run(
        ctx["config"],
        day or str(ctx.get("day", "20260512")),
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine=postprocess_engine,
        mock_text=MOCK_TEXT,
        force=True,
        email_dry_run=email_dry_run,
        catchup_days=catchup_days,
        now=now or RUN_NOW,
    )


def _state(ctx: dict[str, Any]) -> dict[str, Any]:
    return json.loads(state_path(Path(ctx["repo"])).read_text(encoding="utf-8"))


def _write_codex_stub(ctx: dict[str, Any], monkeypatch: Any, body: str) -> None:
    stub_dir = Path(ctx["repo"]) / "stub-bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    stub = stub_dir / "codex"
    stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{stub_dir}:{os.environ.get('PATH', '')}")


# ---------------------------------------------------------------------------
# Givens
# ---------------------------------------------------------------------------


@given("a temporary intake workspace", target_fixture="ctx")
def temporary_workspace(tmp_path: Path, monkeypatch: Any) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    monkeypatch.delenv("INTAKE_ARCHIVE_DIR", raising=False)
    monkeypatch.delenv("INTAKE_POSTPROCESS_TIMEOUT_SECONDS", raising=False)
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive)}


@given(parsers.parse('a synthetic Voice Memo exists for day "{day}"'))
def synthetic_voice_memo(ctx: dict[str, Any], day: str) -> None:
    audio = Path(ctx["source"]) / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
    os.utime(audio, (stamp, stamp))
    ctx["day"] = day


@given(parsers.parse('synthetic Voice Memos exist for days "{first}", "{second}", and "{third}"'))
def synthetic_voice_memos_for_days(ctx: dict[str, Any], first: str, second: str, third: str) -> None:
    for index, day in enumerate((first, second, third)):
        audio = Path(ctx["source"]) / f"memo{index}.m4a"
        audio.write_bytes(b"fake-audio")
        stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
        os.utime(audio, (stamp, stamp))
    ctx["window_days"] = [first, second, third]
    ctx["day"] = third


@given("the codex CLI is stubbed to exit successfully without writing any report")
def codex_stub_writes_nothing(ctx: dict[str, Any], monkeypatch: Any) -> None:
    _write_codex_stub(ctx, monkeypatch, "exit 0")


@given("the codex CLI is stubbed to hang beyond a 1-second postprocess timeout")
def codex_stub_hangs(ctx: dict[str, Any], monkeypatch: Any) -> None:
    _write_codex_stub(ctx, monkeypatch, "exec sleep 30")
    monkeypatch.setenv("INTAKE_POSTPROCESS_TIMEOUT_SECONDS", "1")


@given(parsers.parse('a Voice Memo for day "{day}" whose destination holds a truncated partial copy'))
def truncated_destination(ctx: dict[str, Any], day: str) -> None:
    audio = Path(ctx["source"]) / "memo.m4a"
    audio.write_bytes(b"full synthetic audio payload")
    stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
    os.utime(audio, (stamp, stamp))
    sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)
    destination = Path(ctx["data"]) / day / f"{day}_0930_watch.m4a"
    destination.write_bytes(b"ful")
    ctx["day"] = day
    ctx["source_audio"] = audio
    ctx["destination"] = destination


@given("the copy operation is interrupted mid-write")
def interrupt_copy(ctx: dict[str, Any], monkeypatch: Any) -> None:
    def exploding_copy(src: Path, destination_fd: int) -> tuple[int, str]:
        os.write(destination_fd, b"fa")
        raise RuntimeError("interrupted mid-copy")

    monkeypatch.setattr("intake_skill.sync._copy_source_to_descriptor", exploding_copy)


@given("retention is stubbed to fail")
def retention_stub_fails(ctx: dict[str, Any], monkeypatch: Any) -> None:
    def broken_retention(*args: object, **kwargs: object) -> dict[str, object]:
        raise OSError("simulated iCloud read failure")

    monkeypatch.setattr("intake_skill.scheduler.run_retention", broken_retention)


@given("I ran the scheduler catch-up with mock engines and email dry-run")
def ran_catchup_dry_run(ctx: dict[str, Any]) -> None:
    ctx["first_run"] = _run_catchup(ctx)


@given(parsers.parse('day "{day}" already records process success and a sent email'))
def day_already_completed(ctx: dict[str, Any], day: str) -> None:
    path = state_path(Path(ctx["repo"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "days": {
                    day: {
                        "process": {"status": "success"},
                        "email": {"status": "sent"},
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    ctx["completed_day"] = day


@given("a temporary intake workspace with a processed day of audio", target_fixture="ctx")
def workspace_with_processed_day(tmp_path: Path, monkeypatch: Any) -> dict[str, Any]:
    ctx = temporary_workspace(tmp_path, monkeypatch)
    day = "20260512"
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    audio = day_dir / f"{day}_0930_watch.m4a"
    audio.write_bytes(b"processed-audio")
    ctx["day"] = day
    ctx["dashboard_audio"] = audio

    probes: list[str] = []
    durations = iter([12.5, 99.0])

    def fake_probe(path: Path) -> float:
        probes.append(str(path))
        return next(durations)

    monkeypatch.setattr(dashboard, "_probe_audio_duration", fake_probe)
    monkeypatch.setattr(dashboard, "read_current_crontab", lambda: "")
    monkeypatch.setattr(dashboard, "_current_processes", lambda: [])
    ctx["probes"] = probes
    return ctx


@given("I collected dashboard status once")
def collected_status_once(ctx: dict[str, Any]) -> None:
    ctx["first_status"] = dashboard.collect_status(ctx["config"], now=RUN_NOW)


# ---------------------------------------------------------------------------
# Whens
# ---------------------------------------------------------------------------


@when("I run install-email-cron dry-run through the CLI entrypoint")
def run_install_email_cron_cli(ctx: dict[str, Any], capsys: Any) -> None:
    code = cli.main(["install-email-cron", "--dry-run", "--to", "reader@example.com", *_common_cli_paths(ctx)])
    ctx["cli_exit_code"] = code
    ctx["cli_payload"] = json.loads(capsys.readouterr().out) if code == 0 else None


@when("I run install-launchd dry-run through the CLI entrypoint selecting the claude engine")
def run_install_launchd_cli_claude(ctx: dict[str, Any], monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr("intake_skill.launchd.read_current_crontab", lambda: "")
    code = cli.main(["install-launchd", "--dry-run", "--to", "reader@example.com", "--postprocess-engine", "claude", *_common_cli_paths(ctx)])
    ctx["cli_exit_code"] = code
    ctx["cli_payload"] = json.loads(capsys.readouterr().out) if code == 0 else None


@when("I run install-launchd dry-run through the CLI entrypoint without selecting an engine")
def run_install_launchd_cli_default(ctx: dict[str, Any], monkeypatch: Any, capsys: Any) -> None:
    monkeypatch.setattr("intake_skill.launchd.read_current_crontab", lambda: "")
    code = cli.main(["install-launchd", "--dry-run", "--to", "reader@example.com", *_common_cli_paths(ctx)])
    ctx["cli_exit_code"] = code
    ctx["cli_payload"] = json.loads(capsys.readouterr().out) if code == 0 else None


@when("I run the scheduler catch-up with the codex engine")
def run_catchup_with_codex(ctx: dict[str, Any]) -> None:
    ctx["result"] = _run_catchup(ctx, postprocess_engine="codex")


@when("I run the scheduler catch-up with mock engines and email dry-run")
def run_catchup_mock(ctx: dict[str, Any]) -> None:
    ctx["result"] = _run_catchup(ctx)


@when("I run the scheduler catch-up with mock engines and email dry-run again")
def run_catchup_mock_again(ctx: dict[str, Any]) -> None:
    ctx["second_run"] = _run_catchup(ctx, now=datetime(2026, 5, 13, 9, 5, 0))


@when("I run the scheduler catch-up again with a stubbed real email transport")
def run_catchup_real_email(ctx: dict[str, Any], monkeypatch: Any) -> None:
    sent_messages: list[Any] = []

    def fake_dispatch(message: Any, transport: str, token_path: Path, smtp_user: str | None, smtp_keychain_service: str | None) -> dict[str, object]:
        sent_messages.append(message)
        return {"gmail_message_id": "stub-id", "gmail_thread_id": "stub-thread"}

    monkeypatch.setattr("intake_skill.gmail_delivery._dispatch_email", fake_dispatch)
    ctx["sent_messages"] = sent_messages
    ctx["result"] = _run_catchup(ctx, email_dry_run=False, now=datetime(2026, 5, 13, 9, 5, 0))


@when(parsers.parse('I run the scheduler catch-up for day "{day}" with a 3-day window'))
def run_catchup_with_window(ctx: dict[str, Any], day: str) -> None:
    ctx["result"] = _run_catchup(ctx, day=day, catchup_days=3)


@when("I sync the workspace")
def sync_workspace(ctx: dict[str, Any]) -> None:
    ctx["sync_summary"] = sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)


@when("I sync the workspace expecting an interruption")
def sync_workspace_interrupted(ctx: dict[str, Any]) -> None:
    try:
        sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)
    except RuntimeError as exc:
        ctx["sync_error"] = str(exc)
    else:
        raise AssertionError("expected the interrupted sync to raise")


@when("I collect dashboard status twice")
def collect_status_twice(ctx: dict[str, Any]) -> None:
    ctx["first_status"] = dashboard.collect_status(ctx["config"], now=RUN_NOW)
    ctx["second_status"] = dashboard.collect_status(ctx["config"], now=datetime(2026, 5, 13, 9, 5, 0))


@when("the audio file is replaced with a longer recording")
def replace_audio_file(ctx: dict[str, Any]) -> None:
    Path(ctx["dashboard_audio"]).write_bytes(b"replaced-with-a-much-longer-synthetic-recording")


@when("I collect dashboard status again")
def collect_status_again(ctx: dict[str, Any]) -> None:
    ctx["second_status"] = dashboard.collect_status(ctx["config"], now=datetime(2026, 5, 13, 9, 5, 0))


# ---------------------------------------------------------------------------
# Thens
# ---------------------------------------------------------------------------


@then("the command succeeds with an 08:00 managed email cron plan")
def assert_email_cron_plan(ctx: dict[str, Any]) -> None:
    assert ctx["cli_exit_code"] == 0
    payload = ctx["cli_payload"]
    assert payload["command"] == "install-email-cron"
    assert payload["dry_run"] is True
    assert payload["to"] == "reader@example.com"
    assert payload["cron_line"].startswith("0 8 * * *")
    assert "-m intake_skill email-daily" in payload["cron_line"]


@then(parsers.parse('the planned LaunchAgent invokes scheduled-run with the "{engine}" postprocess engine'))
def assert_launchd_engine(ctx: dict[str, Any], engine: str) -> None:
    assert ctx["cli_exit_code"] == 0
    payload = ctx["cli_payload"]
    assert payload["postprocess_engine"] == engine
    arguments = payload["program_arguments"]
    assert "scheduled-run" in arguments
    engine_index = arguments.index("--postprocess-engine")
    assert arguments[engine_index + 1] == engine
    assert engine in payload["plist"]


@then("the scheduler state records a process error naming the missing daily report")
def assert_missing_report_error(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    process = _state(ctx)["days"][day]["process"]
    assert process["status"] == "error"
    error = process["summary"]["error"]
    assert "did not create expected output" in error
    assert f"daily_{day}.md" in error


@then(parsers.parse('no archive manifest exists for day "{day}"'))
def assert_no_archive_manifest(ctx: dict[str, Any], day: str) -> None:
    assert not (Path(ctx["archive"]) / day / "archive_manifest.json").exists()


@then("the destination is rebuilt to match the source audio byte size")
def assert_destination_rebuilt(ctx: dict[str, Any]) -> None:
    destination = Path(ctx["destination"])
    source_audio = Path(ctx["source_audio"])
    assert destination.stat().st_size == source_audio.stat().st_size
    assert destination.read_bytes() == source_audio.read_bytes()


@then("the sync summary reports the file as rebuilt rather than skipped")
def assert_sync_reports_rebuild(ctx: dict[str, Any]) -> None:
    item = ctx["sync_summary"]["items"][0]
    assert item["action"] == "copy"
    assert "rebuilding truncated copy" in item["reason"]


@then(parsers.parse('no destination audio exists for day "{day}"'))
def assert_no_destination_audio(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    assert not list(day_dir.glob("*.m4a"))
    assert not list(day_dir.glob(".*.tmp.*"))


@then("the next sync plans the file as a fresh copy")
def assert_next_sync_plans_copy(ctx: dict[str, Any]) -> None:
    plan = build_sync_plan(Path(ctx["source"]), Path(ctx["data"]))
    assert plan[0].action == "copy"
    assert plan[0].reason == "new m4a source"


@then("the scheduler state records a process error naming the timeout setting")
def assert_timeout_error(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    process = _state(ctx)["days"][day]["process"]
    assert process["status"] == "error"
    error = process["summary"]["error"]
    assert "timed out" in error
    assert "INTAKE_POSTPROCESS_TIMEOUT_SECONDS" in error


@then("the scheduler lock is released")
def assert_lock_released(ctx: dict[str, Any]) -> None:
    path = lock_path(Path(ctx["repo"]))
    assert path.exists()
    assert scheduler_status(Path(ctx["repo"]))["lock_active"] is False


@then(parsers.parse('the scheduler state records process success for day "{day}"'))
def assert_process_success(ctx: dict[str, Any], day: str) -> None:
    assert _state(ctx)["days"][day]["process"]["status"] == "success"


@then("the retention step is recorded as a warning")
def assert_retention_warning(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    steps = _state(ctx)["days"][day]["process"]["summary"]["steps"]
    retention_steps = [step for step in steps if step.get("command") == "retention"]
    assert retention_steps
    assert retention_steps[0]["status"] == "warning"
    assert "simulated iCloud read failure" in retention_steps[0]["error"]


@then(parsers.parse('the stubbed transport delivers the daily report for day "{day}"'))
def assert_real_email_delivered(ctx: dict[str, Any], day: str) -> None:
    messages = ctx["sent_messages"]
    assert len(messages) == 1
    assert messages[0]["Subject"] == f"Daily Intake {day}"
    attachments = [part.get_filename() for part in messages[0].iter_attachments()]
    assert f"daily_{day}.html" in attachments


@then("the scheduler state records the email as sent")
def assert_email_sent_state(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    assert _state(ctx)["days"][day]["email"]["status"] == "sent"


@then("the second run skips the already processed and already planned jobs")
def assert_second_run_skips(ctx: dict[str, Any]) -> None:
    steps = ctx["second_run"]["steps"]
    assert steps[0]["status"] == "skipped"
    assert steps[0]["reason"] == "already processed"
    assert steps[1]["status"] == "skipped"
    assert steps[1]["reason"] == "already sent"


@then("every windowed day records process success and a planned email")
def assert_window_days_processed(ctx: dict[str, Any]) -> None:
    state = _state(ctx)
    assert ctx["result"]["days"] == ctx["window_days"]
    for day in ctx["window_days"]:
        assert state["days"][day]["process"]["status"] == "success"
        assert state["days"][day]["email"]["status"] == "planned"
        assert (Path(ctx["data"]) / day / f"daily_{day}.html").exists()


@then(parsers.parse('day "{day}" is skipped as already completed'))
def assert_day_skipped_completed(ctx: dict[str, Any], day: str) -> None:
    day_steps = [step for step in ctx["result"]["steps"] if step.get("day") == day]
    assert [step["status"] for step in day_steps] == ["skipped", "skipped"]
    assert day_steps[0]["reason"] == "already processed"
    assert day_steps[1]["reason"] == "already sent"


@then(parsers.parse('day "{day}" records process success'))
def assert_day_process_success(ctx: dict[str, Any], day: str) -> None:
    assert _state(ctx)["days"][day]["process"]["status"] == "success"


@then("the duration probe ran at most once per unchanged audio file")
def assert_probe_ran_once(ctx: dict[str, Any]) -> None:
    assert len(ctx["probes"]) == 1


@then("both status payloads report the same audio duration")
def assert_same_duration(ctx: dict[str, Any]) -> None:
    first = ctx["first_status"]["days"][0]["audio_duration_seconds"]
    second = ctx["second_status"]["days"][0]["audio_duration_seconds"]
    assert first == second == 12.5


@then("the duration probe ran again for the changed file")
def assert_probe_ran_again(ctx: dict[str, Any]) -> None:
    assert len(ctx["probes"]) == 2
    assert ctx["second_status"]["days"][0]["audio_duration_seconds"] == 99.0
