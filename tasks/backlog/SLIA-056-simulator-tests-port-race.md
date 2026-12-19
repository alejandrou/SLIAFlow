---
id: SLIA-056
title: The simulator tests start again when a port they chose was taken
status: backlog
branch:
priority: high
depends_on: SLIA-054
required_skills: []
optional_tools: []
related_adrs: []
---

# SLIA-056 - The simulator tests start again when a port they chose was taken

## Goal

The simulator tests stop failing at random when another process takes a port
between the moment a test finds it free and the moment the stand-in or a
server opens it. When a start still fails, the failure shows why.

## Context

*Created on 2026-12-19* after the push of `SLIA-054`.

- On the first push of `feature/SLIA-054-stand-in-readiness-check`, the pre-push
  hook's fast checks failed in
  `StandInOutputTest.test_everyLineItPrintsSaysItIsAStandIn`
  (`tools/simulators/tests/test_iuma_app_standin.py`): `AssertionError: 1 != 0`
  with an empty message. The branch changed nothing under `tools/simulators/`;
  the second push, with the same code, passed all 64 tests.
- That test runs the stand-in with `--base-port` from `freeBasePort()`, which
  finds three free ports on `127.0.0.1` and closes them again before the
  stand-in opens them. Another process can take one in between.
- The stand-in returns 1 only when it could not open a port
  (`igtl_transport.PortRefusedError`; bad arguments and cubes return 2, a crash
  prints a traceback on stderr). It prints the refusal on **stdout**
  ("ERROR: 127.0.0.1:<port> is already being served by ..."), but the test puts
  only `completed.stderr` in its failure message, which was empty. The port
  race is therefore the likely cause, not a confirmed one.
- `SLIA-054` fixed the same race in the Slicer fixture `_runningStandIn`: ports
  the fixture chose are tried again, at most 3 starts, each retry printed; ports
  a test passed in are never retried. That fixture is in `SLIAFlowTest.py` and
  is not shared with the simulator tests.
- `freeBasePort()` is also used, in-process, by `test_iuma_app_standin.py`
  (`StandIn(...).start()`, `ImageStreamServer(port=...)`) and by
  `test_igtl_recorder.py`, which imports it. These starts have the same race and
  fail with an exception instead of an exit code.

## Requirements

1. Every simulator test that opens ports chosen by `freeBasePort()` starts
   again on new ports when one of them was taken, at most 3 starts in all,
   and prints each retry with the refusal.
2. Only a taken port is retried: any other failure to start fails the test at
   once.
3. Ports a test chose on purpose, for example to hold one taken, are never
   retried.
4. When the stand-in run as a process fails, the failure message holds its exit
   code, its stdout and its stderr.
5. Tests still listen on `127.0.0.1` only.

## Out of scope

- Changes to the stand-in, the recorder or `igtl_transport` themselves.
- The Slicer tests (`SLIA-054`).
- The runner's handling of empty or all-skipped runs (`SLIA-055`).

## Files allowed

Proposed; confirmed at specification.

- `tools/simulators/tests/test_iuma_app_standin.py`
- `tools/simulators/tests/test_igtl_recorder.py`
- `tools/simulators/tests/support.py`

## Relevant skills and references

- `SLIA-054` (`tasks/completed/`): its fixture's retry rule, its tests for a
  taken port and the retry limit, and its *Review findings*.
- `tools/simulators/stratum_sim/igtl_transport.py`: `PortRefusedError`,
  `portInUseMessage`.
- `docs/development/testing_strategy.md`, *Fast checks*.

## Implementation plan

To be written at specification.

## Acceptance criteria

1. With a port held taken on `127.0.0.1` and returned first by `freeBasePort()`,
   the stand-in run as a process and the in-process starts each start on other
   ports, with one retry printed that names the refusal.
2. With the taken port returned at every start, each fails after 3 starts, with
   the refusal in the failure.
3. A failure of the stand-in run as a process shows its exit code, stdout and
   stderr; seen failing first with today's message.
4. `run_tests.py` on the real suite: all tests pass, exit 0.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | New tests in `test_iuma_app_standin.py` and `test_igtl_recorder.py`, to be named at specification | automated |
| 2 | Same tests, taken port at every start | automated |
| 3 | A test that runs the stand-in on a held port and checks the message | automated |
| 4 | `.\.venv\Scripts\python.exe tools\simulators\tests\run_tests.py` and `run-fast-checks.ps1` | automated |

## Manual verification

None: only the simulator tests change.

## Risks

- Retries make a port that is taken for a real reason look like bad luck; the
  printed retries and the 3-start limit keep it visible.
- Without retries seen in normal runs, the fix cannot be shown to remove the
  intermittent failure; it can only be shown to handle a taken port.

## Documentation impact

None expected.

## Completion evidence

## Review findings

## Human approval
