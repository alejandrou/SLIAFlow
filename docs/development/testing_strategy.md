# Testing Strategy

This document defines how SLIAFlow Slicer code is tested and what counts as
evidence. The per-task procedure lives in the task card; the manual procedure
lives in `.ai/workflows/manual-verification-workflow.md`.

## The three levels

Each level proves something the others cannot. None of them replaces another.

| Level | Tool | Runs in | Proves | Cannot prove |
| --- | --- | --- | --- | --- |
| Static analysis | Ruff | Plain Python, seconds | Undefined names, shadowed imports, unused imports, mutable default arguments | Any behaviour |
| Automated tests | `SLIAFlowTest` | Real Slicer, real MRML | That the module still behaves as specified | That anything is legible on screen |
| Manual verification | A person in Slicer | Real Slicer with a window | That the operator can actually see and use it | Nothing, repeatably |

While SLIAFlow is presentation-only, manual verification carries most of the
weight, so every task must define it explicitly.

### Why there is no static type checker

A static type checker was evaluated on this codebase and removed. Slicer's C++
application injects `slicer.app`, `slicer.util`, `slicer.mrmlScene`, the
`vtkMRML*` classes, and the VTK bindings into the module namespace at runtime.
A type checker therefore has two possible outcomes, both useless here:

- It cannot resolve `slicer` and `vtk`. Every expression that touches them
  becomes an unknown type and is not checked, which is nearly the whole module.
  A clean report then means the checker examined almost nothing.
- It is pointed at a real Slicer installation so the imports resolve. It then
  reports the runtime-injected attributes as errors. The measured result was
  52 errors, all false positives.

Do not reintroduce one without new evidence that this has changed. Ruff has no
such problem because it reasons about names and syntax rather than about the
contents of external modules. Ruff also earns its place empirically: it caught
an `F402` shadowed-import defect in module code that a fully passing test suite
had accepted.

## Rules for a solid test

These rules exist because a passing test that cannot fail is worse than no
test. It produces false confidence and hides the regression it was written to
catch.

1. **Every test must be observed failing before it is accepted.** Run a new or
   changed test against the code as it was before the change and record the
   actual failure message in the task card's completion evidence. A test never
   seen red is not evidence and must not be reported as coverage.
2. **Assert the acceptance criterion, not the implementation.** If the
   criterion is that the operator sees a message, assert what reaches the
   renderer, not that a variable was assigned. Reading a value back in the same
   call stack that wrote it proves only that Python assignment works.
3. **Let the event loop run before asserting anything user-visible.** Slicer
   observers, including the DataProbe slice-view annotations, react only once
   the event loop turns. An assertion made before that can pass against a view
   that displays nothing.
4. **Classify expected values by their authority.** Internal implementation
   details should be imported from production and tested through behavior.
   External or public contracts need independently maintained expected values
   so production and test cannot drift together. Derived invariants should be
   calculated from the specification or a small independent oracle, never from
   the SUT output being judged. Every contract literal must name or cite its
   authority.
5. **Never copy an expected value out of observed output without knowing why it
   has that value.** If the reason cannot be stated in one sentence, the test
   records current behaviour rather than required behaviour, and it will pass
   through the next real defect.
6. **One behaviour per test.** Tests must be independent and must not depend on
   execution order. `setUp` clears the MRML scene.
7. **Use approved data for the level being tested.** Automated unit tests may use
   small in-memory placeholder fixtures for deterministic assertions, labelled as
   test fixtures. Manual and integration image checks must use the real approved
   input named by the task. See `.ai/policies/medical-data-policy.md`.

## Traceability

Every task card fills in `## Test plan` before implementation, as a table
mapping each acceptance criterion to how it is verified:

| Acceptance criterion | Verified by | Type |
| --- | --- | --- |
| The result pane shows the waiting message | `SLIAFlowTest.test_layoutContractAndLifecycle` | automated |
| The message is legible over the dark view | Manual step 4 | manual |

Rules:

- No acceptance criterion may be left without a row.
- A criterion verified manually must name a numbered step in the card's
  `## Manual verification` section rather than only saying "manual".
- Writing the test plan before the implementation is what keeps tests derived
  from the specification instead of reverse-engineered from whatever the code
  happened to do.

## Test discovery

`SLIAFlowTest` derives `moduleTestNames` from `unittest.TestLoader`, so Slicer's
`Reload and Test` button and the command-line runner execute exactly the same
set of test methods. Do not hand-maintain a list of test names: a hand-written
list silently omits any test method that is forgotten, and the two execution
paths then disagree about what "all tests pass" means.

They must also agree about what a skip means. `Reload and Test` calls `runTest`
on one instance, and the inherited `ScriptedLoadableModuleTest.runTest` calls
each test method directly, so a `skipTest` escapes as an exception and every
later test silently does not run. `SLIAFlowTest.runTest` therefore overrides it
to run `moduleTestNames` through `unittest.TextTestRunner`, the same machinery
as the command-line runner: skips are reported in the Python console and the
run continues, and any failure or error fails the button.
`SLIAFlowTest.test_reloadAndTestRunsPastSkippedTests` guards this. Keep the
override; do not replace it with a hand-written loop.

