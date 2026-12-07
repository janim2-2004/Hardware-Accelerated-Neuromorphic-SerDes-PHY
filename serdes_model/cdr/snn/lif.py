"""Leaky integrate-and-fire neurons.

Dynamics per step (one step = one UI window), matching SNNPhaseDetector.forward_sequence on snn-testing:
    v <- leak * v * (1 - s_prev) + W x          (a neuron that fired last step restarts from 0)
    s  = 1 if v >= threshold else 0
With leak = 0 (what both trained runs use) the membrane forgets everything each step, so the output depends
only on the current window: the layer is then a fixed threshold function of 4 input bits.
Params: leak (0..1), threshold, reset, optional QFormat applied to v and weights (not used yet).
Hardware counterpart: LIF neuron RTL unit. The step function must match the RTL cycle by cycle.
"""
import numpy as np
from serdes_model.fixedpoint.qformat import QFormat


class LIFNeuron:
    """One neuron. Kept for clarity and unit tests; LIFLayer below is what the detector uses."""

    def __init__(self, leak: float, threshold: float, reset: float = 0.0, qformat: QFormat | None = None):
        self.leak, self.threshold, self.reset_value, self.qformat = leak, threshold, reset, qformat
        self.v = 0.0
        self._fired = False

    def step(self, weighted_input: float) -> int:
        """Advance one time step; return 1 if the neuron fires else 0."""
        v = self.reset_value if self._fired else self.v
        self.v = self.leak * v + weighted_input
        self._fired = self.v >= self.threshold
        return int(self._fired)

    def reset_state(self):
        self.v = 0.0
        self._fired = False


class LIFLayer:
    """A row of LIF neurons sharing one input vector. weights: [n_neurons, n_inputs]."""

    def __init__(self, weights, leak: float = 0.0, threshold: float = 0.5, qformat: QFormat | None = None):
        self.W = np.asarray(weights, dtype=float)
        self.leak, self.threshold, self.qformat = float(leak), float(threshold), qformat
        self.reset_state()

    def reset_state(self):
        self.v = np.zeros(self.W.shape[0])
        self.s = np.zeros(self.W.shape[0])

    def step(self, x: np.ndarray) -> np.ndarray:
        """x: input spikes [n_inputs]. Returns output spikes [n_neurons] as 0.0/1.0."""
        self.v = self.leak * self.v * (1.0 - self.s) + self.W @ x
        self.s = (self.v >= self.threshold).astype(float)
        return self.s
