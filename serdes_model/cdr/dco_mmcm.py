"""Model of the MMCM dynamic-phase-shift DCO: quantized, rate-limited phase shifter.

In: step commands (+1/-1/0) with the time they are issued.  Out: accumulated phase offset (seconds).
Params: step_s (1/56 VCO period), handshake latency (PSDONE) in cycles, max step rate.
Key behaviour to capture: a new step cannot start until the previous one completes, so commands
issued during the handshake are dropped or queued (decide and document). This limits the trackable
frequency offset to about step_s / (handshake_cycles * ps_clk_period).
Hardware counterpart: MMCM PSEN/PSINCDEC/PSDONE controller (M4).
"""
from serdes_model.config import LinkConfig

_EPS = 1e-15   # 1 femtosecond: absorbs floating-point rounding in time comparisons


# Some things to note:
# VCO = 800MHz
# steps per VC0 period = 56
# PSCLK cycles from PSEN to PSDONE = 12
# Freq of PSCLK = 200Mhz

class MMCMDCO:
    def __init__(self, cfg: LinkConfig, ps_clk_hz: float | None = None):
        ps_clk_hz = ps_clk_hz or cfg.ps_clk_hz

        self.step_s = cfg.dco_step_s                           # How far 1 step moves the clock (1.25ns / 56 = 22.3ps, 800Mhz = 1/1.25ns)
        self.handshake_s = cfg.ps_handshake_cycles / ps_clk_hz # How long the MMCM stays busy after a request (12 / 200Mhz = 60ns)


    def reset(self) -> None:
        self.phase_s = 0.0                                     # Total shift applied so far in seconds (phase position)
        self._busy_until = 0.0                                 # Time when the current handshake finishes. Before this time, new requests are refused
        self._pending = 0                                      # pending when waiting for PSDONE
        self.accepted = 0                                      # Number of steps taken
        self.dropped = 0                                       # Number of requests dropped because the DCO was busy

    def ready(self, t: float) -> bool:
        # Return TRUE once `t` has reached _busy_until
        return (t >= self._busy_until - _EPS)

    def settle(self, t: float) -> None:
        # If a step is pending and its handshake has finished by time `t`.
        # add pending * step_s to phase_s and clear pending
        if self._pending != 0 and self.ready(t):
            self.phase_s += self._pending * self.step_s
            self._pending = 0

    def command(self, t: float, step: int) -> bool:
        # Request one step at a time t: +1 = later, -1 = earlier, 0 = no step
        # Returns true if accepted, false if dropped because the DCO is busy
        if step not in (-1, 1, 0):
            raise ValueError("Step must be either -1, +1, or 0")
        self.settle(t)

        if step == 0:
            return True
        if not self.ready(t):
            self.dropped += 1
            return False
        self._pending = step
        self._busy_until = t + self.handshake_s
        self.accepted += 1
        return True

    @property
    def max_tracking_ppm(self) -> float:
        """Upper bound on the frequency offset the loop can follow, in ppm."""
        return (self.step_s / self.handshake_s) * 1e6
