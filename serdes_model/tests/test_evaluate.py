"""Tests for training/evaluate.py (numpy only: no torch needed)."""
import numpy as np

from serdes_model.training.evaluate import (accuracy, confusion_matrix, evaluate_methods, fit_lookup_table,
                                            pattern_index, predict_always_hold, predict_lookup,
                                            predict_transition_rule, recalls, report, wrong_way_rate)
from serdes_model.training.splits import CONDITIONS, make_split


def test_metrics_on_a_hand_checked_example():
    true = np.array([-1, -1, 0, 0, 0, 1])
    pred = np.array([-1, 0, 0, 0, 1, -1])
    assert accuracy(true, pred) == 3 / 6
    assert confusion_matrix(true, pred).tolist() == [[1, 1, 0], [0, 2, 1], [1, 0, 0]]     # rows true, cols predicted
    assert np.allclose(recalls(true, pred), [0.5, 2 / 3, 0.0])
    assert wrong_way_rate(true, pred) == 1 / 6                                             # only the late->early one


def test_recall_is_nan_for_a_class_that_never_occurs():
    r = recalls(np.array([0, 0, 0]), np.array([0, 0, 1]))
    assert np.isnan(r[0]) and np.isnan(r[2]) and np.isclose(r[1], 2 / 3)
    assert report(np.array([0, 0, 0]), np.array([0, 0, 0]))["balanced_accuracy"] == 1.0   # NaNs are ignored


def test_transition_rule_matches_the_hand_set_logic():
    w = np.array([[0, 0, 1, 1, 1],     # edge in gap B  -> early
                  [0, 0, 0, 0, 1],     # edge in gap D  -> late
                  [0, 1, 1, 1, 1],     # edge in gap A  -> hold (aligned)
                  [0, 0, 1, 1, 0],     # edges in B and D -> hold (they cancel)
                  [1, 1, 1, 1, 1]], dtype=np.uint8)
    assert predict_transition_rule(w).tolist() == [-1, 1, 0, 0, 0]


def test_pattern_index_covers_0_to_31_once():
    import itertools
    allw = np.array(list(itertools.product([0, 1], repeat=5)), dtype=np.uint8)
    assert sorted(pattern_index(allw).tolist()) == list(range(32))
    assert pattern_index(np.array([[1, 0, 0, 0, 0]])) [0] == 16 and pattern_index(np.array([[0, 0, 0, 0, 1]]))[0] == 1


def test_lookup_table_majority_unseen_default_and_balanced():
    p = np.array([[0, 0, 1, 1, 1]] * 4, dtype=np.uint8)           # one pattern, seen 4 times
    q = np.array([[1, 1, 1, 1, 1]] * 6, dtype=np.uint8)           # another pattern, always hold
    w = np.concatenate([p, q])
    y = np.array([-1, 0, 0, 0] + [0] * 6)                         # pattern p: 3 hold, 1 early
    table = fit_lookup_table(w, y)
    assert table[pattern_index(p)[0]] == 0                        # plain majority says hold
    assert table[0] == 0                                          # a pattern never seen defaults to hold
    balanced = fit_lookup_table(w, y, balanced=True)
    assert balanced[pattern_index(p)[0]] == -1                    # the lone early example outweighs 3 common holds
    assert predict_lookup(table, p).tolist() == [0, 0, 0, 0]


def test_lookup_table_is_a_ceiling_on_its_own_training_data():
    w, y = make_split("train", 20_000, index=0)
    table = fit_lookup_table(w, y)
    best = accuracy(y, predict_lookup(table, w))
    assert best >= accuracy(y, predict_transition_rule(w))
    assert best >= accuracy(y, predict_always_hold(w))


def test_transition_rule_is_perfect_on_clean_data_and_worse_on_heavy():
    wc, yc = make_split("test", 5000, index=0, condition=CONDITIONS["clean"])
    wh, yh = make_split("test", 5000, index=2, condition=CONDITIONS["heavy"])
    assert accuracy(yc, predict_transition_rule(wc)) == 1.0
    assert accuracy(yh, predict_transition_rule(wh)) < 0.95


def test_evaluate_methods_structure():
    slices = {"clean": make_split("test", 600, index=0, condition=CONDITIONS["clean"])}
    methods = {"hold": predict_always_hold, "rule": predict_transition_rule}
    res = evaluate_methods(methods, slices)
    assert set(res) == {"clean"} and set(res["clean"]) == {"hold", "rule"}
    assert res["clean"]["rule"]["accuracy"] == 1.0
    assert res["clean"]["hold"]["recall_early_hold_late"][0] == 0.0       # always-hold never catches an early window