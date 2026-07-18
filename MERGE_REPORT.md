# Intake Skill Merge Report

Date: 2026-07-17

## Scope

This repository is a clean reconciliation of three snapshots:

- origin baseline
- reliability/architecture improvement A
- optimization/coverage improvement B

All three snapshots share origin commit `7588f3d`. The merge was built in an independent workspace; none of the three source snapshots were modified.

## What Was Kept

From the optimization/coverage version:

- macOS LaunchAgent automation with multi-day catch-up
- Codex and Claude postprocess timeouts and artifact verification
- resumable long-audio ASR behavior
- dashboard duration caching
- GitHub Actions for Python 3.10/3.12, executable Gherkin, and pinned Pyright
- broad CLI, scheduler, and optimization regression coverage

From the reliability/architecture version:

- explicit CLI handler and engine registries
- shared low-level utility functions and strict date validation
- dashboard UI separated from request/status logic
- reliability-focused executable Gherkin scenarios
- clearer module boundaries for future maintenance

## Additional Reconciliation Hardening

The two branches had complementary strengths but also overlapping data-safety gaps. The merged version adds:

- persistent source ownership before any audio destination is published
- stable collision names and fail-closed duplicate Voice Memo identities
- no overwrite of unowned legacy files
- private `.sync_staging/` outside dated artifact folders, with crash-residue cleanup
- descriptor-bound copy/QTA writes that cannot follow a swapped staging symlink
- source-hash verification immediately before no-replace atomic publication
- fsync-backed sync destination and manifest replacement
- QTA validation requiring a real audio stream and source-consistent duration
- manifest destinations constrained to names derived from their exact source
- direct non-symlink containment for every dated data and archive directory
- a shared data lock across sync, ASR, mutating archive, and retention
- descriptor-bound ASR segment generation, directory identity checks, and no-replace segment publication
- identity-bound, no-replace publication for ASR transcript and metadata outputs
- exact archive-tree verification, including path, symlink, extra-file, hash, and non-empty-audio checks
- per-audio retention proof rechecked immediately before deletion
- quarantine-first retention with planned file/directory identity binding and failure recovery
- scheduler state checkpoints after every completed process/email step
- status-probe race retry and one strict date validator across CLI/dashboard

## Behavioral Boundary

The tool still never deletes Apple Voice Memos source files. It only emits a reviewable manual cleanup-candidate list after per-recording archive proof. Live MLX Qwen3 ASR, Codex/Claude postprocessing, Gmail delivery, launchd installation, and real iCloud Drive behavior remain environment-dependent integrations and are not exercised by the offline suite.

## Residual Defense-in-Depth Notes

The final independent review found no P0/P1 blocker. Three low-priority cases remain under a hostile same-user process that deliberately mutates private temporary basenames between individual filesystem syscalls: sync/archive manifest staging is not uniformly inode-bound, a directory `fsync` failure after a successful retention unlink can make the JSON summary conservatively report `kept`, and identity-check-then-unlink cleanup has a very small replacement window. Normal in-process concurrency is serialized by the shared data lock, archive verification fails closed, and the adversarial cases that could overwrite external content or delete a concurrent destination are covered by regression tests.

## Verification

Run from the repository root:

```bash
python -m pytest -q
npx --yes pyright@1.1.402 --pythonpath "$(which python)" src
git diff --check
```

The final local verification result is recorded in `docs/working.md`.

Result: 203 tests passed (158 ordinary tests and 45 executable Gherkin scenarios), pinned Pyright reported 0 errors, all 16 package modules parsed with the Python 3.10 grammar, and `git diff --check` passed.
