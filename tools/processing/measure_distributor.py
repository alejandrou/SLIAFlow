"""Measure the distributor at full size on a recorded capture (SLIA-047 requirement 5).

For one capture of input/, sends its cube with the stand-in for IUMA's app and
reports, for a direct connection and through the distributor:

- the time from the stand-in's first band to the cube complete at each
  consumer. The consumer standing for Slicer is `HsCubeReader`, the reader
  Slicer uses; UC1 and UC2 are clients that check each band's CRC and keep
  only its hash. Each consumer is a process of its own, as Slicer, UC1 and UC2
  are, so that one consumer's work does not slow another's;
- that every consumer received the file's cube byte for byte, and through the
  distributor one capture ID for all three;
- the distributor's peak memory, as it prints it when it stops.

`--slow-consumer` makes UC2 a client that connects and reads nothing while
`--cubes` cubes are sent, and checks that Slicer and UC1 receive every one.
With `--cubes` above 1 the stand-in sends its cubes back to back, so that a
cube arrives while the one before it is still being sent.

The stand-in sends each cube once (`--cube-count`): a cube it was cut off
during is not sent again (SLIA-047 review). The script exits 1, after printing
what it measured, unless every cube went out whole on the one upstream
connection, nothing was dropped on the way, every consumer that should read
received the expected number of cubes, each equal to the file, under the
capture IDs Slicer received, one per cube, and every process ended on its own
within its time with exit code 0.

Run from tools/processing with the repository .venv:

    ..\\..\\.venv\\Scripts\\python.exe measure_distributor.py S-N-002-01
    ..\\..\\.venv\\Scripts\\python.exe measure_distributor.py S-N-002-01 --raw

The cubes are read, never written. Prototype software; the times are of this
laptop on the day of the run.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy

from stratum_processing.shared import REPOSITORY_ROOT, receivedCube

SIMULATORS_ROOT = REPOSITORY_ROOT / "tools" / "simulators"
PROCESSING_ROOT = REPOSITORY_ROOT / "tools" / "processing"
WAIT_SEC = 900.0
# Once the stand-in has sent every cube it was asked for, the consumers have
# this long to finish: a cube cut off upstream is never sent again.
SETTLE_SEC = 60.0
STAND_IN_DONE_LINE = "sending no more"


def cubeFiles(capture: str, raw: bool) -> tuple:
    folder = REPOSITORY_ROOT / "input" / capture / capture
    header = folder / ("raw_data.hdr" if raw else "LCTF_Calibrated_Cube_Single.hdr")
    data = header.with_suffix(".raw" if raw else ".dat")
    if not header.is_file() or not data.is_file():
        raise SystemExit(f"ERROR: {header} or its data file is missing.")
    return header, data


def readHeader(header: Path) -> tuple:
    values = {}
    for line in header.read_text(encoding="ascii", errors="replace").splitlines():
        if "=" in line and "{" not in line:
            key, value = line.split("=", 1)
            values[key.strip().lower()] = value.strip()
    dtype = {"4": numpy.dtype("<f4"), "12": numpy.dtype("<u2")}[values["data type"]]
    return int(values["bands"]), int(values["lines"]), int(values["samples"]), dtype


def bandDigest(values: numpy.ndarray) -> str:
    """SHA-256 of one band's pixels, little endian."""
    little = values.dtype.newbyteorder("<")
    return hashlib.sha256(numpy.ascontiguousarray(values, dtype=little).tobytes()).hexdigest()


def fileDigests(capture: str, raw: bool) -> list:
    """Each band's digest, read through a map so the cube is not held."""
    header, data = cubeFiles(capture, raw)
    bands, lines, samples, dtype = readHeader(header)
    mapped = numpy.memmap(data, dtype=dtype, mode="r", shape=(bands, lines, samples))
    try:
        return [bandDigest(band) for band in mapped]
    finally:
        del mapped


