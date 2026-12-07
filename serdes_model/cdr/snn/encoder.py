"""Converts one oversampled window into input spikes for the neuron array.

In : window [prev, s0, s1, ..., s(osr-1)] (osr+1 bits).  Out: osr input spikes, one per gap.
Encoding: gap j fires (1.0) when window[j] != window[j+1], i.e. a data edge fell between those two samples.
Rising vs falling is ignored. Gap names for osr=4: A = prev|s0, B = s0|s1, C = s1|s2, D = s2|s3.
Same equation as training/model.py encode() on the snn-testing branch.
Hardware counterpart: spike encoder RTL (osr XOR gates).
"""
import numpy as np


class SpikeEncoder:
    def __init__(self, osr: int = 4):
        self.osr = osr

    def encode(self, window: np.ndarray) -> np.ndarray:
        w = np.asarray(window, dtype=np.int8)
        if w.shape != (self.osr + 1,):
            raise ValueError(f"expected a window of {self.osr + 1} samples, got shape {w.shape}")
        return np.abs(np.diff(w)).astype(float)
