Feature: Intake pipeline reliability
  The local Intake system should process Voice Memos, archive outputs, and deliver reports without leaking secrets.

  Scenario: Doctor reports preflight surfaces
    Given a temporary intake workspace
    When I run doctor against the workspace
    Then doctor reports source, archive, scheduler, and LaunchAgent checks

  Scenario: Synthetic scheduled catch-up runs the whole pipeline
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the day "20260512" has audio, transcript, metadata, report, meeting notes, and archive manifest
    And the scheduler state records process success and email planned

  Scenario: Empty day skips expensive pipeline stages
    Given a temporary intake workspace
    When I run the scheduler catch-up for empty day "20260512"
    Then the scheduler state records an empty-day process skip
    And no transcript or daily report exists for day "20260512"

  Scenario: LaunchAgent dry-run has safe automation shape
    Given a temporary intake workspace
    When I build a LaunchAgent dry-run for SMTP delivery
    Then the LaunchAgent plist contains 03:00, 08:00, RunAtLoad, and scheduled-run
    And the LaunchAgent dry-run contains no password or token

  Scenario: Installing LaunchAgent plans removal of legacy cron lines
    Given a temporary intake workspace with managed cron lines
    When I build a LaunchAgent dry-run for SMTP delivery
    Then the dry-run preserves unrelated cron lines and removes managed Intake cron lines

  Scenario: Email delivery skips a missing report
    Given a temporary intake workspace
    When I dry-run email delivery for missing day "20260512"
    Then email delivery is skipped because the daily HTML is missing

  Scenario: Scheduler does not duplicate completed work
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler catch-up with mock engines and email dry-run
    And I run the scheduler catch-up with mock engines and email dry-run again
    Then the second scheduler run skips already processed and already sent jobs

  Scenario: Retention prunes only verified old local audio
    Given a temporary intake workspace
    And an old local audio file has a verified archive
    When I apply retention in the workspace
    Then old local audio is pruned while small text artifacts remain
