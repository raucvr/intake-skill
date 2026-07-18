from __future__ import annotations

import fcntl
import json
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from pytest_bdd import given, parsers, scenarios, then, when

from intake_skill.archive import archive_day, run_retention
from intake_skill.cli import doctor_payload
from intake_skill.config import IntakeConfig
from intake_skill.gmail_delivery import build_daily_email, build_empty_day_email, daily_html_path, validate_gmail_credentials_file
from intake_skill.scheduler import lock_path, scheduled_run, scheduler_status, state_path
from intake_skill.sync import sync_voice_memos


scenarios("intake_safety.feature")


MOCK_TEXT = "Synthetic acceptance transcript SECRETMARKER."
DEFAULT_DAY = "20260512"
RUN_NOW = datetime(2026, 5, 13, 9, 0, 0)
RETENTION_NOW = datetime(2026, 6, 8, 9, 0, 0)


def _run_catchup(ctx: dict[str, Any], force: bool = True, now: datetime | None = None) -> dict[str, Any]:
    return scheduled_run(
        ctx["config"],
        str(ctx.get("day", DEFAULT_DAY)),
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text=MOCK_TEXT,
        force=force,
        email_dry_run=True,
        now=now or RUN_NOW,
    )


def _state(ctx: dict[str, Any]) -> dict[str, Any]:
    return json.loads(state_path(Path(ctx["repo"])).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Givens
# ---------------------------------------------------------------------------


@given("a temporary intake workspace", target_fixture="ctx")
def temporary_workspace(tmp_path: Path, monkeypatch) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "archive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    monkeypatch.delenv("INTAKE_ARCHIVE_DIR", raising=False)
    monkeypatch.setattr("intake_skill.cli.launchd_status", lambda repo_root: {"installed": False, "loaded": False, "error": None})
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive)}


@given("a temporary intake workspace whose archive parent is missing", target_fixture="ctx")
def workspace_missing_archive_parent(tmp_path: Path, monkeypatch) -> dict[str, Any]:
    source = tmp_path / "source"
    data = tmp_path / "data"
    archive = tmp_path / "missing_cloud" / "IntakeSkillArchive"
    repo = tmp_path / "repo"
    source.mkdir()
    repo.mkdir()
    monkeypatch.delenv("INTAKE_ARCHIVE_DIR", raising=False)
    return {"source": source, "data": data, "archive": archive, "repo": repo, "config": IntakeConfig(source, data, repo, archive)}


@given("the Voice Memos source directory is permission blocked")
def permission_blocked_source(ctx: dict[str, Any], monkeypatch) -> None:
    blocked = Path(ctx["source"]).resolve()
    original = Path.iterdir

    def fake_iterdir(self: Path):
        if Path(self).resolve() == blocked:
            raise PermissionError(f"Operation not permitted: {self}")
        return original(self)

    monkeypatch.setattr(Path, "iterdir", fake_iterdir)


@given(parsers.parse('a synthetic Voice Memo exists for day "{day}"'))
def synthetic_voice_memo(ctx: dict[str, Any], day: str) -> None:
    audio = Path(ctx["source"]) / "memo.m4a"
    audio.write_bytes(b"fake-audio")
    stamp = datetime.strptime(day + "093000", "%Y%m%d%H%M%S").timestamp()
    os.utime(audio, (stamp, stamp))
    ctx["day"] = day


@given(parsers.parse('a Voice Memo stamped "{stamp}" was synced to disk on a later day'))
def stamped_voice_memo(ctx: dict[str, Any], stamp: str) -> None:
    audio = Path(ctx["source"]) / f"{stamp}-1A2B3C.m4a"
    audio.write_bytes(b"fake-audio")
    later = datetime(2026, 6, 1, 12, 0, 0).timestamp()
    os.utime(audio, (later, later))
    ctx["stamp"] = stamp


@given("an old local audio file has a verified archive")
def old_local_audio_with_verified_archive(ctx: dict[str, Any]) -> None:
    day = "20250401"
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"audio")
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello\n", encoding="utf-8")
    archive_day(Path(ctx["data"]), day, Path(ctx["archive"]), dry_run=False)
    ctx["day"] = day


@given("the archived audio copy is tampered with")
def tamper_archived_audio(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    archived = sorted((Path(ctx["archive"]) / day).glob("*.m4a"))
    assert archived, "expected an archived audio copy to tamper with"
    archived[0].write_bytes(b"tampered-bytes")


@given("an old local audio file exists without any archive")
def old_local_audio_without_archive(ctx: dict[str, Any]) -> None:
    day = "20250401"
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"audio")
    ctx["day"] = day


