---
id: SLIA-056
title: The simulator tests start again when a port they chose was taken
status: completed
branch: feature/SLIA-056-simulator-tests-port-race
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

Confirmed at specification, 2026-12-19.

- `tools/simulators/tests/test_iuma_app_standin.py`
- `tools/simulators/tests/test_igtl_recorder.py`
- `tools/simulators/tests/support.py`
- `tasks/active/SLIA-056-simulator-tests-port-race.md`

Ports chosen by `freeBasePort()` are opened in these places, all covered:

| Where | What opens the ports |
| --- | --- |
| `StandInWireTest.setUp` | `StandIn.start()` |
| `StandInAppFormTest._sendOneCube` | `StandIn.start()` |
| `ImageStreamServerDeliveryTest.setUp` | `ImageStreamServer.start()` |
| `StandInOutputTest.test_everyLineItPrintsSaysItIsAStandIn` | the stand-in run as a process |
| `RecorderStandInTest._startStandIn` | `StandIn.start()` |
| `RecorderStandInTest.test_recordsFromAServerThatStartsLater` | `_RawServer`, after the recorder started |
| `RecorderStandInTest.test_sendsNothingToTheServer` | `_RawServer` |
| `RecorderRawServerTest.setUp` | `_RawServer` |

`_RawServer` sets `SO_REUSEADDR`, and on Windows that lets it bind over another
listener without an error (`PortRefusalTest`'s docstring, `SLIA-017`), so a taken
port is not even seen today. It stops setting the option and raises
`PortRefusedError` when its bind fails because the port is held
(`igtl_transport._meansPortIsHeld`). Windows allows a bind without the option
over `TIME_WAIT` (`assertPortCanBeServed`'s docstring).

The transport tests (`test_igtl_transport.py`) choose their ports with their own
`freeLocalPort()` and are not covered; see *Risks*.

## Relevant skills and references

- `SLIA-054` (`tasks/completed/`): its fixture's retry rule, its tests for a
  taken port and the retry limit, and its *Review findings*.
- `tools/simulators/stratum_sim/igtl_transport.py`: `PortRefusedError`,
  `portInUseMessage`.
- `docs/development/testing_strategy.md`, *Fast checks*.

## Implementation plan

1. `support.py` takes `freeBasePort()` from `test_iuma_app_standin.py` (both test
   files import it from there) and adds:
   - `START_ATTEMPTS = 3`;
   - `startOnFreePorts(start, *, choosePort=freeBasePort, report=None)`: calls
     `start(choosePort())` and returns its result. A `PortRefusedError` whose
     text holds "already being served" chooses again, up to 3 starts, and each
     retry is reported as "The ports from 127.0.0.1:P were taken; starting again
     on new ports (n of 3).", followed by the refusal. By default the report is
     printed on stderr, with unittest's own output. After the third refusal it
     raises `AssertionError` naming the 3 starts and holding every refusal. Any
     other exception goes straight up after one call;
   - `runStandInProcess(header, basePort, *extra)`: the stand-in run as a process
     for 1 s, returning the `CompletedProcess`;
   - `startedStandInProcess(header)`: the start for `startOnFreePorts` built on it.
     It raises `PortRefusedError`, with exit code, stdout and stderr, when the
     stand-in exits 1 having printed "already being served". Otherwise it returns
     (base port, completed run);
   - `describeRun(completed)`: the exit code, the stdout and the stderr, for a
     failure message.
   The test files share `startedStandIn`, `startedServer` and `heldPort(offset=0)`
   (`test_iuma_app_standin.py`): a base port P with a socket listening on
   P + offset. The holder binds port 0 and stays open, so nothing can take its
   port before the test does; the ports below it were checked free while it was
   held.
2. Every place in the *Files allowed* table builds its start as a function of the
   base port and calls `startOnFreePorts`. Tests read the port from what was
   started (`standIn.basePort`, `server.port`) and no longer choose it in advance.
3. `_RawServer` binds without `SO_REUSEADDR` and turns a held-port bind error into
   `PortRefusedError`; any other bind error is raised as it is.
4. `test_recordsFromAServerThatStartsLater` retries as one start: the recorder, the
   1.5 s wait, then the server. A refused server stops that recorder first, and
   each start records into its own folder.
5. `StandInOutputTest` asserts the exit code with `describeRun` as the message.

## Acceptance criteria

1. With a port held taken on `127.0.0.1` and returned first by the port chooser,
   the stand-in run as a process, `StandIn.start()`, `ImageStreamServer.start()`
   and `_RawServer` each start on other ports, and a process run that moved ports
   ends with exit code 0. The first retry is reported, holds the held port's
   refusal and says "(2 of 3)". A `StandIn` refused at its third port has closed
   the listeners on the first two, and the delayed recorder of
   `test_recordsFromAServerThatStartsLater` records from the server on the new
   port after stopping the refused start's recorder.
2. With the taken port returned at every start, each fails after 3 starts and 2
   reported retries, checked as numbers rather than read from `START_ATTEMPTS`,
   with every refusal in the failure; a start that fails for another reason fails at
   once, after one start.
3. A failure of the stand-in run as a process shows its exit code, stdout and
   stderr; seen failing first with today's message.
4. `run_tests.py` on the real suite: all tests pass, exit 0.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `PortRetryTest.test_eachStartMovesOffATakenPort` (`test_iuma_app_standin.py`), one subtest per start: stand-in process, `StandIn`, `ImageStreamServer`; `PortRetryTest.test_aStandInTakenAtItsThirdPortLetsTheFirstTwoGo`; `RawServerPortRetryTest.test_rawServerMovesOffATakenPort` and `RecorderStandInTest.test_recordsFromAServerThatStartsLaterOnAPortTakenAtFirst` (`test_igtl_recorder.py`) | automated |
| 2 | `PortRetryTest.test_eachStartGivesUpAfterThreeTakenStarts` (same subtests) and `test_aFailureThatIsNotATakenPortIsNotRetried`; `RawServerPortRetryTest.test_rawServerGivesUpAfterThreeTakenStarts` | automated |
| 1, the default report | `RawServerPortRetryTest.test_retriesAreReportedOnStderrByDefault`: the retry, its count and the refusal reach stderr when no report is given | automated |
| 3 | `PortRetryTest.test_aFailedStandInRunShowsItsExitCodeAndOutput`: runs the stand-in on a held port, its port on purpose, never retried | automated |
| 4 | `.\.venv\Scripts\python.exe tools\simulators\tests\run_tests.py` and `run-fast-checks.ps1` | automated |

Held ports are sockets listening on `127.0.0.1`. The tests pass a port chooser
that returns the held base port first (criterion 1) or every time (criterion 2),
and a report that keeps the retries.

Red first: the new tests are first run with `startOnFreePorts` making one start
and no retry, and `describeRun` giving only stderr, today's message. Criteria 1
and 2 then fail because the refusal is raised on the first start and nothing is
reported. Criterion 3 fails because the message lacks the exit code and the
stdout. Then the retry and the message are written.

## Manual verification

None: only the simulator tests change.

## Risks

- Retries make a port that is taken for a real reason look like bad luck; the
  printed retries and the 3-start limit keep it visible.
- Without retries seen in normal runs, the fix cannot be shown to remove the
  intermittent failure; it can only be shown to handle a taken port.
- The transport tests (`ClientWatchTest`, `PortRefusalTest`,
  `SeparateProcessSharingTest`) choose ports with `freeLocalPort()` and keep
  the same race. `PortRefusalTest` takes its own port on purpose, so a retry
  there needs its own rule. They are left for a follow-up card so that this
  task keeps to its scope.

## Documentation impact

None expected.

## Completion evidence

*Implemented 2026-12-19 on `feature/SLIA-056-simulator-tests-port-race`, not
committed.* Logs in the session scratchpad, not kept in the repository.

| Run | Result |
| --- | --- |
| Red first: `python -m unittest tests.test_iuma_app_standin.PortRetryTest tests.test_igtl_recorder.RawServerPortRetryTest` from `tools/simulators`, `startOnFreePorts` one start and no retry, `describeRun` stderr only | 6 tests, failures=3, errors=6, exit 1: the in-process and raw-server starts raised `PortRefusedError` ("127.0.0.1:P is already being served ...") on the first start; the process start returned on the held port (`51714 == 51714 : (no retry)`) and gave up never (`AssertionError not raised`); the message lacked the exit code (`'exit code 1' not found in ''`) |
| `test_aFailureThatIsNotATakenPortIsNotRetried`, which passes against the no-retry stub, run against a helper that retries every exception | 2 subtests failed, exit 1: `3 != 1` for a `ValueError` and for the reserved port 18948 |
| Same 6 tests, real helper | 6 tests, OK, exit 0 |
| `.\.venv\Scripts\python.exe tools\simulators\tests\run_tests.py` | 70 tests, OK, exit 0 (64 before) |
| `run-fast-checks.ps1` | Python quality passed, 70 simulator tests OK, exit 0. Its first two runs failed in Ruff (I001 line length, B023 loop closures in the new tests), fixed |
| `run-slicer-tests.ps1`, full headless | 167 tests, OK (skipped=18), exit 0 |

- No retry was printed in the normal runs: the fix is shown to handle a taken
  port, not yet to have removed the intermittent failure (*Risks*).
- `-Headful` not run: no file under `extensions/SLIAFlow/` changed.
- Manual verification: none (only simulator tests changed).

*After the first review, 2026-12-20* (see *Review findings*):

| Run | Result |
| --- | --- |
| Mutants in memory against the changed and new tests (`mutants2.py` in the scratchpad) | Each fails: the second process run exiting 2 fails the move test (exit code 2 shown); `START_ATTEMPTS = 4` fails both give-up tests (4 failures, a fourth start reported); a `StandIn.start` that does not stop on a refusal fails the third-port test (bind refused, WinError 10048, on both lower ports); no retry, and a refused start whose recorder is left running, each fail the delayed-recorder test |
| `heldPort(0)` and `heldPort(2)` with `freeBasePort` replaced by a function that fails | Neither calls it; the held port refuses a bind (WinError 10048) |
| `python -m unittest` on `PortRetryTest`, `RawServerPortRetryTest`, `RecorderStandInTest` | 13 tests, OK, exit 0 |
| `.\.venv\Scripts\python.exe tools\simulators\tests\run_tests.py` | 72 tests, OK, exit 0 |
| `scripts\development\run-fast-checks.ps1` | Python quality passed, 72 simulator tests OK, exit 0 |
| `git diff --check` | clean |

The Slicer run was not repeated: only the simulator tests changed.

*After the second review, 2026-12-20:*

| Run | Result |
| --- | --- |
| Mutants in memory (`mutants3.py`, `mutant3b.py` in the scratchpad) | The reviewer's case, the retry forced onto base - 1 over the first two ports, now passes with the real stand-in; a `StandIn.start` that does not stop on a refusal fails the third-port test (`{P: False, P+1: False} != {P: True, P+1: True}`; with the overlap forced it gives up after 3 starts instead); a default report that prints nothing fails the stderr test (`not found in '(nothing on stderr)'`); the real code passes both |
| `scripts\development\run-fast-checks.ps1` | Python quality passed, 73 simulator tests OK, exit 0 |
| `git diff --check` | clean |

## Review findings

*First independent review, 2026-12-20.* The reviewer read the staged and unstaged
changes against `main` and ran `run-fast-checks.ps1` (exit 0). Each finding was
addressed on the same branch; the fix awaits the next review.

| Finding | Fix |
| --- | --- |
| P2: `heldPort()` took its port from `freeBasePort()`, which closes it before the holder binds, so another socket could take it first (reproduced: WinError 10048 before the retry logic) | The holder binds port 0 and stays open; `heldPort(offset)` checks the ports below the held one while holding it |
| P2: the process move test passed when the second start failed | `processBasePort` asserts exit code 0 with `describeRun` as the message |
| P3: the give-up tests took 3 from `START_ATTEMPTS`, so 4 passed too | They assert 3 starts, 2 retries, "(2 of 3)" and "(3 of 3)" |
| Suggested regression tests: a collision on the third stand-in port, and the delayed recorder after a collision | `test_aStandInTakenAtItsThirdPortLetsTheFirstTwoGo` and `test_recordsFromAServerThatStartsLaterOnAPortTakenAtFirst` |

*Second independent review, 2026-12-20.* The earlier findings were confirmed
addressed; `run-fast-checks.ps1` exit 0. Addressed on the same branch; the fix
awaits the next review.

| Finding | Fix |
| --- | --- |
| P2: the third-port test probed the first two ports after the retry had started, and a retry on overlapping ports made it report a leak (reproduced with the retry at base - 1: WinError 10048 on both probes) | The port chooser probes the two ports when asked for the retry's ports, after the refused start and before the retry; the test asserts both were free then |
| P3: no test went through the default report, which writes the retries to stderr | `test_retriesAreReportedOnStderrByDefault` captures stderr with no report given |

## Human approval

*Approved by the project owner on 2026-12-20 after the second review's fixes:
"commit it and move the task to done, push it and prepare it to pr".*
Independent review: two rounds, see *Review findings*. The second round's
fixes were not reviewed again. The full headless Slicer run covers the
revision before the reviews; the review fixes changed only simulator tests,
covered by `run-fast-checks.ps1`.
