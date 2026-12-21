---
id: SLIA-055
title: The simulator test runner fails when no test really ran
status: backlog
branch:
priority: low
depends_on: SLIA-043
required_skills: []
optional_tools: []
related_adrs: []
---

# SLIA-055 - The simulator test runner fails when no test really ran

## Off the main line

*Priority lowered from medium to low on 2026-12-21* at the owner's decision.

- The main line is UC1 and UC2 as separate processes: `SLIA-046`,
  `SLIA-047`, `SLIA-048`, `SLIA-049`, `SLIA-052` and `SLIA-050`, all high
  priority.
- This card does not block them: it hardens the fast checks, which pass today
  with 64 tests run. Start it by naming it.

## Goal

The fast checks and CI stop passing when the simulator tests were not found or
were all skipped. Today both cases report success.

## Context

*Created on 2026-12-18* from the second review of `SLIA-043`.

- `tools/simulators/tests/run_tests.py` returns `result.wasSuccessful()`. unittest
  counts a run of zero tests, and a run where every test was skipped, as
  successful.
- The review ran the real pre-push hook on a temporary copy of the repository:
  with no test discovered it printed `Ran 0 tests`, `OK`, `Fast checks passed.`
  and exited 0; with every test skipped it also exited 0. A renamed folder or
  test file would silently switch off the simulator tests in the hook and in CI.
- On Windows the suite skips nothing today: `Ran 64 tests`, `OK`, no `skipped`
  (`SLIA-043` baseline). Its only skip, `needsWindowsTcpTable` in
  `test_igtl_transport.py`, is for platforms without the Windows TCP table, so on
  Windows a skip there means that check stopped working.
- The suite grows, so the runner must not require a fixed count such as 64.

## Requirements

1. The runner exits 1, saying why, when no test ran.
2. It exits 1 when every test that ran was skipped.
3. On Windows it exits 1 on any skip, naming each skipped test and its reason.
   Other platforms keep today's behaviour for skips.
4. Otherwise the exit code is unchanged: 0 when all tests passed, 1 on any failure
   or error.

## Out of scope

- A minimum test count.
- Tests of the PowerShell quality scripts and the hook (the remediation plan's
  script block).
- The Slicer test runner.

## Files allowed

Proposed; confirmed at specification.

- `tools/simulators/tests/run_tests.py`
- `tools/simulators/tests/test_run_tests.py` (new)
- `docs/development/testing_strategy.md` (*Fast checks* only)

## Relevant skills and references

- `docs/development/testing_strategy.md`, *Fast checks*; `SLIA-043`, *Review
  findings*.

## Implementation plan

To be written at specification.

## Acceptance criteria

1. `run_tests.py` on the real suite: all tests pass, none skipped, exit 0.
2. New tests call the runner's result check on an empty suite, an all-skipped
   suite, a suite with one skip (with Windows and other platforms simulated), a
   failing suite and a passing suite, and get the exit codes of the requirements.
   The first three are seen failing before the change.
3. `run-fast-checks.ps1` on a copy where discovery finds no test: exit 1, the
   reason printed.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `.\.venv\Scripts\python.exe tools\simulators\tests\run_tests.py` | automated |
| 2 | `test_run_tests.py` | automated |
| 3 | A temporary copy with the test files renamed | manual probe |

## Manual verification

None: only the test runner changes.

## Risks

- A future test that must skip on Windows fails the run until the runner allows
  it. That is intended: the reason is then written down.

## Documentation impact

- `testing_strategy.md`, *Fast checks*: what makes the simulator step fail.

## Completion evidence

## Review findings

## Human approval