The command-line runner loads every `TestCase` in the `SLIAFlow` module
namespace, which is only `SLIAFlowTest`, so a full run reports the same count as
`Reload and Test`. `SLIAFlow.py` used to import `ScriptedLoadableModuleTest`,
and the runner then ran that base class's empty `runTest` as one extra test; it
no longer does.

A run with `-Test` (below) selects from `SLIAFlowTest` alone. That selection is
written into the runner's `--python-code` and nowhere else, so `Reload and
Test` and a normal Slicer session always run every test.

## Test location

The tests live in the `SLIAFlowTest` class in
`extensions/SLIAFlow/SLIAFlow/SLIAFlowLib/SLIAFlowTest.py`, which `SLIAFlow.py`
imports. Slicer requires the test case class to be named `<ModuleName>Test` and
to be importable from the module file, and the `Reload and Test` button depends
on that.

## Running the tests

### Static analysis

```powershell
.\scripts\development\run-python-quality.ps1
```

The script resolves Ruff from the ignored root `.venv` first and from `PATH`
second, prints the executable it used and its version, and exits nonzero when
Ruff is missing, is not the version pinned in
`tools/simulators/requirements-dev.txt`, or reports a finding. It never passes silently because the tool
could not be found.

It lints four targets: `extensions/SLIAFlow/SLIAFlow`, `scripts/development`,
`tools/simulators` and `tools/processing`. It then compares the files it linted with every Python
file Git tracks or would track, and fails naming any that no target covered. A
new folder with Python code has to be added to `include` in `pyproject.toml`
and to the targets in the script.

### Fast checks

```powershell
.\scripts\development\run-fast-checks.ps1
```

Runs the checks that need no Slicer, in order: the static analysis above, then
the simulator tests (`tools/simulators/tests/run_tests.py`), then the
processing tests (`tools/processing/tests/run_tests.py`). It stops at the
first failure, prints each step's result and duration, and exits 0 only when
every step passed. It takes about a minute and a half and needs the root `.venv` with
`tools/simulators/requirements.txt` and `requirements-dev.txt` installed.

It runs in two places without anyone asking for it:

- **Before every push**, through `scripts/git-hooks/pre-push`. Activate the
  hook once per clone:

  ```powershell
  git config core.hooksPath scripts/git-hooks
  ```

- **On GitHub**, on every push and pull request
  (`.github/workflows/fast-checks.yml`).

The hook checks the files on disk, not the commits being pushed. With
uncommitted changes the two differ, and only the GitHub run checks what was
pushed.

The fast checks say nothing about the Slicer module's behaviour. They do not
replace the Slicer runs below.

### Automated tests against the working tree

```powershell
.\scripts\development\run-slicer-tests.ps1
```

This is the default, equivalent to `-Target Source`. It launches the Slicer
executable configured in `config/local.json` with `--additional-module-paths`
pointing at `extensions/SLIAFlow/SLIAFlow`, so it exercises the files currently
being edited.

It also loads the pinned OpenIGTLinkIF build from
`build\SlicerOpenIGTLink\inner-build`, which the Connections section needs
(`SLIA-035`, `docs/development/openigtlink_setup.md`), and fails naming that
folder when it is missing. The connector tests start the stand-in for IUMA's
app from the repository `.venv` on free local ports, with a placeholder cube
written by the test.

Before running any test, the runner prints the path the `SLIAFlow` module was
actually loaded from and fails if that path is not the one the selected target
requires. This guard exists because `build\SLIAFlow\SlicerWithSLIAFlow.exe`
carries its own built-in copy of the scripted module, and that copy shadows
`--additional-module-paths`. Without the guard, a stale build produced a green
run that said nothing about the working tree.

The default target is deliberately headless. Layout-manager and renderer tests
report explicit skips there. Run the maintained headful target to execute those
branches in a real Slicer window:

```powershell
.\scripts\development\run-slicer-tests.ps1 -Headful
```

The headful run must report the layout lifecycle, layout restore, waiting
annotation, and simulated-banner tests as passed rather than skipped. It is also
the automated precursor to visual manual verification; it does not replace the
human legibility check.

### Selected tests

While working on one area, run only its tests:

```powershell
.\scripts\development\run-slicer-tests.ps1 -Test receivedCube,Connections
```

`-Test` runs the `SLIAFlowTest` methods whose names contain any of the
comma-separated fragments, case-sensitively, in the order of a full run. It
works with `-Headful` and `-Target Build`.

- A fragment that matches no test fails the run before any test runs and names
  that fragment, so a typo never gives a green run of fewer tests.
- A partial run prints `Partial run: N of M SLIAFlowTest tests matching ...`
  before its first test and as the last line of the output. A partial run is
  never evidence that the suite passes.

### Live output and the timeout

The runner prints Slicer's output as it is written. Before each test body runs,
`Started: <test id>` appears on its own line. unittest's own `test_x ... ok`
line is completed only once the test has finished.

`-TimeoutSeconds` (default 900) bounds a run, including the wait for Slicer to
exit after its output has closed. When it expires, the runner prints
`TIMEOUT after <s> s. Last test started: <test id>`, stops Slicer and every
process Slicer started, such as the stand-in for IUMA's app, and exits 1.

The same stop runs whenever the run ends: on a timeout, on Ctrl+C, and after
Slicer exits, so a process Slicer left running is stopped and named in a
`Stopped N processes this run started: ...` line. The runner warns if any of
them is still running afterwards.

It never stops a process that the run did not start. Every 2 seconds it lists
the processes descended from Slicer and holds each one open, so Windows cannot
give that process ID to another process while the run refers to it. A process
counts as a child only if it was created no earlier than its listed parent, and
its start time is checked again when it is opened.

### Which runs are needed when

Decided by the project owner on 2026-10-07 (`SLIA-038`). Changed on 2026-12-17
(`SLIA-043`, decision 7 of 2026-11-09): both full runs are now required for any
change under `extensions/SLIAFlow/`, not only for one that touches the layout,
the panels or rendering. The headless run skips the tests that need a window, so
the old rule relied on judging in advance that a change could not affect them.

| When | Run |
| --- | --- |
| While implementing | Headless, with `-Test` as wanted |
| Before reporting a task implemented | The full headless run **and** the full `-Headful` run, whenever the task changes any file under `extensions/SLIAFlow/` |
| Before manual verification | Rebuild with `build-sliaflow.ps1`, then `-Target Build -Headful` |
| Before every push | `run-fast-checks.ps1` (the hook runs it) |

### Automated tests against the compiled extension

```powershell
.\scripts\development\run-slicer-tests.ps1 -Target Build
```

Uses `build\SLIAFlow\SlicerWithSLIAFlow.exe` and asserts that the module was
loaded from `build\SLIAFlow`. Use this to check a build, not to check an edit.

CTest covers the same compiled copy. Reconfigure the standalone extension build
first, then list and run:

```powershell
ctest --test-dir "C:\stratum\build\SLIAFlow" -C Release -N
ctest --test-dir "C:\stratum\build\SLIAFlow" -C Release -R "^py_SLIAFlow$" --output-on-failure
```

The listing includes `py_nomainwindow_qSlicerSLIAFlowModuleGenericTest`, the
generic Slicer module test, and `py_SLIAFlow`, the `SLIAFlowTest` methods. CTest
is registered against the standalone SLIAFlow extension build under
`build\SLIAFlow`, not against the upstream Slicer SuperBuild under `apps\SR`.

### Interactive development

1. Edit code under `extensions/SLIAFlow/`.
2. Open the Slicer executable configured in `config/local.json`.
3. Enable Developer Mode.
4. Open the SLIAFlow module. `Reload` and `Reload and Test` run `SLIAFlow.py`
   again, but `SLIAFlowLib` stays as first imported: restart Slicer to see a
   change there, or use `run-slicer-tests.ps1`, which starts a new Slicer.
5. Fix errors and repeat.

Rebuild Slicer only when C++, CMake, generated wrapping, or dependency changes
require it.

### Refreshing the launcher

Run this whenever you want `build\SLIAFlow\SlicerWithSLIAFlow.exe` to show
your edits: before a demonstration, before manual verification, and before
`run-slicer-tests.ps1 -Target Build`.

1. Edit and test against the working tree as above.
2. Run `.\scripts\development\build-sliaflow.ps1` from the repository root.
3. Read the `Verify` section; every module file must be listed as `ok`.
4. On `not deployed`, add that file to `MODULE_PYTHON_SCRIPTS` or
   `MODULE_PYTHON_RESOURCES` in the module `CMakeLists.txt` and run it again.
5. Start the launcher, or pass `-Launch` to have the script start it.

Add `-Configure` only after changing the Slicer build named in
`config/local.json`; adding, renaming, or deleting module files does not need it.
After deleting `build\SLIAFlow`, run the configure command in the appendix of
`README_SLIAFlow_Build.md` first: the script does not know where
SlicerOpenIGTLink is, and would build without it and still exit 0. The script rebuilds the deployed copy from scratch on every
run and then compares both trees by SHA-256, so a green run is evidence that
the launcher runs the files you just edited.

## What to test first

When the module gains behaviour beyond presentation, prioritise:

1. Logic functions.
2. Data validation.
3. Coordinate conversions.
4. Input and output behaviour.
5. Error handling.

Test GUI wiring only where the task's acceptance criteria are themselves about
the UI, which is currently the case.

## Test data

Use in-memory placeholder fixtures, public Slicer sample data, anonymised data,
mock results, or explicitly approved public medical data. Basic tests must never require private
patient data. `.ai/policies/medical-data-policy.md` is authoritative.
