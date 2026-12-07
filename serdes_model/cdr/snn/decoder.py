"""Converts output spikes into a signed phase error.

In : spikes of the early group and the late group for one window.  Out: -1 / 0 / +1.
    y = gain * (late spikes - early spikes), then rounded and clipped to [-1, +1]
Clipping to +-1 keeps the loop gain identical to the Alexander detector, so any difference in the closed-loop
results comes from the decisions, not from a bigger step size. (Training scored the same clipped value.)
Hardware counterpart: decoder RTL (popcount difference + sign).
"""
import numpy as np


class PhaseDecoder:
    def __init__(self, window: int = 1, gain: float = 1.0):
        self.window, self.gain = window, gain

    def decode(self, early_spikes: int, late_spikes: int) -> int:
        y = self.gain * (float(late_spikes) - float(early_spikes))
        return int(np.clip(np.rint(y), -1, 1))
