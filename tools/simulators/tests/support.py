"""Shared helpers for the simulator tests."""

from __future__ import annotations

import itertools
import os
import random
import socket
import subprocess
import sys
from pathlib import Path

from stratum_sim import igtl_transport

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SIMULATORS_ROOT = Path(__file__).resolve().parents[1]

# Starts on ports chosen by `freeBasePort()`, the first included (SLIA-056).
START_ATTEMPTS = 3

# What the transport says when another socket listens on the port
# (`igtl_transport.portInUseMessage`); a reserved port is refused otherwise.
PORT_TAKEN_TEXT = "already being served"

# Where `freeBasePort` looks: below 49152, from which Windows hands out ports to
# any program that asks for a free one, and above the ports SLIAFlow uses. A random
# start keeps two test runs apart; no port is offered twice in one run.
_TEST_PORTS = range(20000, 49000, 3)
_firstTestPort = random.randrange(len(_TEST_PORTS))
_testPorts = itertools.cycle((*_TEST_PORTS[_firstTestPort:], *_TEST_PORTS[:_firstTestPort]))


def pinnedRequirement(requirementsPath: Path, packageName: str) -> str:
    """Return one exact ``package==version`` pin from a requirements file."""
    prefix = f"{packageName.lower()}=="
    matches = [
        line.strip()
        for line in requirementsPath.read_text(encoding="utf-8").splitlines()
        if line.strip().lower().startswith(prefix)
    ]
    if len(matches) != 1:
        raise AssertionError(
            f"Expected exactly one {packageName!r} pin in {requirementsPath}, found {matches}."
        )
    return matches[0]


def freeBasePort() -> int:
    """A port P such that P, P + 1 and P + 2 are free at this moment.

    The ports are closed again before this returns, so another process can take
    one before the test opens it. Open them through `startOnFreePorts`.
    """
    for _attempt in range(500):
        base = next(_testPorts)
        held = []
        try:
            for offset in range(3):
                candidate = socket.socket()
                held.append(candidate)
                candidate.bind(("127.0.0.1", base + offset))
        except OSError:
            continue
        finally:
            for candidate in held:
                candidate.close()
        return base
    raise AssertionError("No three consecutive free local ports were found.")


def startOnFreePorts(start, *, choosePort=freeBasePort, report=None):
    """Return `start(port)` on ports from `choosePort`, choosing again when one was taken.

    Only a `PortRefusedError` saying the port is already served is retried, at
    most `START_ATTEMPTS` starts in all; each retry is reported, by default on
    stderr. Anything else `start` raises goes up after one start. Ports a test
    chose on purpose are opened directly, never through this.
    """
    if report is None:
        def report(line: str) -> None:
            print(line, file=sys.stderr, flush=True)

    refusals = []
    for attempt in range(1, START_ATTEMPTS + 1):
        port = choosePort()
        try:
            return start(port)
        except igtl_transport.PortRefusedError as refusal:
            if PORT_TAKEN_TEXT not in str(refusal):
                raise
            refusals.append(f"Start {attempt} on 127.0.0.1:{port}: {refusal}")
            if attempt < START_ATTEMPTS:
                report(f"The ports from 127.0.0.1:{port} were taken; starting again on new "
                       f"ports ({attempt + 1} of {START_ATTEMPTS}).\n{refusal}")
    raise AssertionError(
        f"A port was taken at each of {START_ATTEMPTS} starts on freshly chosen ports.\n"
        + "\n".join(refusals))


def startedStandInProcess(header: Path):
    """A start for `startOnFreePorts`: the stand-in run as a process on the base port.

    Returns (base port, completed run); a run that ended because one of its ports
    was taken raises `PortRefusedError` with its output.
    """
    def start(basePort: int):
        completed = runStandInProcess(header, basePort)
        # The stand-in returns 1 only when it could not open a port, and prints
        # the refusal on stdout (`iuma_app_standin.main`).
        if completed.returncode == 1 and PORT_TAKEN_TEXT in completed.stdout:
            raise igtl_transport.PortRefusedError(describeRun(completed))
        return basePort, completed
    return start


def runStandInProcess(header: Path, basePort: int, *extra: str) -> subprocess.CompletedProcess:
    """Run the stand-in as a process for one second on `basePort` and the two above."""
    return subprocess.run(
        [sys.executable, "-m", "stratum_sim.iuma_app_standin", "--cube", str(header),
         "--base-port", str(basePort), "--duration", "1", *extra],
        cwd=SIMULATORS_ROOT, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, PYTHONUNBUFFERED="1"),
    )


def describeRun(completed: subprocess.CompletedProcess) -> str:
    """What a failure of a process run needs to show: its exit code, stdout and stderr."""
    return (f"The process ended with exit code {completed.returncode}.\n"
            f"stdout:\n{completed.stdout.rstrip() or '(empty)'}\n"
            f"stderr:\n{completed.stderr.rstrip() or '(empty)'}")
