"""Alexander (bang-bang) phase detector: the conventional baseline.

Uses three samples: previous data (slot2 of the last UI, remembered), edge (slot0) and current data (slot2).
    prev_data == data            -> 0   (no transition, no information)
    edge == data                 -> +1  (the edge had already happened: sampling late)
    edge == prev_data            -> -1  (the edge hadn't happened yet: sampling early)
Locks with slot0 on the edge, so slot2 sits in the eye centre.
"""
import numpy as np
from serdes_model.cdr.pd_base import PhaseDetector


class AlexanderPD(PhaseDetector):
    edge_slot = 0

    # Oversampling ratio (OSR) = 4 --> sampling 4 times per UI
    def __init__(self, osr: int = 4):
        self.osr = osr
        self.data_slot = osr // 2 # The middle slot of the UI (best slot to sample)
        self._prev_data = None

    def reset(self) -> None:
        self._prev_data = None

    def update(self, window: np.ndarray) -> int:
        edge = int(window[1 + self.edge_slot])
        data = int(window[1 + self.data_slot])
        prev = self._prev_data
        self._prev_data = data
        if prev is None or prev == data:
            return 0
        if edge == data:
            return 1
        else:
            return -1