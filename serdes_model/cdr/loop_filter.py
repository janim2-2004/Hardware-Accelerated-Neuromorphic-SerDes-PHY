"""Loop filter: turns the noisy early/late stream into DCO step requests.

Accumulate-and-drain PI filter, built for a DCO that can only take one step at a time and is often busy:
    integrator = clamp(integrator + ki*e,              +-int_max)   # frequency memory
    acc        = clamp(acc + kp*e + integrator,        +-acc_max)   # phase correction still owed
    if dco_ready and |acc| >= 1: spend one step: out = sign(acc), acc -= out, return -out
Sign: error +1 = sampling late, so the returned command is -1 (step earlier).
Optional QFormat snaps integrator and acc to the RTL register grid (None = floating point).
Hardware counterpart: loop filter RTL (designed by M4, written by M2).
"""
from serdes_model.fixedpoint.qformat import QFormat

"""
The loop filter goes before the DCO and it smoothes out noise. The filter has 2 paths:
1) Proportional path (kp)
2) Integral path (ki)

If the total error is > 0, that means we sampled too late --> we need to step earlier
If the total error is < 0, that means we sampeld too early --> we need to step later

We only tell the DCO when the error is big enough for 1 step because the DCO can only do whole steps

"""


def _clamp(x: float, limit: float) -> float:
    return max(-limit, min(limit, x))

class LoopFilter:
    def __init__(self, kp: float = 1.0, ki: float = 0.0, qformat: QFormat | None = None, acc_max: float = 4.0, int_max: float = 0.5):
        self.kp = kp # steps owed per early/late anser (default = 1)
        self.ki = ki # how fast the frequency memory learns (default = 1/64)
        self.qformat = qformat 

        self.acc_max = acc_max # largest backlog of owed steps
        self.int_max = int_max # largest value the integrator may hold (in steps per UI)

        self.reset()

    def reset(self) -> None:
        self.integrator = 0.0
        self.acc = 0.0

    def _q(self, x: float) -> float:
        return float(self.qformat.quantize(x)) if self.qformat else x

    def update(self, error: int, dco_ready: bool = True) -> int:
        self.integrator = self._q(_clamp(self.integrator + self.ki * error, self.int_max))
        self.acc = self._q(_clamp(self.acc + self.kp * error + self.integrator, self.acc_max))
        if dco_ready and abs(self.acc) >= 1.0:
            if self.acc > 0:
                out = 1
            else:
                out = -1
            self.acc -= out
            return -out
        return 0