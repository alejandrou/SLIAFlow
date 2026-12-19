---
id: SLIA-054
title: The Slicer tests notice when the stand-in for IUMA's app did not start
status: completed
branch: feature/SLIA-054-stand-in-readiness-check
priority: high
depends_on: SLIA-043
required_skills: [slicer]
optional_tools: []
related_adrs: [ADR-0004]
---

# SLIA-054 - The Slicer tests notice when the stand-in for IUMA's app did not start

## Goal

A test whose stand-in did not start fails at once and shows the stand-in's own
error, instead of failing 20 s later with "App not running".

## Context

*Created on 2026-12-17* from the review of `SLIA-043`.

- `SLIAFlowTest._runningVenvPython` takes the process as started when any line of
  its output contains `ready`. The stand-in's refusal of a port in use says
  "127.0.0.1:<port> is al**ready** being served by ...", so a stand-in that has
  exited with 1 is accepted as running.
- Reproduced on 2026-12-17 with a listener on each of its three ports in turn:
  exit code 1, accepted by the condition, and no real readiness line. That line
  is `[stand-in] ready. Press Ctrl+C to stop.`
- **It happens by itself.** `_freeBasePort` asks Windows for a free port P, checks
  P + 1 and P + 2, and closes all three before the stand-in opens them, so another
  process can take one in between. On 2026-12-17, 60 starts made the way the tests
  make them gave 59 that started and one that exited with 1 because P + 1 was
  taken (`workspace/audits/remediation-baseline/standin-start-rate.txt`,
  gitignored).
- In `SLIA-043`, 4 of 12 full Slicer runs failed, in five different tests, all with
  nothing received from the stand-in. A full run starts it from 18 places, so one
  bad start in 60 would fail about a quarter of the runs or more. The rates fit,
  but the logs of those runs do not hold the stand-in's output, so this is the
  **likely** cause, not a proven one.

## Requirements

1. The process counts as started only when it prints the line the stand-in prints
   once its ports are open, and is still running.
2. A process that ended, or that did not get ready in time, fails the test with its
   exit code and its whole output.
3. A test that times out waiting for the stand-in shows the stand-in's output
   and whether it is still running.
4. When the stand-in exits because a port is taken, and the test did not choose the
   port itself, the start is tried again on other ports, a few times at most. Each
   retry is printed, so that it stays visible.

## Out of scope

- The timeouts, and any change to the module or to the stand-in's behaviour.

## Files allowed

Confirmed at specification on 2026-12-19.

- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`
- `tasks/active/SLIA-054-stand-in-readiness-check.md` (this card)

`_runningVenvPython` and `_freeBasePort` are not named in `docs/`, `.ai/`,
`scripts/` or `tools/`, and no document holds the test count, so no document
changes.

## Relevant skills and references

- Slicer skill.
- `docs/development/testing_strategy.md`; `SLIA-043`, *Completion evidence*.

## Implementation plan

Specification of 2026-12-19, from `SLIAFlowTest.py` at `7214270`. The
stand-in is the only caller of `_runningVenvPython`; 18 tests start it through
`_runningStandIn`. The stand-in prints `ERROR: 127.0.0.1:<port> is already
being served by ...` and returns 1 when any of its three ports is taken
(`iuma_app_standin.main`, `igtl_transport.portInUseMessage`), and a socket
listening on `127.0.0.1` is enough to cause it.

1. Replace `_runningVenvPython` with two parts:
   - `_startVenvPython(arguments, description, readyLine)` starts the process
     and returns a small `_VenvProcess` record (process, output lines,
     description) once the process printed `readyLine` as a whole line and is
     still running, or has ended, or 20 s (`CONNECTION_TIMEOUT_SEC`) have
     passed. It does not fail by itself. Its `report()` says whether the process
     is still running or its exit code, followed by its whole output; after an
     exit it first lets the reader thread take the last lines.
   - `_reportingVenvPython(process)` is a context manager for the block that
     uses the process: an `AssertionError` raised in the block gets the
     process's `report()` appended to its message, and the process is stopped
     at the end.
2. `_runningStandIn` waits for `[stand-in] ready. Press Ctrl+C to stop.`
   (`STAND_IN_READY_LINE`). A start that did not get ready fails the test with
   the ports and the report. When `basePort` was not passed, and the stand-in
   ended with exit code 1 and "is already being served by", it starts again on
   new ports, at most 3 starts in all (`STAND_IN_START_ATTEMPTS`). Each retry is
   printed with the ports and the refusal, and kept in the yielded
   `standIn["retries"]`.
3. Tests listen on `127.0.0.1` only.

Red first: the two new tests are first run against the current readiness rule
(any line containing `ready`, no report, no retry), through the new interface,
and fail; then the rule is changed.

## Acceptance criteria

1. With a port the test chose taken on `127.0.0.1`, starting the stand-in fails at
   once, and the message holds "already being served" and exit code 1. With a port
   the fixture chose taken, it starts on other ports and says so.
2. A timeout waiting for the stand-in shows its output.
3. Five full `-Headful` runs in a row: none fails with the stand-in not started and
   unreported. Any failure is recorded with the output it now shows.

## Test plan

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| 1 | `SLIAFlowTest.test_standInStartReportsATakenPort`: holds a loopback port, once passed as `basePort` (fails within 10 s, "already being served", exit code 1) and once as the port the fixture chose (starts on other ports, retry printed and recorded) | automated |
| 2 | `SLIAFlowTest.test_helperFailureShowsItsOutput`: a `.venv` Python that prints the ready line; a failure in the block names "still running" while it runs, and its exit code and later output once it ended | automated |
| 1 | `SLIAFlowTest.test_standInStartReportsATakenPort`, subtest "taken at every start" (added for the second review): the fixture picks the held port every time; 3 starts, retries "2 of 3" and "3 of 3" each with the refusal, then a failure naming the port and exit code 1 | automated |
| 1 | `SLIAFlowTest.test_standInStartReportsATimeout` (added for review finding 3): a helper in the stand-in's place prints a known line and stalls; the start fails after 5 s, tried once, the helper is stopped, and the message holds "within 5 s" and the known line | automated |
| 3 | `run-slicer-tests.ps1 -Headful`, five times in a row | automated |

Tests to add or change, and how each one will be shown to fail first:

- Both new tests are run with `-Test` against the current rule (any line with
  `ready`, no report, no retry) put behind the new interface: test 1 fails
  because no failure is raised and the taken port is yielded; test 2 because
  the message lacks the output and the process state.
- Before the task is reported implemented: `run-slicer-tests.ps1` (headless,
  full), the five `-Headful` runs of criterion 3, and `run-fast-checks.ps1`.

## Manual verification

None: only tests change.

## Risks

- If the intermittent failures have another cause, they continue, but with the
  stand-in's output to look at.
- Tests listen on `127.0.0.1` only.

## Documentation impact

None expected.

## Completion evidence

Implementation and automated tests, 2026-12-19, on
`feature/SLIA-054-stand-in-readiness-check` (not committed). Logs are in
`workspace/failfirst/SLIA-054/` (gitignored).

| Run | Result |
| --- | --- |
| Red first: `run-slicer-tests.ps1 -Test standInStartReportsATakenPort,helperFailureShowsItsOutput`, old rule behind the new interface (`red.txt`) | 4 subtests failed, exit 1: the refused stand-in was accepted (`AssertionError not raised`), the taken port was yielded (`62878 == 62878`), and both helper messages lacked the state and output |
| Same two tests plus `test_connectionsRowsFollowTheStandIn`, new rule (`green.txt`) | 3 tests, OK, exit 0 |
| `run-fast-checks.ps1` | Python quality passed, 64 simulator tests OK, exit 0 |
| `run-slicer-tests.ps1`, full headless (`headless.txt`) | 166 tests, OK (skipped=18), exit 0 |
| `run-slicer-tests.ps1 -Headful`, five in a row (`headful-1.txt` to `headful-5.txt`) | each 166 tests, OK (skipped=1), exit 0; 79 to 113 s |

- Criterion 3: none of the five headful runs, nor the headless run, failed, and
  no stand-in retry was printed in any of them (the retry was seen only in
  `test_standInStartReportsATakenPort`). Five runs are too few to show that the
  earlier rate of about one bad start in four runs is gone; they show no
  regression.
- A first attempt at the five headful runs passed `-Headful` by array splatting;
  it wrote empty logs and ran nothing, so it is not counted.
- Not run: `-Target Build -Headful`, the step before manual verification, as
  this task has no manual verification.

Fixes for the three review findings below, 2026-12-19, same branch, not
committed:

1. `test_connectionsForgetASenderThatLeft` runs its first sender in a normal
   `with` block; a `contextlib.ExitStack` keeps the connection settings open
   through both senders, so a failed wait reaches `_reportingVenvPython`.
2. `test_helperFailureShowsItsOutput`: the helper ends only after the test
   creates a release file, so a late sight of the ready line no longer matters.
3. New `test_standInStartReportsATimeout`: the expected ready line is one the
   stand-in never prints and the start deadline is 3 s. It checks that one
   start is tried, the stand-in is stopped, and the message names
   "within 3 s" and ends with the report "is still running" with its output.
   The fixture's failure message now says `within N s` when the start timed
   out, and a start that timed out never counts as a taken port.

| Run | Result |
| --- | --- |
| `run-fast-checks.ps1` | Python quality passed, 64 simulator tests OK, exit 0 |
| `run-slicer-tests.ps1 -Test standInStartReportsATimeout,helperFailureShowsItsOutput,standInStartReportsATakenPort,connectionsForgetASenderThatLeft` (`review-fixes-focused.txt`) | 4 tests, OK, exit 0 |
| `run-slicer-tests.ps1`, full headless (`review-fixes-headless.txt`) | 167 tests, OK (skipped=18), exit 0 |
| `run-slicer-tests.ps1 -Headful`, full (`review-fixes-headful.txt`) | 167 tests, OK (skipped=1), exit 0 |

- The new timeout test was not run red first; on the old fixture it would fail
  on the missing `within 3 s`. Finding 1 has no test of its own: it is a
  change in how one test closes its fixture.

Fixes for the second review's three findings, 2026-12-19, same branch, not
committed. They replace parts of the fixes above: the timeout test now uses a
helper and a 5 s deadline.

1. `test_standInStartReportsATakenPort`, "chosen by the fixture": asks for at
   least one retry, not exactly one, and checks that the first retry holds the
   held port's refusal and "(2 of 3)". Every check there shows all retry
   messages. New subtest "taken at every start" covers the retry limit with
   the held port chosen at all 3 starts.
2. `test_standInStartReportsATimeout`: a `.venv` Python helper takes the
   stand-in's place, prints `[stand-in] a known line before stalling`, and
   never prints the ready line. The test checks that line is in the failure,
   and stops the helper itself through `addCleanup` as well.
3. `test_connectionsForgetASenderThatLeft`: `_runningStandIn` now also yields
   its process as `process`. The test saves the first sender's final report
   when it stops, and a failed "HS Cube to lose the stand-in" wait ends with
   that report.

No test was run after these edits (owner's instruction, 2026-12-19); only a
compile check of `SLIAFlowTest.py` passed. The full headless and full
`-Headful` runs of owner decision 7 are still needed before the task is
reported implemented again.

## Review findings

Branch review on 2026-12-19 covered the working tree against local main at
`7214270`.

1. **P2. The sender-replacement test drops diagnostics for its first sender.**
   In `test_connectionsForgetASenderThatLeft`, a timeout during the first
   `_waitForRow` reaches `standInRun.__exit__(None, None, None)`. This
   closes the context without passing the assertion to `_reportingVenvPython`.
   A local check with a real helper process reproduced the missing output when
   closing that way. Put the first sender inside a normal `with` block and
   end that block before waiting for disconnection. Keep the connection
   settings open through both senders and the port reuse.
2. **P3. The failure-reporting regression test depends on a one-second
   scheduling window.** `test_helperFailureShowsItsOutput` lets the helper
   exit one second after writing the ready line. If the parent or reader
   thread is delayed, the check of `started.ready` fails before it exercises
   reporting. A controlled delay reproduced this using the real helper.
   Have the child wait for an explicit signal after the parent sees readiness.
3. **Coverage gap.** The regressions exercise port refusal and assertion
   reporting after launch. A live child that never prints the readiness line
   is untested in the suite. A local probe confirmed that the startup deadline
   returns an unready child with its output available. Add a short,
   controlled test that also verifies the fixture stops that child and shows
   its output in a message that names the startup timeout.

Fresh checks passed with exit code 0. The source headful test selection
`standInStartReportsATakenPort,helperFailureShowsItsOutput,connectionsRowsFollowTheStandIn`
ran 3 tests, and `run-fast-checks.ps1` passed Python quality and 64 simulator
tests. The existing logs confirm one full headless run and five full headful
runs, each with a successful summary. The full runs were inspected during
review. The focused run was rerun for this review.

### Second branch review

All three earlier changes are present. The helper now waits for a release file.
A forced timeout during the first sender's receive wait included its real output.
The startup timeout test covers the deadline and checks that the child stops.

1. **P2. The port-refusal regression fails after a valid second retry.**
   The first focused headful run failed with `2 != 1` in
   `test_standInStartReportsATakenPort` while the fast suite was also running.
   The fixture recovered and printed readiness on the third start. The
   regression assumes a fresh port range can never be taken, even though
   the fixture supports another retry for exactly that case. Its stdout
   capture also hides the refusals in this failure. Validate the first
   induced collision, preserve captured refusals on failure, and cover the
   retry limit with controlled attempts.
2. **P3. The startup-timeout test can pass with no child output.**
   `test_standInStartReportsATimeout` compares the exception to a report
   generated by the same helper. A local probe drained and discarded all
   child output and the test still passed. Use a child that prints a known
   diagnostic before stalling, assert the diagnostic appears in the
   failure, and make the test clean up the child even if fixture cleanup
   regresses.
3. **P3. The sender-replacement test still loses diagnostics during the
   disconnection wait.** A forced failure while waiting for "HS Cube to
   lose the stand-in" showed just the assertion. Capture the first
   sender's final exit code and output before waiting for disconnection
   and include them if that wait fails.

The first focused headful run ran four tests and exited 1 with the retry
assertion failure above. An isolated rerun passed all four, exit 0.
`run-fast-checks.ps1` passed Python quality and 64 simulator tests, exit 0.
Saved logs for the current 167-test revision show one full headless pass
and one full headful pass. The five earlier headful passes covered the
166-test revision.

## Human approval

*Approved by the project owner on 2026-12-19 after the second review's fixes:
"commit it and move the card to done", with the branch to be pushed and
rebased onto `main`.* Independent review: two rounds, see *Review findings*.
The second round's fixes were not reviewed again, and, on the owner's
instruction, no Slicer test was run after them: the full headless and
`-Headful` runs of owner decision 7 cover the revision before them.
