"""Start an algorithm's program without Qt: the processing side's `OwnedProcess`.

Inside Slicer, `SLIAFlowUc1Run.OwnedProcess` starts UC1 and UC2 with Qt's
`QProcess`. The processes of ADR-0008 have no Qt, so this class starts the
program with `subprocess` and keeps the same contract, which is what `Uc2Run`
relies on (SLIA-048):

- it is built as `OwnedProcess(onFinished, processFactory=..., timeoutSec=...,
  logLabel=...)` and has `start(program, arguments, workingDirectory,
  environment=None)`, `kill()` and `running`;
- it also has `processId`, the program's process ID once started, which
  `Uc2Run` records in the build lock;
- `onFinished` is called once, with a `ProcessOutcome`, when the program
  exits, fails to start or times out, on a thread of its own; `kill` ends the
  program without calling it, and returns once the program has ended.

No shell is used. The program's output is read whole, for the error lines its
caller looks for, and each line is reported after the program's name.
"""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path

from .shared import uc1Run

ProcessOutcome = uc1Run.ProcessOutcome
# How long `kill` waits for a killed program to end.
KILL_WAIT_SEC = 5.0
# Windows reports a crash as an NTSTATUS error code, 0xC0000000 and above.
_CRASH_EXIT_CODE = 0xC0000000


def _crashed(returnCode: int) -> bool:
    return returnCode < 0 or returnCode >= _CRASH_EXIT_CODE


class PopenProcess:
    """One child program that this object starts, times out and always ends."""

    def __init__(self, onFinished, *, processFactory=None, timeoutSec=60.0, logLabel="uc2",
                 report=None) -> None:
        self._onFinished = onFinished
        self._timeoutSec = float(timeoutSec)
        self._logLabel = logLabel
        self._report = report or (lambda line: print(line, flush=True))
        self._lock = threading.Lock()
        self._popen: subprocess.Popen | None = None
        self._waiter: threading.Thread | None = None
        self._killed = False
        self._programName = logLabel

    @property
    def running(self) -> bool:
        return self._waiter is not None and self._waiter.is_alive()

    @property
    def processId(self) -> int | None:
        """The program's process ID once started, or None."""
        return self._popen.pid if self._popen is not None else None

    def start(self, program: str, arguments, workingDirectory: str, environment=None) -> None:
        """Start `program`; `environment` holds variables set on top of this process's own."""
        if self._waiter is not None:
            raise RuntimeError("This process is already running.")
        env = None
        if environment:
            env = dict(os.environ)
            env.update(environment)
        self._programName = Path(program).name
        self._report(f"Starting {program} {' '.join(arguments)} in {workingDirectory}")
        try:
            self._popen = subprocess.Popen(
                [program, *arguments], cwd=workingDirectory, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            self._report(f"{program} could not be started: {error}")
            self._popen = None
        self._waiter = threading.Thread(target=self._wait, name=f"{self._logLabel} process",
                                        daemon=True)
        self._waiter.start()

    def kill(self) -> None:
        """End the program without reporting it, and wait for it. Idempotent."""
        with self._lock:
            self._killed = True
            popen = self._popen
        if popen is not None and popen.poll() is None:
            try:
                popen.kill()
            except OSError:
                pass
        waiter = self._waiter
        if waiter is not None and waiter is not threading.current_thread():
            waiter.join(KILL_WAIT_SEC)

    def _logged(self, raw: bytes, stream: str) -> str:
        """Report each line the program wrote, after its name, and return the text."""
        text = raw.decode("utf-8", "replace") if raw else ""
        for line in text.splitlines():
            if line.strip():
                self._report(f"{self._programName}{stream}: {line.rstrip()}")
        return text

    def _wait(self) -> None:
        popen = self._popen
        if popen is None:
            outcome = ProcessOutcome(None, False, False, True, "", "")
        else:
            timedOut = False
            try:
                stdout, stderr = popen.communicate(timeout=self._timeoutSec)
            except subprocess.TimeoutExpired:
                timedOut = True
                popen.kill()
                stdout, stderr = popen.communicate()
            code = popen.returncode
            stdoutText = self._logged(stdout, "")
            stderrText = self._logged(stderr, " (stderr)")
            crashed = not timedOut and _crashed(code)
            outcome = ProcessOutcome(None if (timedOut or crashed) else code, crashed, timedOut,
                                     False, stdoutText, stderrText)
        with self._lock:
            if self._killed:
                return
        self._onFinished(outcome)
