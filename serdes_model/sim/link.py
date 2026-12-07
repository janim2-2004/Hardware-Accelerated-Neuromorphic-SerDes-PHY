"""Wires the full chain together from a LinkConfig.

prbs -> (line_code) -> serializer -> tx_driver -> jitter/ISI/noise -> frontend -> CDR/sampler -> deserializer -> BER.
Out: dict with rx_bits, ber, traces. This is the single entry point used by sweeps and tests.
Hardware counterpart: the whole single-board loopback test setup.

Two receivers:
  detector=None   PRBS -> serializer -> channel -> free-running sampler (fixed mid-UI phase) -> deserializer -> BER
  detector=PD     PRBS -> serializer -> channel -> CDRLoop(PD) -> deserializer -> re-syncing BER (after lock)
Optional line coding is a later step.
"""
import numpy as np

from serdes_model.analysis.ber import measure_ber, measure_ber_chunked
from serdes_model.analysis.lock_time import lock_time_ui
from serdes_model.cdr.cdr_loop import CDRLoop, expected_shift_ui
from serdes_model.channel.chain import build_channel
from serdes_model.config import LinkConfig
from serdes_model.rx.deserializer import Deserializer
from serdes_model.rx.sampler import Sampler
from serdes_model.tx.prbs import PRBS
from serdes_model.tx.serializer import serialize


def run_link(cfg: LinkConfig, detector=None, n_bits: int = 100_000, skip_ui: int | None = None) -> dict:
    """detector=None -> free-running (no CDR) receiver; otherwise a PhaseDetector for the CDR loop.

    Returns a dict with:
      tx_bits, rx_bits      transmitted / recovered bits (uint8)
      words                 rx_bits grouped into cfg.word_bits-wide words, shape (n_words, word_bits)
      errors, bits_compared, ber   from the self-synchronizing PRBS checker (what the RTL checker would report)
      direct_errors, ber_direct    bit-for-bit mismatches against tx_bits (exact; no seed fragility, so use it
                                   for sweeps while the receiver is free-running and bits stay aligned)
      rx_edges              the EdgeStream the receiver saw (after every impairment)
      traces                free-running: the sample times; CDR: the per-UI telemetry from CDRLoop.run
    CDR runs also return locked (bool) and lock_time_ui (int or None).
    skip_ui (CDR only): discard this many UIs before counting errors instead of waiting for the lock flag.
    """
    if detector is not None:
        return _run_link_cdr(cfg, detector, n_bits, skip_ui)

    ui = cfg.ui_s

    # 1. TX: PRBS bits -> ideal edge timestamps (no clock error here: ppm offset is a channel block).
    tx_bits = PRBS(cfg.prbs_order).next_bits(n_bits)
    tx_edges = serialize(tx_bits, ui)

    # 2. Channel: every enabled impairment shifts / removes edges. Empty chain = ideal wire.
    rx_edges = build_channel(cfg).apply(tx_edges)

    # 3. RX sampling grid: cfg.osr samples per UI on the nominal clock. With no CDR there is no phase
    #    correction, so we keep the sample in the middle of each UI (slot osr//2), the farthest from edges.
    sample_period = ui / cfg.osr
    sample_times = (np.arange(n_bits) * cfg.osr + cfg.osr // 2) * sample_period

    # 4. Capture the line at those times (aperture 0 here: no metastability in the free-running chain).
    rx_bits = Sampler(aperture_s=0.0, seed=cfg.seed).sample(rx_edges, sample_times).bits

    # 5. Deserialize to words and run the PRBS checker on the recovered bit stream.
    words = Deserializer(cfg.word_bits).deserialize(rx_bits)
    errors, compared, ber = measure_ber(rx_bits, cfg.prbs_order)
    direct_errors = int(np.count_nonzero(tx_bits != rx_bits))

    return {
        "tx_bits": tx_bits,
        "rx_bits": rx_bits,
        "words": words,
        "errors": errors,
        "bits_compared": compared,
        "ber": ber,
        "direct_errors": direct_errors,
        "ber_direct": direct_errors / n_bits,
        "rx_edges": rx_edges,
        "traces": {"sample_times": sample_times},
    }


SETTLE_AFTER_LOCK_UI = 200      # extra UIs skipped after the lock flag rises before counting errors


def _run_link_cdr(cfg: LinkConfig, detector, n_bits: int, skip_ui: int | None = None) -> dict:
    """Closed-loop receiver: TX -> channel -> CDRLoop -> deserializer -> re-syncing BER checker.

    Bits before lock (+ SETTLE_AFTER_LOCK_UI) are discarded. If the loop never locks, the second half of the
    run is checked and `locked` is False. skip_ui overrides this with a fixed number of UIs to discard, for
    tests like JTOL where heavy jitter can keep the lock flag low even though every bit is right.
    A slip can shift rx bits against tx bits, so the direct comparison used by the free-running path
    doesn't apply; direct_errors / ber_direct repeat the chunked checker.
    """
    ui = cfg.ui_s
    tx_bits = PRBS(cfg.prbs_order).next_bits(n_bits + 4)          # +4: the grid can move up to 1 UI late
    rx_edges = build_channel(cfg).apply(serialize(tx_bits, ui))
    loop = CDRLoop(cfg, detector)
    traces = loop.run(rx_edges, n_bits, shift_ui=expected_shift_ui(cfg, n_bits))

    lt = lock_time_ui(traces["lock"], stable_window=cfg.lock_window_ui)
    if skip_ui is not None:
        start = skip_ui
    else:
        start = lt + SETTLE_AFTER_LOCK_UI if lt is not None else n_bits // 2
    rx_bits = traces["rx_bit"][start:]
    errors, compared, ber = measure_ber_chunked(rx_bits, cfg.prbs_order)
    return {
        "tx_bits": tx_bits[:n_bits],
        "rx_bits": rx_bits,
        "words": Deserializer(cfg.word_bits).deserialize(rx_bits),
        "errors": errors,
        "bits_compared": compared,
        "ber": ber,
        "direct_errors": errors,
        "ber_direct": ber,
        "rx_edges": rx_edges,
        "locked": lt is not None,
        "lock_time_ui": lt,
        "traces": traces,
    }
