"""Decides locked / unlocked from the recent phase-detector outputs.

A bang-bang detector keeps answering +1/-1 even when locked, so "few errors" is not the test. What changes
at lock is that early and late answers BALANCE. Over the last `window` UIs:
    lock   when |sum| <= max_imbalance // 2  and  at least min_transitions non-zero answers
    unlock when |sum| >  max_imbalance                      (wider: hysteresis, so the flag doesn't flicker)
Hardware counterpart: lock flag in the telemetry interface (I4); RTL = a shift register (or up/down counter pair).
"""
import numpy as np

class LockDetector:
    def __init__(self, window: int = 64, max_imbalance: int = 16, min_transitions: int = 16):
        self.window = window                        # how many recent UIs are judged (default 64)
        self.max_imbalance = max_imbalance          # (unlock threadhold, half of it is the lock threshold) --> why?
        self.min_transitions = min_transitions # minimum number of transitions in the window before lock can be declared
        self.reset()

    def reset(self) -> None:
        self._buf = np.zeros(self.window, dtype=np.int64) # ring buffer with size of window where the oldest value is the one that gets overwritten
        self._idx = 0       
        self._filled = 0  # How many values have been written
        self._sum = 0     # Running total 
        self._nonzero = 0 # Running total
        self.locked = False

    def update(self, error: int) -> bool:
        old = int(self._buf[self._idx]) # the value falling out of the window

        self._sum += error - old # accumulate the results (+1, -1, 0), add new value 'error' and drop old value 'old'
        self._nonzero += (error != 0) - (old != 0)
        self._buf[self._idx] = error
        self._idx = (self._idx + 1) % self.window
        self._filled = min(self._filled + 1, self.window)

        if self._filled < self.window:
            return False
        if self.locked:
            self.locked = abs(self._sum) <= self.max_imbalance
        else:
            self.locked = (abs(self._sum) <= self.max_imbalance // 2 and self._nonzero >= self.min_transitions)

        return self.locked

