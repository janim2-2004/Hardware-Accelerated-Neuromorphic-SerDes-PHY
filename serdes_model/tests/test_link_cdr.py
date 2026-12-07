from dataclasses import replace
from serdes_model.analysis.ber import measure_ber, measure_ber_chunked
from serdes_model.cdr.pd_alexander import AlexanderPD
from serdes_model.config import LinkConfig
from serdes_model.sim.link import run_link
from serdes_model.tx.prbs import PRBS
import numpy as np


def test_closed_loop_ideal_ber_zero():
    r = run_link(LinkConfig(), detector=AlexanderPD(), n_bits=5000)
    assert r["locked"] and r["errors"] == 0 and r["bits_compared"] > 3000


def test_closed_loop_with_random_jitter():
    r = run_link(replace(LinkConfig(), rj_sigma_ui=0.03), detector=AlexanderPD(), n_bits=20_000)
    assert r["locked"] and r["errors"] == 0


def test_chunked_checker_survives_a_slip():
    bits = PRBS(7).next_bits(20_000)
    slipped = np.delete(bits, 10_000)                   # drop one bit = a slip
    assert measure_ber(slipped, 7)[2] > 0.2   # one-time sync: the half after the slip is ~50% wrong -> ~0.25
    errors, compared, ber = measure_ber_chunked(slipped, 7)
    assert ber < 0.01