# ----------------------------------------------------------------------
# A consumer, run as a process of its own: `--consume PORT`
# ----------------------------------------------------------------------


def consumeWithReader(port: int, cubes: int, digests: list) -> int:
    """Slicer's reader: one line per complete cube, `CUBE <time> <capture ID> <equal>`.

    Exits 1 unless `cubes` cubes, each equal to the file, arrived in time.
    """
    reader = receivedCube.HsCubeReader("127.0.0.1", port)
    reader.start()
    received = 0
    allEqual = True
    deadline = time.monotonic() + WAIT_SEC
    try:
        while received < cubes and time.monotonic() < deadline:
            update = reader.poll()
            if update.completed is not None:
                moment = time.time()
                cube = update.completed
                equal = all(bandDigest(cube.values[index]) == digest
                            for index, digest in enumerate(digests))
                print(f"CUBE {moment:.3f} {cube.captureId} {equal}", flush=True)
                received += 1
                allEqual = allEqual and equal
                del cube
            for dropped in update.dropped:
                print(f"DROPPED {dropped.detail}", flush=True)
            for message in update.messages:
                if message.refusal is not None:
                    print(f"REFUSED {message.refusal}", flush=True)
            del update
            time.sleep(0.02)
    finally:
        reader.stop()
    return 0 if received == cubes and allEqual else 1


def _receive(stream: socket.socket, size: int) -> bytearray:
    data = bytearray(size)
    view = memoryview(data)
    received = 0
    while received < size:
        count = stream.recv_into(view[received:])
        if count == 0:
            raise ConnectionError("closed")
        received += count
    return data


def consumeWithHashes(port: int, cubes: int, digests: list) -> int:
    """A worker's stand-in: checks each band's CRC, keeps its hash; one line per cube.

    Exits 1 unless `cubes` cubes, each equal to the file, arrived before it was cut.
    """
    stream = socket.create_connection(("127.0.0.1", port), timeout=WAIT_SEC)
    current: list = []
    received = 0
    allEqual = True
    try:
        while received < cubes:
            header = receivedCube.parseHeader(_receive(stream, receivedCube.HEADER_SIZE))
            body = _receive(stream, header.bodySize)
            if header.messageType != "IMAGE":
                continue
            band = receivedCube.parseBandMessage(header, body)
            if band.offset == 0:
                current = []
            current.append((band.metadata.get("SLIAFlow.CaptureId"), bandDigest(band.pixels)))
            if len(current) == band.bands:
                equal = [digest for _id, digest in current] == digests
                print(f"CUBE {time.time():.3f} {current[0][0]} {equal}", flush=True)
                received += 1
                allEqual = allEqual and equal
                current = []
    except (OSError, ConnectionError) as error:
        print(f"LEFT {error}", flush=True)
    finally:
        stream.close()
    return 0 if received == cubes and allEqual else 1


def consumeNothing(port: int) -> None:
    """A consumer that connects and never reads, until it is stopped."""
    stream = socket.create_connection(("127.0.0.1", port), timeout=WAIT_SEC)
    print("CONNECTED", flush=True)
    time.sleep(WAIT_SEC)
    stream.close()


# ----------------------------------------------------------------------
# The measurement
# ----------------------------------------------------------------------


