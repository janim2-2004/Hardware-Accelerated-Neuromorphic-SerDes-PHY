"""Jitter tolerance (JTOL): for each SJ frequency, the largest SJ amplitude the receiver survives.

passes(amp_uipp, freq_hz) -> bool is supplied by the caller (usually: run the closed-loop link with that SJ
and check for zero errors after lock). For each frequency we bisect between amp_lo (assumed to pass) and
amp_hi (assumed to fail). Bisection works because a bigger wobble is never easier to survive.
Hardware counterpart: M4/M3 jitter-tolerance sweep.
"""
import numpy as np


def bisect_max_amplitude(passes, freq_hz, amp_lo_uipp=0.0, amp_hi_uipp=2.0, iters=8):
    """Largest amplitude (UIpp) that passes, to within (amp_hi - amp_lo) / 2**iters."""
    if passes(amp_hi_uipp, freq_hz):
        return amp_hi_uipp                     # never failed in range: report the top of the range
    lo, hi = amp_lo_uipp, amp_hi_uipp
    for _ in range(iters):
        mid = 0.5 * (lo + hi)
        if passes(mid, freq_hz):
            lo = mid
        else:
            hi = mid
    return lo


def jitter_tolerance(passes, freqs_hz, amp_lo_uipp=0.0, amp_hi_uipp=2.0, iters=8):
    """Returns (freqs_hz, max_amp_uipp) as numpy arrays: the tolerance mask."""
    freqs = np.asarray(freqs_hz, dtype=float)
    amps = np.array([bisect_max_amplitude(passes, f, amp_lo_uipp, amp_hi_uipp, iters) for f in freqs])
    return freqs, amps


def link_passes(cfg, detector_factory, n_bits_after_lock=100_000, min_periods=3, rj_floor_ui=0.01,
                settle_ui=2000):
    """Build the usual passes() for jitter_tolerance from a LinkConfig and a detector factory.

    Pass = zero bit errors after the first settle_ui UIs (longer than the worst-case lock time).
    We judge by BIT ERRORS, not the lock flag: mid-frequency SJ (~10-300 kHz) makes the loop slew-limited for
    part of each cycle, so early/late answers stop balancing and the flag drops even though every bit is right.
    The run covers n_bits_after_lock bits and min_periods SJ periods. sj_amplitude_ui is the PEAK = UIpp / 2.
    """
    from dataclasses import replace
    from serdes_model.sim.link import run_link

    def passes(amp_uipp, freq_hz):
        period_ui = 1.0 / (freq_hz * cfg.ui_s)
        n_bits = int(max(n_bits_after_lock, min_periods * period_ui) + settle_ui)
        c = replace(cfg, sj_amplitude_ui=amp_uipp / 2, sj_freq_hz=freq_hz, rj_sigma_ui=rj_floor_ui)
        r = run_link(c, detector=detector_factory(), n_bits=n_bits, skip_ui=settle_ui)
        return r["errors"] == 0

    return passes
