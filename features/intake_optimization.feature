Feature: Intake optimization acceptance
  After the CLI wiring fixes and pipeline hardening, user-facing install
  commands must work end to end, engine failures must be loud and
  self-healing, dry runs must never poison real delivery state, and the
  dashboard must not rescan unchanged audio.

  Scenario: install-email-cron works end to end through the CLI entrypoint
    Given a temporary intake workspace
    When I run install-email-cron dry-run through the CLI entrypoint
    Then the command succeeds with an 08:00 managed email cron plan

  Scenario: install-launchd carries the selected claude engine into the LaunchAgent plan
    Given a temporary intake workspace
    When I run install-launchd dry-run through the CLI entrypoint selecting the claude engine
    Then the planned LaunchAgent invokes scheduled-run with the "claude" postprocess engine

  Scenario: install-launchd defaults to the codex engine
    Given a temporary intake workspace
    When I run install-launchd dry-run through the CLI entrypoint without selecting an engine
    Then the planned LaunchAgent invokes scheduled-run with the "codex" postprocess engine

  Scenario: A codex run that exits successfully without writing reports is a failure
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And the codex CLI is stubbed to exit successfully without writing any report
    When I run the scheduler catch-up with the codex engine
    Then the scheduler state records a process error naming the missing daily report
    And no archive manifest exists for day "20260512"

  Scenario: A truncated destination from an interrupted copy is rebuilt
    Given a temporary intake workspace
    And a Voice Memo for day "20260512" whose destination holds a truncated partial copy
    When I sync the workspace
    Then the destination is rebuilt to match the source audio byte size
    And the sync summary reports the file as rebuilt rather than skipped

  Scenario: An interrupted sync copy leaves no partial destination behind
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And the copy operation is interrupted mid-write
    When I sync the workspace expecting an interruption
    Then no destination audio exists for day "20260512"
    And the next sync plans the file as a fresh copy

  Scenario: A hung postprocess engine is terminated at the timeout
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And the codex CLI is stubbed to hang beyond a 1-second postprocess timeout
    When I run the scheduler catch-up with the codex engine
    Then the scheduler state records a process error naming the timeout setting
    And the scheduler lock is released

  Scenario: Retention failure does not invalidate a successful process day
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And retention is stubbed to fail
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the scheduler state records process success for day "20260512"
    And the retention step is recorded as a warning

  Scenario: A dry-run planned email does not suppress the real daily email
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And I ran the scheduler catch-up with mock engines and email dry-run
    When I run the scheduler catch-up again with a stubbed real email transport
    Then the stubbed transport delivers the daily report for day "20260512"
    And the scheduler state records the email as sent

  Scenario: Two dry runs stay idempotent
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And I ran the scheduler catch-up with mock engines and email dry-run
    When I run the scheduler catch-up with mock engines and email dry-run again
    Then the second run skips the already processed and already planned jobs

  Scenario: Days missed during a multi-day shutdown are caught up
    Given a temporary intake workspace
    And synthetic Voice Memos exist for days "20260510", "20260511", and "20260512"
    When I run the scheduler catch-up for day "20260512" with a 3-day window
    Then every windowed day records process success and a planned email

  Scenario: The catch-up window does not repeat completed days
    Given a temporary intake workspace
    And day "20260511" already records process success and a sent email
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler catch-up for day "20260512" with a 3-day window
    Then day "20260511" is skipped as already completed
    And day "20260512" records process success

  Scenario: Dashboard status probes unchanged audio durations only once
    Given a temporary intake workspace with a processed day of audio
    When I collect dashboard status twice
    Then the duration probe ran at most once per unchanged audio file
    And both status payloads report the same audio duration

  Scenario: Changing an audio file invalidates its cached duration
    Given a temporary intake workspace with a processed day of audio
    And I collected dashboard status once
    When the audio file is replaced with a longer recording
    And I collect dashboard status again
    Then the duration probe ran again for the changed file
