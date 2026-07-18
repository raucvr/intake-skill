Feature: Intake reliability hardening
  Data filing, archive cleanup, locking, and date validation stay safe.

  Scenario: Two recordings in the same minute are both synced
    Given a temporary intake workspace
    And two Voice Memos recorded in the same minute of day "20260512"
    When I sync the workspace
    Then two distinct audio files exist for day "20260512"
    And the later recording uses second-precision naming
    When I sync the workspace again
    Then both recordings skip because destinations exist
    And two distinct audio files exist for day "20260512"

  Scenario: Archive manifest excludes ASR working segments
    Given a temporary intake workspace
    And a processed day with ASR working segments exists for day "20260512"
    When I archive day "20260512"
    Then the archive manifest contains no ASR working segment entries
    And the archived day folder has no ASR segments directory

  Scenario: Retention removes ASR working segments with day audio
    Given a temporary intake workspace
    And an old local audio file with ASR working segments has a verified archive
    When I apply retention in the workspace
    Then the old local audio is pruned
    And the ASR working segments directory is removed
    And small text artifacts remain

  Scenario: An unlocked empty scheduler lock file is safely reused
    Given a temporary intake workspace
    And an empty scheduler lock file exists
    When I run the scheduler catch-up with the unlocked lock file
    Then the scheduler run succeeds
    And the empty lock file is still present

  Scenario: An invalid calendar date is rejected with a clear error
    Given a temporary intake workspace
    When I run the CLI with date "20261345"
    Then the CLI rejects the date with a clear error
