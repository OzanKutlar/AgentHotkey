"""One deadline and cancellation event for an entire desktop turn."""
from __future__ import annotations

import contextvars
import subprocess
import threading
import time
from dataclasses import dataclass, field


class Stopped(RuntimeError):
    pass


@dataclass
class Budget:
    request_id: str
    deadline: float
    cancelled: threading.Event = field(default_factory=threading.Event)
    remaining_steps: int = 16

    def check(self):
        if self.cancelled.is_set():
            raise Stopped("cancelled")
        if time.monotonic() >= self.deadline:
            raise Stopped("timeout")


current = contextvars.ContextVar("budget", default=None)


def check():
    budget = current.get()
    if budget:
        budget.check()


def pause(seconds):
    budget = current.get()
    if budget:
        budget.cancelled.wait(max(0, min(seconds, budget.deadline - time.monotonic())))
        check()
    else:
        time.sleep(seconds)


def run_helper(cmd, *, timeout, capture_output=True, **kwargs):
    check()
    end = time.monotonic() + timeout
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kwargs) as proc:
        try:
            for _ in range(int(timeout * 25) + 10):
                check()
                left = end - time.monotonic()
                if left <= 0:
                    break
                try:
                    out, err = proc.communicate(timeout=min(0.08, left))
                except subprocess.TimeoutExpired:
                    continue
                check()
                return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
            raise subprocess.TimeoutExpired(cmd, timeout)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.communicate()
