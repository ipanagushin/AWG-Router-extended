"""One private pipe per check type and server network namespace."""
import json
import os
import selectors
import subprocess
import threading
import time

from .. import system
from .diag import PROBE


class ProbeWorker:
    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.key = None
        self.closed = False

    def _stop(self):
        child, self.process = self.process, None
        if child is not None:
            child.kill()
            child.wait()
            child.stdin.close()
            child.stdout.close()

    def close(self):
        self.closed = True
        # Unblock an in-progress read before waiting for its lock on shutdown.
        child = self.process
        if child is not None:
            child.kill()
        with self.lock:
            self._stop()

    def request(self, target, request, timeout):
        with self.lock:
            if self.closed:
                raise OSError("probe worker stopped")
            try:
                if self.key != target.key or self.process is None or self.process.poll() is not None:
                    self._stop()
                    self.process = subprocess.Popen(
                        ["nsenter", "-t", str(target.pid), "-n", "--", "python3", "-IS", PROBE, "0", "--worker"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
                    self.key = target.key
                child = self.process
                # One short atomic write. Only one request can be outstanding.
                data = (json.dumps(request) + "\n").encode()
                if len(data) > 4096 or child.stdin.write(data) != len(data):
                    raise OSError("invalid probe request")
                deadline = time.monotonic() + timeout
                result = bytearray()
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    while not result.endswith(b"\n"):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise TimeoutError("probe timeout")
                        block = os.read(child.stdout.fileno(), 16384)
                        if not block or len(result) + len(block) > 65536:
                            raise OSError("invalid probe response")
                        result.extend(block)
                return json.loads(result)
            except (OSError, ValueError):
                self._stop()
                raise


def persistent(target):
    return type(target) in (system.HostTarget, system.ContainerTarget)