@given("the system clock advances between scheduler steps")
def ticking_clock(ctx: dict[str, Any], monkeypatch) -> None:
    base = datetime(2026, 5, 13, 3, 0, 0)
    ticks = {"count": 0}

    class TickingDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ANN001
            ticks["count"] += 1
            return base + timedelta(minutes=30 * ticks["count"])

    monkeypatch.setattr("intake_skill.scheduler.datetime", TickingDateTime)


@given(parsers.parse('a transcript exists for day "{day}"'))
def transcript_exists(ctx: dict[str, Any], day: str) -> None:
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello world\n", encoding="utf-8")
    ctx["day"] = day


@given("the postprocess engine is broken")
def broken_postprocess(ctx: dict[str, Any], monkeypatch) -> None:
    import intake_skill.scheduler as scheduler_module

    ctx["original_postprocess"] = scheduler_module.run_postprocess

    def broken(*args: object, **kwargs: object) -> dict[str, object]:
        raise RuntimeError("postprocess engine unavailable")

    monkeypatch.setattr("intake_skill.scheduler.run_postprocess", broken)


@given("another live process holds the scheduler lock")
def active_scheduler_lock(ctx: dict[str, Any]) -> None:
    path = lock_path(Path(ctx["repo"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("w+", encoding="utf-8")
    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    handle.write(json.dumps({"pid": os.getpid(), "created_at": "2026-05-13T08:59:00"}))
    handle.flush()
    ctx["lock_handle"] = handle


@given("a dead process left a stale scheduler lock")
def stale_scheduler_lock(ctx: dict[str, Any]) -> None:
    child = subprocess.Popen(["sleep", "0"])
    child.wait()
    path = lock_path(Path(ctx["repo"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pid": child.pid, "created_at": "2026-05-13T01:00:00"}), encoding="utf-8")


@given("a service account credentials file")
def service_account_credentials(ctx: dict[str, Any]) -> None:
    path = Path(ctx["repo"]) / "credentials.json"
    path.write_text(json.dumps({"type": "service_account", "client_email": "robot@example.iam.gserviceaccount.com"}), encoding="utf-8")
    ctx["credentials_path"] = path


@given("an old source Voice Memo has a verified archive of its intake copy")
def old_source_memo_with_archive(ctx: dict[str, Any]) -> None:
    day = "20250701"
    source_memo = Path(ctx["source"]) / f"{day} 093000-AA11.m4a"
    source_memo.write_bytes(b"source-audio")
    day_dir = Path(ctx["data"]) / day
    day_dir.mkdir(parents=True)
    (day_dir / f"{day}_0930_watch.m4a").write_bytes(b"source-audio")
    (day_dir / f"transcript_{day}.csv").write_text("speaker,content\n,hello\n", encoding="utf-8")
    archive_day(Path(ctx["data"]), day, Path(ctx["archive"]), dry_run=False)
    ctx["day"] = day
    ctx["source_memo"] = source_memo


# ---------------------------------------------------------------------------
# Whens
# ---------------------------------------------------------------------------


@when("I run doctor against the workspace")
def run_doctor(ctx: dict[str, Any]) -> None:
    ctx["doctor"] = doctor_payload(str(ctx["source"]), str(ctx["data"]), str(ctx["repo"]), str(ctx["archive"]))


@when("I run the scheduler catch-up with mock engines and email dry-run")
def run_scheduler(ctx: dict[str, Any]) -> None:
    ctx["scheduler"] = _run_catchup(ctx)


@when(parsers.parse('I run the scheduler catch-up for empty day "{day}"'))
def run_scheduler_empty_day(ctx: dict[str, Any], day: str) -> None:
    ctx["day"] = day
    ctx["scheduler"] = _run_catchup(ctx)


@when(parsers.parse('I build the empty-day notice email for day "{day}"'))
def build_empty_notice(ctx: dict[str, Any], day: str) -> None:
    ctx["day"] = day
    ctx["notice_message"] = build_empty_day_email(day, "reader@example.com")


@when(parsers.parse('I run the scheduler without force at "{clock}"'))
def run_scheduler_without_force(ctx: dict[str, Any], clock: str) -> None:
    hour, minute = (int(part) for part in clock.split(":"))
    ctx["scheduler"] = _run_catchup(ctx, force=False, now=datetime(2026, 5, 13, hour, minute, 0))


@when("I run the scheduler catch-up on the live clock")
def run_scheduler_live_clock(ctx: dict[str, Any]) -> None:
    ctx["scheduler"] = scheduled_run(
        ctx["config"],
        str(ctx.get("day", DEFAULT_DAY)),
        to_email="reader@example.com",
        from_email=None,
        token_path=Path(ctx["repo"]) / "token.json",
        asr_engine="mock",
        postprocess_engine="mock",
        mock_text=MOCK_TEXT,
        force=True,
        email_dry_run=True,
    )


@when("I run codex postprocessing with a stubbed Codex CLI")
def run_codex_with_stub(ctx: dict[str, Any], monkeypatch) -> None:
    from intake_skill.postprocess import run_codex_postprocess

    captured: dict[str, Any] = {}
    day = str(ctx["day"])
    day_dir = Path(ctx["data"]) / day

    def fake_run(command, cwd, check, timeout):  # noqa: ANN001
        captured["command"] = command
        meetings = day_dir / "meetings"
        meetings.mkdir(parents=True, exist_ok=True)
        (day_dir / f"daily_{day}.md").write_text(f"# Daily Intake {day}\n", encoding="utf-8")
        (day_dir / f"daily_{day}.html").write_text("<!doctype html><html></html>\n", encoding="utf-8")
        (meetings / f"meeting_{day}.md").write_text("# Meeting\n", encoding="utf-8")

    monkeypatch.setattr("intake_skill.postprocess.subprocess.run", fake_run)
    ctx["codex_summary"] = run_codex_postprocess(Path(ctx["data"]), day)
    ctx["codex_command"] = captured["command"]


@when("I attempt the scheduler catch-up while locked")
def attempt_scheduler_while_locked(ctx: dict[str, Any]) -> None:
    try:
        _run_catchup(ctx)
        ctx["lock_error"] = None
    except RuntimeError as exc:
        ctx["lock_error"] = str(exc)


@when("the postprocess engine is repaired")
def repaired_postprocess(ctx: dict[str, Any], monkeypatch) -> None:
    monkeypatch.setattr("intake_skill.scheduler.run_postprocess", ctx["original_postprocess"])


@when("I sync the workspace")
def sync_workspace(ctx: dict[str, Any]) -> None:
    result = sync_voice_memos(Path(ctx["source"]), Path(ctx["data"]), dry_run=False)
    ctx.setdefault("sync_results", []).append(result)


@when("I sync the workspace again")
def sync_workspace_again(ctx: dict[str, Any]) -> None:
    sync_workspace(ctx)


@when("I apply retention in the workspace")
def apply_retention(ctx: dict[str, Any]) -> None:
    ctx["retention"] = run_retention(
        Path(ctx["data"]),
        Path(ctx["source"]),
        Path(ctx["archive"]),
        Path(ctx["repo"]) / "logs",
        dry_run=False,
        now=RETENTION_NOW,
    )


@when(parsers.parse('I build the daily email for day "{day}"'))
def build_email(ctx: dict[str, Any], day: str) -> None:
    report = daily_html_path(Path(ctx["data"]), day)
    ctx["email_message"] = build_daily_email(day, report, "reader@example.com")


@when("I validate the Gmail credentials file")
def validate_credentials(ctx: dict[str, Any]) -> None:
    try:
        validate_gmail_credentials_file(Path(ctx["credentials_path"]))
        ctx["credentials_error"] = None
    except ValueError as exc:
        ctx["credentials_error"] = str(exc)


# ---------------------------------------------------------------------------
# Thens
# ---------------------------------------------------------------------------


@then("doctor reports the source as unreadable with remediation guidance")
def assert_doctor_unreadable(ctx: dict[str, Any]) -> None:
    payload = ctx["doctor"]
    assert payload["checks"]["source_exists"] is True
    assert payload["checks"]["source_readable"] is False
    assert payload["status"] == "warning"
    assert "Full Disk Access" in str(payload["source_error"])


@then("the scheduler state records a process error mentioning the permission block")
def assert_permission_process_error(ctx: dict[str, Any]) -> None:
    entry = _state(ctx)["days"][str(ctx.get("day", DEFAULT_DAY))]["process"]
    assert entry["status"] == "error"
    assert "Full Disk Access" in json.dumps(entry)


@then(parsers.parse('the audio is filed under day "{day}" as "{filename}"'))
def assert_audio_filed_by_stamp(ctx: dict[str, Any], day: str, filename: str) -> None:
    destination = Path(ctx["data"]) / day / filename
    assert destination.exists()
    other_days = [path.name for path in Path(ctx["data"]).iterdir() if path.is_dir() and path.name != day]
    assert not other_days, f"audio leaked into unexpected day folders: {other_days}"


@then("the second sync skips every file because the destination exists")
def assert_second_sync_skips(ctx: dict[str, Any]) -> None:
    second = ctx["sync_results"][-1]
    counts = second["counts"]
    assert counts["copy"] == 0 and counts["convert"] == 0
    assert counts["skip"] >= 1
    assert all(item["reason"] == "destination verified by source ownership" for item in second["items"])


@then(parsers.parse('exactly one audio file exists for day "{day}"'))
def assert_single_audio(ctx: dict[str, Any], day: str) -> None:
    assert len(list((Path(ctx["data"]) / day).glob("*.m4a"))) == 1


@then("the old local audio is kept because the archive is not verified")
def assert_audio_kept_unverified(ctx: dict[str, Any]) -> None:
    day = str(ctx["day"])
    day_dir = Path(ctx["data"]) / day
    assert list(day_dir.glob("*.m4a")), "local audio must survive an unverified archive"
    kept = ctx["retention"]["local_audio_kept"]
    assert kept and all(item["reason"] == "archive not verified" for item in kept)
    assert ctx["retention"]["local_audio_pruned"] == []


@then("retention reports the archive directory as unavailable")
def assert_retention_archive_unavailable(ctx: dict[str, Any]) -> None:
    assert ctx["retention"]["status"] == "warning"
    assert ctx["retention"]["reason"] == "archive directory is unavailable"


@then("the old local audio still exists")
def assert_old_audio_survives(ctx: dict[str, Any]) -> None:
    assert list((Path(ctx["data"]) / str(ctx["day"])).glob("*.m4a"))


@then(parsers.parse('the scheduler state records a process error for day "{day}"'))
def assert_process_error(ctx: dict[str, Any], day: str) -> None:
    entry = _state(ctx)["days"][day]["process"]
    assert entry["status"] == "error"


@then(parsers.parse('no archive manifest exists for day "{day}"'))
def assert_no_archive_manifest(ctx: dict[str, Any], day: str) -> None:
    assert not (Path(ctx["archive"]) / day / "archive_manifest.json").exists()


@then(parsers.parse('no email was attempted for day "{day}"'))
def assert_no_email_attempted(ctx: dict[str, Any], day: str) -> None:
    assert "email" not in _state(ctx)["days"].get(day, {})


@then("the scheduler state records process success and email planned")
def assert_success_and_email_planned(ctx: dict[str, Any]) -> None:
    day = str(ctx.get("day", DEFAULT_DAY))
    state = _state(ctx)
    assert state["days"][day]["process"]["status"] == "success"
    assert state["days"][day]["email"]["status"] == "planned"
    assert "SECRETMARKER" not in json.dumps(state)


@then("the scheduler state records an empty-day process skip")
def assert_empty_day_skip(ctx: dict[str, Any]) -> None:
    assert _state(ctx)["days"][str(ctx["day"])]["process"]["status"] == "skipped"


@then(parsers.parse('the email step plans an empty-day notice for day "{day}"'))
def assert_empty_day_notice_planned(ctx: dict[str, Any], day: str) -> None:
    entry = _state(ctx)["days"][day]["email"]
    assert entry["status"] == "planned"
    assert entry["summary"]["empty_day_notice"] is True
    assert entry["summary"]["subject"] == f"Daily Intake {day}: no recordings"
    assert entry["summary"]["attachment_filename"] is None


@then(parsers.parse('the notice says no recordings were found for day "{day}"'))
def assert_notice_wording(ctx: dict[str, Any], day: str) -> None:
    message = ctx["notice_message"]
    assert message["Subject"] == f"Daily Intake {day}: no recordings"
    body = message.get_body(preferencelist=("plain",)).get_content()
    assert "No Voice Memos recordings were found" in body
    assert "SECRETMARKER" not in body


@then("the notice has no attachment")
def assert_notice_has_no_attachment(ctx: dict[str, Any]) -> None:
    assert list(ctx["notice_message"].iter_attachments()) == []


@then("the planned email attaches the daily report rather than an empty-day notice")
def assert_planned_email_is_real_report(ctx: dict[str, Any]) -> None:
    day = str(ctx.get("day", DEFAULT_DAY))
    entry = _state(ctx)["days"][day]["email"]
    assert entry["summary"].get("empty_day_notice") is None
    assert entry["summary"]["attachment_filename"] == f"daily_{day}.html"


@then("the recorded email completion time is later than the process completion time")
def assert_fresh_completion_times(ctx: dict[str, Any]) -> None:
    day = str(ctx.get("day", DEFAULT_DAY))
    entry = _state(ctx)["days"][day]
    process_done = entry["process"]["completed_at"]
    email_done = entry["email"]["completed_at"]
    assert email_done > process_done, f"expected per-step timestamps, got process={process_done} email={email_done}"


@then("the codex command uses the workspace-write sandbox and no deprecated flags")
def assert_codex_command_shape(ctx: dict[str, Any]) -> None:
    command = ctx["codex_command"]
    assert command[:4] == ["codex", "exec", "--sandbox", "workspace-write"]
    assert "--full-auto" not in command
    assert "-m" not in command


@then("the run is refused because the scheduler lock is active")
def assert_lock_refusal(ctx: dict[str, Any]) -> None:
    try:
        assert ctx["lock_error"] is not None
        assert "scheduler lock is active" in ctx["lock_error"]
    finally:
        handle = ctx["lock_handle"]
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


@then("the scheduler lock is released")
def assert_lock_released(ctx: dict[str, Any]) -> None:
    path = lock_path(Path(ctx["repo"]))
    assert path.exists()
    assert scheduler_status(Path(ctx["repo"]))["lock_active"] is False


@then("both jobs are skipped as not yet due")
def assert_jobs_not_due(ctx: dict[str, Any]) -> None:
    steps = ctx["scheduler"]["steps"]
    assert steps[0]["status"] == "skipped" and "not due until 03:00" in steps[0]["reason"]
    assert steps[1]["status"] == "skipped" and "not due until 08:00" in steps[1]["reason"]
    assert str(ctx.get("day", DEFAULT_DAY)) not in _state(ctx)["days"]


@then("the email body contains no transcript content")
def assert_email_body_private(ctx: dict[str, Any]) -> None:
    message = ctx["email_message"]
    body = message.get_body(preferencelist=("plain",)).get_content()
    assert "SECRETMARKER" not in body
    assert "no transcript details" in body


@then(parsers.parse('the daily HTML report is attached under subject "{subject}"'))
def assert_email_attachment(ctx: dict[str, Any], subject: str) -> None:
    message = ctx["email_message"]
    assert message["Subject"] == subject
    attachments = list(message.iter_attachments())
    assert len(attachments) == 1
    day = str(ctx.get("day", DEFAULT_DAY))
    assert attachments[0].get_filename() == f"daily_{day}.html"
    content = attachments[0].get_content()
    payload = content.decode("utf-8") if isinstance(content, bytes) else str(content)
    assert "SECRETMARKER" in payload, "attachment should carry the actual report content"


@then("validation fails asking for an OAuth Desktop app credential")
def assert_service_account_rejected(ctx: dict[str, Any]) -> None:
    assert ctx["credentials_error"] is not None
    assert "service account" in ctx["credentials_error"]
    assert "OAuth Desktop" in ctx["credentials_error"]


@then("the source Voice Memo still exists")
def assert_source_memo_survives(ctx: dict[str, Any]) -> None:
    assert Path(ctx["source_memo"]).exists()


@then("it is listed as a manual cleanup candidate")
def assert_cleanup_candidate_listed(ctx: dict[str, Any]) -> None:
    candidates = ctx["retention"]["voice_memos_cleanup_candidates"]
    assert any(item["source"] == str(ctx["source_memo"]) for item in candidates)
    outputs = ctx["retention"]["candidate_outputs"]
    assert Path(outputs["json_path"]).exists()
    assert Path(outputs["markdown_path"]).exists()


@then("the archive step records an unavailable-archive warning")
def assert_archive_warning(ctx: dict[str, Any]) -> None:
    process_step = ctx["scheduler"]["steps"][0]
    pipeline_steps = process_step["summary"]["steps"]
    archive_steps = [step for step in pipeline_steps if step.get("command") == "archive-day"]
    assert archive_steps, "expected an archive step in the pipeline summary"
    assert archive_steps[0]["status"] == "warning"
    assert "unavailable" in archive_steps[0]["error"]
    assert not Path(ctx["archive"]).exists()


@then(parsers.parse('retention is skipped and local audio for day "{day}" remains'))
def assert_retention_skipped_audio_kept(ctx: dict[str, Any], day: str) -> None:
    process_step = ctx["scheduler"]["steps"][0]
    pipeline_steps = process_step["summary"]["steps"]
    retention_steps = [step for step in pipeline_steps if step.get("command") == "retention"]
    assert retention_steps and retention_steps[0]["status"] == "skipped"
    assert retention_steps[0]["reason"] == "archive did not verify"
    assert list((Path(ctx["data"]) / day).glob("*.m4a"))
