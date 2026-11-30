"""Bounded GUI event-loop waiting for asynchronous tests."""

from time import monotonic

from PySide6.QtTest import QTest


def wait_for(predicate, timeout_ms=5000):
    deadline = monotonic() + timeout_ms / 1000
    while not predicate():
        if monotonic() >= deadline:
            return False
        QTest.qWait(10)
    return True
