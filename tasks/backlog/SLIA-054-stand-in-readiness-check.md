---
id: SLIA-054
title: The Slicer tests notice when the stand-in for IUMA's app did not start
status: backlog
branch:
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

Proposed; confirmed at specification.

- `extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`

## Relevant skills and references

- Slicer skill.
- `docs/development/testing_strategy.md`; `SLIA-043`, *Completion evidence*.

## Implementation plan

To be written at specification.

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
| 1 | A new test that holds a loopback port and starts the stand-in; seen failing first on today's condition | automated |
| 2 | A new test with a process that gets ready and then ends | automated |
| 3 | `run-slicer-tests.ps1 -Headful`, five times | automated |

## Manual verification

None: only tests change.

## Risks

- If the intermittent failures have another cause, they continue, but with the
  stand-in's output to look at.
- Tests listen on `127.0.0.1` only.

## Documentation impact

None expected.

## Completion evidence

## Review findings

## Human approval
