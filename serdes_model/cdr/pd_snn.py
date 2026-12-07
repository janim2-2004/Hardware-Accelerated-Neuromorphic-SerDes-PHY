"""SNN phase detector wrapper: encoder -> LIF neurons -> decoder behind the PhaseDetector interface.

In : window [prev, s0..s3] (osr+1 bits).  Out: -1 early / 0 hold / +1 late (same convention as AlexanderPD).
Params: weights (or a named set from snn/weights/snn_weights.json), threshold, leak, QFormat (unused yet).

What the network looks for (hand-set weights; the trained ones behave the same on single-edge windows):
    edge in gap A (prev|s0) -> 0, the target: s0 is the first sample after the edge
    edge in gap B (s0|s1)   -> -1 early   (the two early neurons listen to gap B)
    edge in gap D (s2|s3)   -> +1 late    (the two late neurons listen to gap D)
    edge in gap C (s1|s2)   -> 0, half a UI off: can't tell which way
So unlike Alexander, which keeps dithering with slot0 sitting ON the edge, the SNN has a dead band a quarter
UI wide (the whole of gap A) where it says nothing. The recovered bit is read from slot 2, like Alexander.

Speed: with leak = 0 each window is judged on its own, so the output is a pure function of the 2**(osr+1)
possible windows. We precompute it once (exactly the network's output, nothing approximated) and look it up.
With leak > 0 the stateful LIF layer runs every UI.
Hardware counterpart: M1 SNN RTL.
"""
import json
import os

import numpy as np

from serdes_model.cdr.pd_base import PhaseDetector
from serdes_model.cdr.snn.decoder import PhaseDecoder
from serdes_model.cdr.snn.encoder import SpikeEncoder
from serdes_model.cdr.snn.lif import LIFLayer
from serdes_model.fixedpoint.qformat import QFormat

WEIGHTS_FILE = os.path.join(os.path.dirname(__file__), "snn", "weights", "snn_weights.json")


def load_weights(name: str) -> dict:
    with open(WEIGHTS_FILE) as f:
        return json.load(f)[name]


class SNNPD(PhaseDetector):
    has_dead_band = True

    def __init__(self, osr: int = 4, weights=None, n_early: int = 2, threshold: float = 0.5, leak: float = 0.0,
                 preset: str | None = "run2", qformat: QFormat | None = None, data_slot: int | None = None):
        if weights is None:
            p = load_weights(preset)
            weights, n_early, threshold, leak = p["weight"], p["n_early"], p["threshold"], p["leak"]
        self.osr, self.n_early, self.qformat = osr, n_early, qformat
        self.data_slot = osr // 2 if data_slot is None else data_slot
        self.encoder = SpikeEncoder(osr)
        self.layer = LIFLayer(weights, leak=leak, threshold=threshold, qformat=qformat)
        if self.layer.W.shape[1] != osr:
            raise ValueError(f"weights have {self.layer.W.shape[1]} inputs, expected osr={osr}")
        self.decoder = PhaseDecoder()
        self._lut = self._build_lut() if leak == 0.0 else None

    def _step(self, window) -> int:
        s = self.layer.step(self.encoder.encode(window))
        return self.decoder.decode(s[:self.n_early].sum(), s[self.n_early:].sum())

    def _build_lut(self) -> np.ndarray:
        n = self.osr + 1
        lut = np.zeros(2 ** n, dtype=np.int8)
        for code in range(2 ** n):
            window = np.array([(code >> (n - 1 - i)) & 1 for i in range(n)], dtype=np.uint8)
            self.layer.reset_state()
            lut[code] = self._step(window)
        self.layer.reset_state()
        return lut

    def reset(self) -> None:
        self.layer.reset_state()

    def update(self, window: np.ndarray) -> int:
        if self._lut is None:
            return self._step(window)
        code = 0
        for b in window:
            code = (code << 1) | int(b)
        return int(self._lut[code])

    def truth_table(self) -> dict:
        """{window string: output} for every possible window: handy for explaining what the network learned."""
        n = self.osr + 1
        return {format(c, f"0{n}b"): int(self._lut[c]) for c in range(2 ** n)} if self._lut is not None else {}
