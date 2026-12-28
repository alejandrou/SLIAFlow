"""Measure the LiveView relay with frames of a real size, on 127.0.0.1 and free ports (SLIA-058).

A sender in a process of its own sends plain colour frames as fast as it is asked;
the relay, as its own process, passes them to two viewers in this one, the second
of which can be made slow. The frames are placeholder arrays that stand for no
imagery. Exits 1 if a viewer got no frame, a frame that is not the sender's, or
frames out of order.

    ..\\..\\.venv\\Scripts\\python.exe measure_live_relay.py --size 4096 3000 --rate 10
"""

from __future__ import annotations

import argparse
import itertools
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy

from stratum_processing.live_view import LiveClient, readFrame
from stratum_processing.shared import contract, igtl_transport

ROOT = Path(__file__).resolve().parent


def freePort() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def sendFrames(port: int, size, rate: float) -> None:
    """Frame n is all n modulo 256. Newest due frame only, as a camera does."""
    samples, lines = size
    message = bytearray(igtl_transport.buildImageMessage(
        numpy.zeros((1, lines, samples, 3), numpy.uint8), "LiveView",
        contract.liveViewMetadata("placeholder frames")).pack())
    # The CRC is left as it was: neither the relay nor the reader here checks it.
    start = message.index(bytes(4096))
    pixels = numpy.frombuffer(message, numpy.uint8)[start:start + samples * lines * 3 - 64]
    with socket.create_server(("127.0.0.1", port)) as server:
        connection, _address = server.accept()
        count, due = 0, time.monotonic()
        while True:
            count += 1
            pixels[:] = count % 256
            connection.sendall(message)
            due = max(due + 1.0 / rate, time.monotonic())
            time.sleep(max(0.0, due - time.monotonic()))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--size", type=int, nargs=2, default=(4096, 3000), metavar=("W", "H"))
    parser.add_argument("--rate", type=float, default=10.0, help="frames sent per second")
    parser.add_argument("--seconds", type=float, default=10.0)
    parser.add_argument("--slow", type=float, default=0.0,
                        help="seconds the second viewer waits after each frame")
    parser.add_argument("--send", type=int, default=None, help=argparse.SUPPRESS)
    arguments = parser.parse_args()
    if arguments.send is not None:
        sendFrames(arguments.send, arguments.size, arguments.rate)
        return 0
    app, slicer, window = freePort(), freePort(), freePort()
    seen: list = [[], []]
    first = threading.Event()

    def viewer(index: int, wait: float):
        def onImage(message, _begun) -> None:
            pixels = readFrame(message).pixels
            seen[index].append((time.monotonic(), int(pixels[1000, 1000, 0]), pixels.shape))
            first.set()
            time.sleep(wait)
        return onImage

    processes = [subprocess.Popen([sys.executable, *command], cwd=ROOT) for command in (
        [__file__, "--send", str(app), "--size", *map(str, arguments.size),
         "--rate", str(arguments.rate)],
        ["-m", "stratum_processing.live_relay", "--app-port", str(app), "--slicer-port",
         str(slicer), "--window-port", str(window), "--duration", str(arguments.seconds + 15)])]
    clients = [LiveClient("127.0.0.1", port, onImage=viewer(index, wait), retrySec=0.1,
                          onState=lambda *state: None)
               for index, (port, wait) in enumerate(((slicer, 0.0), (window, arguments.slow)))]
    try:
        for client in clients:
            client.start()
        first.wait(20)
        time.sleep(arguments.seconds)
    finally:
        for client in clients:
            client.stop()
        for process in processes:
            process.kill()
            process.wait()
    good = True
    for name, frames in zip(("viewer 1", "viewer 2"), seen, strict=True):
        steps = [(after[1] - before[1]) % 256 for before, after in itertools.pairwise(frames)]
        gaps = [after[0] - before[0] for before, after in itertools.pairwise(frames)]
        whole = all(shape == (arguments.size[1], arguments.size[0], 3)
                    for _time, _value, shape in frames)
        # A step of 0 or a large one is a frame sent twice or out of order.
        ordered = all(0 < step < 200 for step in steps)
        good = good and bool(gaps) and whole and ordered
        rate = len(gaps) / sum(gaps) if gaps else 0.0
        print(f"{name}: {len(frames)} frames, {rate:.1f}/s, longest gap "
              f"{max(gaps, default=0):.2f} s, {sum(steps) - len(steps)} skipped, "
              f"whole {whole}, in order {ordered}")
    return 0 if good else 1


if __name__ == "__main__":
    raise SystemExit(main())
