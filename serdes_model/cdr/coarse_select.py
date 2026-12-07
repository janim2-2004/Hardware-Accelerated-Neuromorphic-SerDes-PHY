"""Coarse slot selector: the instant quarter-UI jump at startup.

For window_ui UIs, count where transitions happen between neighbouring samples of the window
[prev slot3, slot0, slot1, slot2, slot3]. gap j = between window[j] and window[j+1].
The busiest gap is where the edges are. Moving the sampling grid later by j quarter-UIs makes the old slot j
the new slot0, i.e. the first sample after the edge. Afterwards we sample 0 to 1/4 UI late; the MMCM fixes the rest.
Hardware counterpart: a slot-select mux on the ISERDES outputs plus 4 small transition counters.

Notes:
- The data bits change every UI, but WHERE the edge lands (which gap) stays the same, because TX and RX
  clocks run at nearly the same rate. ppm drift is tiny over 32 UIs (~2500 UIs to drift one gap).
- One-shot: jumps once after window_ui UIs, then always returns 0. Call reset() to search again
  (e.g. on loss of lock).
- Not wired in yet: CDRLoop.run() should add the return value to a slot offset (the mux select).
"""
import numpy as np


class CoarseSelector:
    def __init__(self, osr: int = 4, window_ui: int = 32):
        self.osr = osr              # samples per UI (= number of gaps checked)
        self.window_ui = window_ui  # UIs to collect before deciding. Bigger = surer vote, slower start
        self.reset()

    def reset(self) -> None:
        self.hist = np.zeros(self.osr, dtype=np.int64) # edge count per gap (4 counters in hardware)
        self.count = 0    # UIs seen so far
        self.done = False # True once the jump has been made

    def update(self, window: np.ndarray) -> int:
        """Feed one window. Returns the number of quarter-UI steps to jump (0..osr-1) exactly once
        (on the window_ui-th call), and 0 otherwise."""
        if self.done:     # already jumped: return 0 = don't move
            return 0
        w = np.asarray(window, dtype=np.int64)  # one UI: [prev slot3, s0, s1, s2, s3]
        # w[1:] = [s0,s1,s2,s3]
        # w[:-1] = [prev3,s0,s1,s2]
        # We compare the current slot with the previous slot to see if the data changed or not
        # If the data changed, there is an edge in that gap. No transition this UI -> adds nothing.
        self.hist += (w[1:] != w[:-1])
        self.count += 1
        if self.count < self.window_ui:  # still collecting
            return 0
        self.done = True
        # Busiest gap = where the edges are. Jitter/noise spread a few counts; the majority wins.
        return int(np.argmax(self.hist))
