"""Tests for sim/dataset.py and the jitter sources it uses. Numpy only."""
import numpy as np

from serdes_model.channel.jitter_sources import FrequencyOffset, RandomJitter, SinusoidalJitter
from serdes_model.common.rng import make_rng
from serdes_model.common.signals import EdgeStream
from serdes_model.sim.dataset import generate_windows, slice_windows
from serdes_model.training.splits import CONDITIONS, make_split

UI = 40e-9


def one_edge_stream(at_ui=3.0, n_ui=20):
    "A single rising edge at at_ui * UI (level 0 before, 1 after)."
    return EdgeStream(np.array([at_ui * UI]), initial_level=0)


# ---- hand-derived early / aligned / late tables (window k=1.. is row k-1) -------------------------------

def test_aligned_edge_is_in_gap_A_and_labeled_hold():
    e = one_edge_stream()
    w, y = slice_windows(e, e, 5, phase_ui=0.0, ui_s=UI)
    assert w[2].tolist() == [0, 1, 1, 1, 1] and y[2] == 0       # k=3: prev|slot0 holds the edge
    assert (w[[0, 1]] == 0).all() and (w[[3, 4]] == 1).all()    # no edge in the span: constant, hold
    assert (y == 0).all()


def test_sampling_late_puts_the_edge_in_gap_D():
    e = one_edge_stream()
    w, y = slice_windows(e, e, 5, phase_ui=0.25, ui_s=UI)
    assert w[1].tolist() == [0, 0, 0, 0, 1] and y[1] == 1       # k=2: edge between slot2 and slot3
    assert y.tolist() == [0, 1, 0, 0, 0]


def test_sampling_early_puts_the_edge_in_gap_B():
    e = one_edge_stream()
    w, y = slice_windows(e, e, 5, phase_ui=-0.25, ui_s=UI)
    assert w[2].tolist() == [0, 0, 1, 1, 1] and y[2] == -1      # k=3: edge between slot0 and slot1
    assert y.tolist() == [0, 0, -1, 0, 0]


def test_deadband_edge_inside_gap_A_but_off_center_is_still_hold():
    e = one_edge_stream()
    for phi in (-0.1, 0.1):
        w, y = slice_windows(e, e, 5, phase_ui=phi, ui_s=UI)
        assert (y == 0).all()


# ---- labels come from the CLEAN edges, windows from the JITTERED ones ------------------------------------

def test_labels_ignore_jitter_but_windows_see_it():
    clean = one_edge_stream(3.0)
    noisy = EdgeStream(np.array([3.2 * UI]), initial_level=0)   # jitter moved the edge 0.2 UI later
    w, y = slice_windows(clean, noisy, 5, phase_ui=0.0, ui_s=UI)
    assert w[2].tolist() == [0, 0, 1, 1, 1]                     # looks like the edge is in gap B (early)
    assert y[2] == 0                                            # but the true phase error is zero


# ---- generate_windows -----------------------------------------------------------------------------------

def test_shapes_dtypes_and_values():
    w, y = generate_windows(make_rng(1), 1234, CONDITIONS["mild"])
    assert w.shape == (1234, 5) and w.dtype == np.uint8 and set(np.unique(w)) <= {0, 1}
    assert y.shape == (1234,) and y.dtype == np.int8 and set(np.unique(y)) <= {-1, 0, 1}


def test_same_seed_same_data_different_seed_different_data():
    a = generate_windows(make_rng(7), 2000, CONDITIONS["heavy"])
    b = generate_windows(make_rng(7), 2000, CONDITIONS["heavy"])
    c = generate_windows(make_rng(8), 2000, CONDITIONS["heavy"])
    assert (a[0] == b[0]).all() and (a[1] == b[1]).all()
    assert not (a[0] == c[0]).all()


def test_clean_condition_labels_match_window_patterns_exactly():
    w, y = generate_windows(make_rng(3), 5000, CONDITIONS["clean"])
    constant = (w == w[:, :1]).all(axis=1)
    assert (y[constant] == 0).all()                             # no transition -> hold
    early, late = y == -1, y == 1
    assert (w[early][:, 1] == w[early][:, 0]).all() and (w[early][:, 2] != w[early][:, 1]).all()   # a a ~a ~a ~a
    assert (w[late][:, 3] == w[late][:, 0]).all() and (w[late][:, 4] != w[late][:, 3]).all()       # a a a a ~a
    assert early.any() and late.any() and (y == 0).any()        # all three classes appear


def test_every_test_condition_runs():
    for name, cond in CONDITIONS.items():
        w, y = generate_windows(make_rng(11), 600, cond)
        assert w.shape == (600, 5) and len(y) == 600


def test_splits_now_uses_the_real_generator():
    w, y = make_split("train", 300, index=0)
    w2, y2 = make_split("train", 300, index=0)
    assert w.shape == (300, 5) and (w == w2).all() and (y == y2).all()


# ---- jitter sources -------------------------------------------------------------------------------------

def test_random_jitter_sigma_and_reproducibility():
    e = EdgeStream(np.arange(1, 20001) * UI, 0)
    a = RandomJitter(0.05, UI, seed=4).apply(e).edge_times - e.edge_times
    b = RandomJitter(0.05, UI, seed=4).apply(e).edge_times - e.edge_times
    assert np.allclose(a, b)
    assert abs(a.std() / UI - 0.05) < 0.003


def test_sinusoidal_jitter_peak():
    e = EdgeStream(np.arange(1, 5001) * UI, 0)
    d = SinusoidalJitter(0.2, 1e5, UI).apply(e).edge_times - e.edge_times
    assert abs(np.abs(d).max() / UI - 0.2) < 0.01


def test_frequency_offset_is_a_linear_ramp():
    e = EdgeStream(np.array([1e-6, 2e-6, 4e-6]), 0)
    d = FrequencyOffset(100).apply(e).edge_times - e.edge_times
    assert np.allclose(d, 100e-6 * e.edge_times)