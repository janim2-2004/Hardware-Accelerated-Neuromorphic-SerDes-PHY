from dataclasses import replace

import numpy as np
import pytest

from serdes_model.cdr.lock_detector import LockDetector
from serdes_model.cdr.pd_snn import SNNPD
from serdes_model.cdr.snn.encoder import SpikeEncoder
from serdes_model.cdr.snn.lif import LIFLayer, LIFNeuron
from serdes_model.config import LinkConfig
from serdes_model.sim.link import run_link


def test_encoder_marks_gaps_with_a_transition():
    assert SpikeEncoder(4).encode(np.array([0, 0, 1, 1, 0])).tolist() == [0, 1, 0, 1]


def test_lif_neuron_leaks_and_resets():
    n = LIFNeuron(leak=0.5, threshold=1.0)
    assert [n.step(0.6), n.step(0.6), n.step(0.6)] == [0, 0, 1]    # v = 0.6, 0.9, 1.05
    n.reset_state()
    assert n.step(1.0) == 1 and n.step(0.6) == 0                    # fired -> restarts from 0


def test_lif_layer_matches_single_neurons():
    W = np.array([[0.4, 0.3], [0.9, 0.0]])
    layer = LIFLayer(W, leak=0.7, threshold=0.5)
    neurons = [LIFNeuron(0.7, 0.5) for _ in range(2)]
    rng = np.random.default_rng(1)
    for _ in range(50):
        x = rng.integers(0, 2, 2).astype(float)
        assert layer.step(x).tolist() == [float(nu.step(float(W[i] @ x))) for i, nu in enumerate(neurons)]


@pytest.mark.parametrize("preset", ["handset", "run1", "run2"])
def test_single_edge_decisions(preset):
    d = SNNPD(preset=preset)
    for w, want in [("01111", 0), ("00111", -1), ("00011", 0), ("00001", +1), ("00000", 0)]:
        bits = np.array([int(c) for c in w], dtype=np.uint8)
        assert d.update(bits) == want and d.update(1 - bits) == want


def test_lut_matches_stateful_network_when_leak_is_zero():
    fast, slow = SNNPD(preset="run2"), SNNPD(preset="run2")
    slow._lut = None
    rng = np.random.default_rng(0)
    for _ in range(200):
        w = rng.integers(0, 2, 5).astype(np.uint8)
        assert fast.update(w) == slow.update(w)


def test_lock_detector_default_unchanged():
    a, b = LockDetector(), LockDetector()
    rng = np.random.default_rng(2)
    for e in rng.integers(-1, 2, 500):
        assert a.update(int(e)) == b.update(int(e), active=bool(e != 0))


@pytest.mark.parametrize("coarse", [True, False])
def test_snn_closed_loop_locks_error_free(coarse):
    r = run_link(replace(LinkConfig(), coarse_select=coarse, rj_sigma_ui=0.03), detector=SNNPD(), n_bits=20_000)
    assert r["locked"] and r["errors"] == 0
