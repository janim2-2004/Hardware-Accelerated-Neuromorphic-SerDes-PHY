"""Training data for the SNN phase detector: PRBS -> serializer -> jitter -> sampler -> windows + labels.

In : a seeded numpy Generator, a window count, and a splits.Condition (jitter ranges, phase range, PRBS order).
Out: windows uint8 [N, 5] (columns = previous sample, slot0..slot3) and labels int8 [N] (-1 early, 0 hold, +1 late).
Hardware counterpart: none. This only exists to make training data; the RTL sees the same windows live.

Two edge streams are built per segment and they have different jobs:
    clean edges    : the ideal edges from the serializer. The LABELS come from these.
    jittered edges : the same edges after RJ and SJ. The WINDOWS (what the SNN sees) come from these.

Sampling grid. The receiver clock is ideal and samples every UI/4. With sampling phase error e (in UI):
    sample g is taken at   t_g = (0.125 + e + g/4) * UI,   window k = [t_(4k-1), t_(4k) .. t_(4k+3)]
e = 0 puts every sample in the middle of its quarter-UI slot, so a data edge (at a whole UI) lands exactly
between prev and slot0 (gap A). e > 0 means sampling late (the edge drifts left through the window);
e < 0 means sampling early.

Label rule (from the CLEAN edge that falls inside the window's one-UI span):
    no clean edge in the span  -> 0 (hold; there is no timing information)
    |e| <= HOLD_DEADBAND_UI    -> 0 (hold; close enough to centered)
    otherwise                  -> sign(e)
where e is measured per window from the clean edge: e = wrap((slot0_time - 0.125*UI - edge_time) / UI).
"""
import numpy as np

from serdes_model.channel.jitter_sources import JitterChain, RandomJitter, SinusoidalJitter
from serdes_model.common.signals import EdgeStream
from serdes_model.config import LinkConfig
from serdes_model.rx.sampler import Sampler
from serdes_model.tx.prbs import PRBS
from serdes_model.tx.serializer import serialize

OSR = 4                          # samples per UI; the window width (5 = prev + OSR) is tied to this
HOLD_DEADBAND_UI = 0.125         # |e| at or below this is labeled hold
SEGMENT_WINDOWS = 500            # windows per segment; each segment draws its own phase, jitter and PRBS seed
SJ_FREQ_HZ_RANGE = (1e4, 1e6)    # sinusoidal-jitter frequency is drawn log-uniform from this range
EPS = 1e-9                       # float tolerance for the deadband comparison


def wrap_ui(x):
    "Wrap a phase in UI into [-0.5, 0.5)."
    return x - np.floor(x + 0.5)


def slice_windows(clean: EdgeStream, jittered: EdgeStream, n_windows: int, phase_ui: float, ui_s: float,
                  sampler: Sampler | None = None):
    """Cut n_windows windows (k = 1..n_windows) out of one stream, with a label for each.

    Windows come from `jittered`, labels from `clean`. Both streams must cover at least n_windows + 2 UI.
    """
    sampler = sampler or Sampler()
    q = ui_s / OSR

    # one contiguous sample grid, g = 3 .. 4N+3, so the "previous sample" of window k is the last sample of k-1
    g = np.arange(3, OSR * n_windows + 4)
    times = (0.125 + phase_ui) * ui_s + g * q
    b = sampler.sample(jittered, times).bits
    idx = OSR * np.arange(n_windows)[:, None] + np.arange(OSR + 1)       # row k picks b[4k .. 4k+4]
    windows = b[idx].astype(np.uint8)

    # labels: look for a clean edge in the span (prev, slot3], which is exactly one UI long
    s0 = (np.arange(1, n_windows + 1) + 0.125 + phase_ui) * ui_s
    e_times = clean.edge_times
    lo = np.searchsorted(e_times, s0 - q, side="right")
    hi = np.searchsorted(e_times, s0 + 3 * q, side="right")
    has_edge = hi > lo
    if e_times.size == 0:
        return windows, np.zeros(n_windows, dtype=np.int8)
    t_edge = e_times[np.minimum(lo, e_times.size - 1)]
    e = wrap_ui((s0 - 0.125 * ui_s - t_edge) / ui_s)
    labels = np.where(has_edge & (np.abs(e) > HOLD_DEADBAND_UI + EPS), np.sign(e), 0).astype(np.int8)
    return windows, labels


def _segment(rng, n_windows: int, condition, ui_s: float):
    "One segment: draw its impairments, build the edge streams, slice windows."
    # draw everything up front, in a fixed order, so the number of random draws never depends on a branch
    rj_sigma = rng.uniform(*condition.rj_sigma_ui)
    sj_amp = rng.uniform(*condition.sj_amp_ui)
    sj_freq = float(np.exp(rng.uniform(np.log(SJ_FREQ_HZ_RANGE[0]), np.log(SJ_FREQ_HZ_RANGE[1]))))
    sj_phase = rng.uniform(0.0, 2 * np.pi)
    rj_seed = int(rng.integers(0, 2**32))
    phase_ui = rng.uniform(-condition.phase_range_ui, condition.phase_range_ui)
    prbs_seed = int(rng.integers(1, 2**condition.prbs_order))

    bits = PRBS(condition.prbs_order, prbs_seed).next_bits(n_windows + 4)
    clean = serialize(bits, ui_s)

    sources = []
    if sj_amp > 0:
        sources.append(SinusoidalJitter(sj_amp, sj_freq, ui_s, sj_phase))
    if rj_sigma > 0:
        sources.append(RandomJitter(rj_sigma, ui_s, seed=rj_seed))
    jittered = JitterChain(sources).apply(clean)

    return slice_windows(clean, jittered, n_windows, phase_ui, ui_s)


def generate_windows(rng, n_windows: int, condition, ui_s: float | None = None):
    """n_windows (windows, labels) drawn under `condition`, in segments of SEGMENT_WINDOWS.

    Same rng state -> identical output. This is the function training/splits.py calls.
    """
    ui_s = ui_s or LinkConfig().ui_s
    ws, ys, left = [], [], n_windows
    while left > 0:
        n = min(SEGMENT_WINDOWS, left)
        w, y = _segment(rng, n, condition, ui_s)
        ws.append(w)
        ys.append(y)
        left -= n
    if not ws:
        return np.empty((0, OSR + 1), np.uint8), np.empty(0, np.int8)
    return np.concatenate(ws), np.concatenate(ys)