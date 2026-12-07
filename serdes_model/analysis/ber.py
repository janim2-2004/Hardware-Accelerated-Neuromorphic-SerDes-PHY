"""Self-synchronizing BER check against the PRBS.

In: received bit array, PRBS order.  Out: (errors, bits_compared, ber).
Approach: run a local LFSR seeded from the first `order` received bits, then compare. Matches the RTL BER checker.
Hardware counterpart: M3 BER checker.

Responsibility: measure how many received bits differ from the PRBS that should have been sent,
without needing to know the transmitter's seed or the delay through the link.

Why seeding from received bits works: the LFSR state is exactly its last `order` output bits
(newest in bit 0). So the first `order` received bits ARE a valid LFSR state; load them, free-run
the same LFSR, and every later bit should match.

Caveats (same as a hardware checker): the first `order` bits are consumed for sync and not counted,
and a bit error inside those first `order` bits corrupts the local seed, giving ~50% BER.
"""
import numpy as np
from serdes_model.tx.prbs import PRBS


def measure_ber(rx_bits: np.ndarray, prbs_order: int = 7):
    """Return (errors, bits_compared, ber)."""
    rx = np.asarray(rx_bits, dtype=np.uint8).ravel()
    n = len(rx)
    if n <= prbs_order:
        raise ValueError(f"need more than {prbs_order} bits to sync a PRBS-{prbs_order} checker")

    # Build the LFSR state from the first `order` bits: the most recent bit (index order-1) is bit 0.
    state = 0
    for i, b in enumerate(rx[:prbs_order][::-1]):
        state |= int(b) << i

    compared = n - prbs_order
    if state == 0:
        # An all-zero seed is the LFSR's lock-up state: the stream is not a PRBS (dead link / stuck line).
        # Report total failure rather than raising, so sweeps keep running.
        return compared, compared, 1.0

    # Free-run a local reference from the seeded state and compare against everything after the seed.
    reference = PRBS(prbs_order, seed=state).next_bits(compared)
    errors = int(np.count_nonzero(reference != rx[prbs_order:]))
    return errors, compared, errors / compared

def measure_ber_chunked(rx_bits: np.ndarray, prbs_order: int = 7, chunk: int = 2000):
    """Like measure_ber, but re-syncs at the start of every chunk, as the RTL checker does after losing sync.

    A CDR can skip or repeat a bit (a slip) during a coarse jump or a big phase move. measure_ber syncs only
    once, so after one slip every later bit is a coin flip (~50% wrong). Here a slip costs at most one chunk.
    Returns (errors, bits_compared, ber).
    """
    rx = np.asarray(rx_bits, dtype=np.uint8).ravel()
    errors = compared = 0
    for start in range(0, len(rx), chunk):
        piece = rx[start:start + chunk]
        if len(piece) <= 2 * prbs_order:
            break
        e, c, _ = measure_ber(piece, prbs_order)
        errors, compared = errors + e, compared + c
    if compared == 0:
        raise ValueError("not enough bits to check")
    return errors, compared, errors / compared

def q_function(x):
    """Gaussian tail probability P(N(0,1) > x)."""
    from math import erfc, sqrt
    return 0.5 * erfc(x / sqrt(2.0))


def ber_from_margin(margin_ui: float, rj_sigma_ui: float, transition_density: float = 0.5) -> float:
    """Extrapolated BER for a sample sitting margin_ui away from the nearest edge, with Gaussian RJ.

    An error needs (a) an edge next to the sample, which happens with probability transition_density per side,
    and (b) that edge to jitter past the sample, probability Q(margin / sigma). Two sides (the edge before and
    after the sample) -> BER ~= 2 * density * Q(margin / sigma). Use it below the BER a simulation can count.
    """
    if rj_sigma_ui <= 0:
        return 0.0
    return 2.0 * transition_density * q_function(margin_ui / rj_sigma_ui)