class Process:
    """A .venv Python process whose lines are timed, by the wall clock, as they are printed."""

    def __init__(self, arguments: list, folder: Path) -> None:
        self.lines: list = []
        self.process = subprocess.Popen(
            [sys.executable, *arguments], cwd=folder, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, env=dict(os.environ, PYTHONUNBUFFERED="1"),
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
        self._reader = threading.Thread(target=self._read, daemon=True)
        self._reader.start()

    def _read(self) -> None:
        for line in self.process.stdout:
            self.lines.append((time.time(), line.rstrip("\n")))

    def waitForLine(self, fragment: str, timeoutSec: float = WAIT_SEC) -> float:
        deadline = time.monotonic() + timeoutSec
        while time.monotonic() < deadline:
            for moment, line in list(self.lines):
                if fragment in line:
                    return moment
            if self.process.poll() is not None:
                break
            time.sleep(0.01)
        raise SystemExit("ERROR: no line with " + repr(fragment) + ":\n"
                         + "\n".join(line for _moment, line in self.lines))

    def cubes(self) -> list:
        """(time, capture ID, equal) of each `CUBE` line."""
        found = []
        for _moment, line in self.lines:
            if line.startswith("CUBE "):
                _word, moment, captureId, equal = line.split()
                found.append((float(moment), captureId, equal == "True"))
        return found

    def wait(self, timeoutSec: float = WAIT_SEC) -> int | None:
        """The exit code, or None for a process that had to be killed."""
        try:
            code = self.process.wait(timeout=timeoutSec)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            code = None
        self._reader.join(timeout=5)
        return code

    def interrupt(self) -> int | None:
        """Ctrl+Break, which the stand-in and the distributor take as Ctrl+C; the exit code."""
        if self.process.poll() is None:
            os.kill(self.process.pid, signal.CTRL_BREAK_EVENT)
        return self.wait(60)


def freeBasePort(avoid=()) -> int:
    """A port P with P, P + 1 and P + 2 free now, and none of them in `avoid`."""
    while True:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            base = probe.getsockname()[1]
        if base + 2 > 65535 or {base, base + 1, base + 2} & set(avoid):
            continue
        probes = [socket.socket() for _ in range(3)]
        try:
            for offset, probe in enumerate(probes):
                probe.bind(("127.0.0.1", base + offset))
            return base
        except OSError:
            continue
        finally:
            for probe in probes:
                probe.close()


def consumer(arguments, port: int, kind: str, cubes: int) -> Process:
    options = ["measure_distributor.py", arguments.capture, "--consume", str(port),
               "--kind", kind, "--cubes", str(cubes)]
    if arguments.raw:
        options.append("--raw")
    return Process(options, PROCESSING_ROOT)


def standIn(header: Path, basePort: int, cubes: int) -> Process:
    """The stand-in, sending `cubes` cubes back to back, each once, and then none."""
    return Process(["-m", "stratum_sim.iuma_app_standin", "--cube", str(header), "--base-port",
                    str(basePort), "--frame-rate", "1", "--cube-interval", "0",
                    "--cube-count", str(cubes)],
                   SIMULATORS_ROOT)


def waitForConsumers(processes: dict, sender: Process) -> list:
    """Wait for each consumer to end; what failed.

    A consumer still waiting `SETTLE_SEC` after the stand-in sent its last
    cube waits for a cube that will not come: it is stopped, and fails.
    """
    deadline = time.monotonic() + WAIT_SEC
    sawLastCube = False
    failures = []
    while any(process.process.poll() is None for process in processes.values()):
        if sender.process.poll() is not None:
            failures.append("The stand-in exited before the consumers finished")
            break
        now = time.monotonic()
        if not sawLastCube and any(STAND_IN_DONE_LINE in line for _moment, line in sender.lines):
            sawLastCube = True
            deadline = min(deadline, now + SETTLE_SEC)
        if now >= deadline:
            break
        time.sleep(0.1)
    for name, process in processes.items():
        failures += exitFailure(name, process.wait(0))
    return failures


def exitFailure(name: str, code: int | None) -> list:
    if code is None:
        return [f"{name} did not end within its time and was stopped"]
    return [] if code == 0 else [f"{name} exited with code {code}"]


def sentWhole(sender: Process | None, cubes: int, bands: int) -> list:
    """What failed in the stand-in's sending: each of `cubes` cubes must have gone out whole."""
    sent = [line.split("HsCube: ", 1)[1] for _moment, line in
            (sender.lines if sender is not None else ()) if "HsCube: sent" in line]
    whole = f"sent {bands} of {bands} bands."
    failures = []
    if len(sent) != cubes:
        failures.append(f"the stand-in began {len(sent)} cube(s), not {cubes}")
    cut = [line for line in sent if line != whole]
    if cut:
        failures.append(f"the stand-in was cut off during {len(cut)} cube(s): "
                        + "; ".join(cut))
    return failures


def interruptions(name: str, process: Process, words: tuple) -> list:
    """A failure for each line of `process` that has one of `words`."""
    return [f"{name}: {line.strip()}" for _moment, line in process.lines
            if any(word in line for word in words)]


def measureDirect(arguments, header: Path) -> list:
    """The direct measurement; returns what failed."""
    basePort = freeBasePort()
    sender = standIn(header, basePort, 1)
    reader = None
    failures = []
    try:
        sender.waitForLine("ready.")
        reader = consumer(arguments, basePort + 2, "reader", 1)
        first = sender.waitForLine("sending cube")
        failures += waitForConsumers({"The reader": reader}, sender)
    finally:
        failures += exitFailure("The stand-in", sender.interrupt())
        if reader is not None and reader.process.poll() is None:
            reader.wait(5)
    received = reader.cubes()
    if len(received) != 1:
        failures.append(f"the reader received {len(received)} cubes, not 1")
    failures += sentWhole(sender, 1, readHeader(header)[0])
    failures += interruptions("the reader", reader, ("DROPPED", "REFUSED"))
    for moment, _captureId, equal in received:
        print(f"Direct: complete at the reader {moment - first:.2f} s after the first band; "
              f"equal to the file: {equal}.")
        if not equal:
            failures.append("the cube at the reader is not equal to the file")
    return failures


def measureDistributor(arguments, header: Path) -> list:
    """The measurement through the distributor; returns what failed."""
    basePort = freeBasePort()
    consumerPort = freeBasePort(avoid=range(basePort, basePort + 3))
    cubes = arguments.cubes
    options = ["--app-port", str(basePort + 2), "--slicer-port", str(consumerPort),
               "--uc1-port", str(consumerPort + 1), "--uc2-port", str(consumerPort + 2)]
    if arguments.byte_budget_mb is not None:
        options += ["--byte-budget-mb", str(arguments.byte_budget_mb)]
    distributor = Process(["-m", "stratum_processing.distributor", *options], PROCESSING_ROOT)
    consumers = {}
    sender = None
    failures = []
    try:
        distributor.waitForLine("ready.")
        consumers = {
            "Slicer": consumer(arguments, consumerPort, "reader", cubes),
            "UC1": consumer(arguments, consumerPort + 1, "hashes", cubes),
            "UC2": consumer(arguments, consumerPort + 2,
                            "nothing" if arguments.slow_consumer else "hashes", cubes),
        }
        # Every consumer is connected before the first band is sent.
        for name, process in consumers.items():
            process.waitForLine("CONNECTED" if name == "UC2" and arguments.slow_consumer
                                else "READY")
        time.sleep(2.0)
        sender = standIn(header, basePort, cubes)
        sender.waitForLine("ready.")
        first = sender.waitForLine("sending cube")
        reading = [name for name in consumers
                   if not (name == "UC2" and arguments.slow_consumer)]
        failures += waitForConsumers({name: consumers[name] for name in reading}, sender)
    finally:
        if sender is not None:
            failures += exitFailure("The stand-in", sender.interrupt())
        for name, process in consumers.items():
            if process.process.poll() is None:
                process.interrupt() if name == "UC2" else process.wait(5)
        failures += exitFailure("The distributor", distributor.interrupt())
    slicerIds = [captureId for _moment, captureId, _equal in consumers["Slicer"].cubes()]
    print(f"Through the distributor, {cubes} cube(s) sent:")
    for name, process in consumers.items():
        received = process.cubes()
        ids = [captureId for _m, captureId, _e in received]
        allEqual = all(equal for _m, _c, equal in received)
        line = (f"  {name}: {len(received)} cube(s), all equal to the file: {allEqual}, "
                f"capture IDs as Slicer's: {ids == slicerIds}")
        if received:
            line += f"; the first complete {received[0][0] - first:.2f} s after the first band"
        print(line + ".")
        if name in reading:
            if len(received) != cubes:
                failures.append(f"{name} received {len(received)} cubes, not {cubes}")
            if not allEqual:
                failures.append(f"a cube at {name} is not equal to the file")
            if ids != slicerIds:
                failures.append(f"{name}'s capture IDs are not Slicer's")
    if len(set(slicerIds)) != len(slicerIds):
        failures.append("Slicer received one capture ID for two cubes")
    print(f"  {len(set(slicerIds))} distinct capture ID(s) at Slicer.")
    if arguments.slow_consumer and not any(
            "UC2 disconnected: it read nothing" in line for _moment, line in distributor.lines):
        failures.append("the distributor did not cut UC2, which read nothing")
    # Upstream, each cube is sent once on one connection: a reconnection, a
    # refusal or a drop fails the run even if the cubes arrived (SLIA-047 review).
    connections = sum("Connected to the app" in line for _moment, line in distributor.lines)
    if connections != 1:
        failures.append(f"the distributor connected to the app {connections} times, not once")
    failures += interruptions("the distributor", distributor, ("Dropped", "Refused", "Skipping"))
    failures += sentWhole(sender, cubes, readHeader(header)[0])
    failures += interruptions("Slicer's reader", consumers["Slicer"], ("DROPPED", "REFUSED"))
    for _moment, line in distributor.lines:
        if any(word in line for word in ("Peak memory", "did not get", "Skipping",
                                         "Dropped", "Sent capture", "Cube complete",
                                         "disconnected", "Connected to the app")):
            print("  " + line)
    # What the stand-in sent, cube by cube: a cube it began again for a new
    # client shows here as one it sent only in part. Repeats are counted.
    sent = [line for _moment, line in (sender.lines if sender is not None else ())
            if "HsCube: sent" in line]
    while sent:
        count = next((index for index, line in enumerate(sent) if line != sent[0]), len(sent))
        print(f"  {sent[0]}" + (f" ({count} times)" if count > 1 else ""))
        sent = sent[count:]
    return failures


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("capture", help="a capture of input/, for example S-N-002-01")
    parser.add_argument("--raw", action="store_true", help="send its raw cube, raw_data")
    parser.add_argument("--cubes", type=int, default=1, help="cubes sent through the distributor")
    parser.add_argument("--slow-consumer", action="store_true",
                        help="UC2 connects and reads nothing")
    parser.add_argument("--no-direct", action="store_true", help="skip the direct connection")
    parser.add_argument("--byte-budget-mb", type=float, default=None)
    # A consumer process this script starts.
    parser.add_argument("--consume", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--kind", choices=("reader", "hashes", "nothing"), help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    if arguments.consume is not None:
        if arguments.kind == "nothing":
            consumeNothing(arguments.consume)
            return 0
        digests = fileDigests(arguments.capture, arguments.raw)
        consume = consumeWithReader if arguments.kind == "reader" else consumeWithHashes
        print("READY", flush=True)
        return consume(arguments.consume, arguments.cubes, digests)
    header, data = cubeFiles(arguments.capture, arguments.raw)
    bands, lines, samples, dtype = readHeader(header)
    print(f"{arguments.capture}, {header.name}: {samples} x {lines} x {bands} {dtype.name}, "
          f"{data.stat().st_size / 1024**2:.0f} MB.")
    failures = []
    if not arguments.no_direct:
        failures += measureDirect(arguments, header)
    failures += measureDistributor(arguments, header)
    for failure in failures:
        print(f"FAILED: {failure.rstrip('.')}.")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
