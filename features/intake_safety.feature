Feature: Intake pipeline safety and failure handling
  The Apple Watch voice-memo intake system must fail loudly, never lose audio,
  and never leak private transcript content when permissions, archives,
  engines, locks, or schedules misbehave.

  Scenario: Permission-blocked Voice Memos source is reported instead of looking empty
    Given a temporary intake workspace
    And the Voice Memos source directory is permission blocked
    When I run doctor against the workspace
    Then doctor reports the source as unreadable with remediation guidance
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the scheduler state records a process error mentioning the permission block
    And no email was attempted for day "20260512"

  Scenario: Recordings are filed by recording start time, not file sync time
    Given a temporary intake workspace
    And a Voice Memo stamped "20260512 213000" was synced to disk on a later day
    When I sync the workspace
    Then the audio is filed under day "20260512" as "20260512_2130_watch.m4a"

  Scenario: Re-running sync never duplicates audio
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I sync the workspace
    And I sync the workspace again
    Then the second sync skips every file because the destination exists
    And exactly one audio file exists for day "20260512"

  Scenario: A tampered cloud archive blocks local audio pruning
    Given a temporary intake workspace
    And an old local audio file has a verified archive
    And the archived audio copy is tampered with
    When I apply retention in the workspace
    Then the old local audio is kept because the archive is not verified

  Scenario: An unavailable archive directory makes retention warn and delete nothing
    Given a temporary intake workspace
    And an old local audio file exists without any archive
    When I apply retention in the workspace
    Then retention reports the archive directory as unavailable
    And the old local audio still exists

  Scenario: A failing postprocess engine blocks archive and email, then is retried
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And the postprocess engine is broken
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the scheduler state records a process error for day "20260512"
    And no archive manifest exists for day "20260512"
    And no email was attempted for day "20260512"
    When the postprocess engine is repaired
    And I run the scheduler catch-up with mock engines and email dry-run
    Then the scheduler state records process success and email planned

  Scenario: An active scheduler lock prevents a concurrent run
    Given a temporary intake workspace
    And another live process holds the scheduler lock
    When I attempt the scheduler catch-up while locked
    Then the run is refused because the scheduler lock is active

  Scenario: A stale scheduler lock from a dead process is reclaimed
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And a dead process left a stale scheduler lock
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the scheduler state records process success and email planned
    And the scheduler lock is released

  Scenario: Jobs wait for their schedule and catch up after a missed window
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler without force at "02:30"
    Then both jobs are skipped as not yet due
    When I run the scheduler without force at "09:00"
    Then the scheduler state records process success and email planned

  Scenario: The daily email keeps transcript content out of the body
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler catch-up with mock engines and email dry-run
    And I build the daily email for day "20260512"
    Then the email body contains no transcript content
    And the daily HTML report is attached under subject "Daily Intake 20260512"

  Scenario: Service account Gmail credentials are rejected
    Given a temporary intake workspace
    And a service account credentials file
    When I validate the Gmail credentials file
    Then validation fails asking for an OAuth Desktop app credential

  Scenario: Retention never deletes Voice Memos source recordings
    Given a temporary intake workspace
    And an old source Voice Memo has a verified archive of its intake copy
    When I apply retention in the workspace
    Then the source Voice Memo still exists
    And it is listed as a manual cleanup candidate

  Scenario: An empty day emails a no-new-report notice instead of silently skipping
    Given a temporary intake workspace
    When I run the scheduler catch-up for empty day "20260512"
    Then the scheduler state records an empty-day process skip
    And the email step plans an empty-day notice for day "20260512"

  Scenario: The empty-day notice carries no attachment and no transcript content
    Given a temporary intake workspace
    When I build the empty-day notice email for day "20260512"
    Then the notice says no recordings were found for day "20260512"
    And the notice has no attachment

  Scenario: A missed nightly run is healed at the 08:00 email trigger
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler without force at "08:05"
    Then the scheduler state records process success and email planned
    And the planned email attaches the daily report rather than an empty-day notice

  Scenario: State timestamps reflect when each job actually finished
    Given a temporary intake workspace
    And a synthetic Voice Memo exists for day "20260512"
    And the system clock advances between scheduler steps
    When I run the scheduler catch-up on the live clock
    Then the recorded email completion time is later than the process completion time

  Scenario: Codex postprocessing uses a supported sandbox invocation
    Given a temporary intake workspace
    And a transcript exists for day "20260512"
    When I run codex postprocessing with a stubbed Codex CLI
    Then the codex command uses the workspace-write sandbox and no deprecated flags

  Scenario: A scheduled run refuses to archive when iCloud Drive is unavailable
    Given a temporary intake workspace whose archive parent is missing
    And a synthetic Voice Memo exists for day "20260512"
    When I run the scheduler catch-up with mock engines and email dry-run
    Then the archive step records an unavailable-archive warning
    And retention is skipped and local audio for day "20260512" remains
