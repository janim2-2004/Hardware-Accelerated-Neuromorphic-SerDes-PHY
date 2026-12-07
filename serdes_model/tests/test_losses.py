"""Tests for serdes_model/training/losses.py.

Drop this file in serdes_model/tests/ and run:  pytest serdes_model/tests/test_losses.py -v
Needs torch (the whole file is skipped if it is missing). Every expected number below was worked out by hand:

    class weights  c = [2.0, 0.5, 2.0] for labels (-1, 0, +1)
    y = [-2, 2, 0.4, -0.6],  t = [-1, -1, 0, +1]
    clipped y = [-1, 1, 0.4, -0.6]  ->  errors [0, 2, 0.4, -1.6]
    weighted squared errors [0, 8, 0.08, 5.12]  ->  mean = 13.2 / 4 = 3.3
"""
import numpy as np
import pytest

torch = pytest.importorskip("torch")

from serdes_model.training.losses import (  # noqa: E402
    WeightedMSE, clip_straight_through, inverse_frequency_weights)

W = [2.0, 0.5, 2.0]
Y = [-2.0, 2.0, 0.4, -0.6]
T = [-1, -1, 0, 1]


def _loss_and_grad(clip, y=Y, t=T, w=W):
    yt = torch.tensor(y, requires_grad=True)
    loss = WeightedMSE(w, clip_output=clip)(yt, torch.tensor(t, dtype=torch.int8))
    loss.backward()
    return loss.item(), yt.grad.numpy()


# --- class weights (numpy) -----------------------------------------------------------------------------------
def test_weights_give_every_class_the_same_total():
    labels = np.array([-1] * 10 + [0] * 70 + [1] * 20)
    w = inverse_frequency_weights(labels)
    assert np.allclose(w, [100 / 30, 100 / 210, 100 / 60])
    counts = np.array([10, 70, 20])
    assert np.allclose(w * counts, 100 / 3)                       # each class contributes N/3 in total
    assert np.isclose((w * counts).sum() / 100, 1.0)              # average weight per window is 1


def test_rarer_class_gets_larger_weight():
    w = inverse_frequency_weights(np.array([-1, 0, 0, 0, 1, 1]))
    assert w[1] < w[2] < w[0]                                     # most common (hold) has the smallest weight


def test_weights_reject_bad_labels_and_missing_classes():
    with pytest.raises(ValueError):
        inverse_frequency_weights(np.array([-1, 0, 2]))           # 2 is not a label
    with pytest.raises(ValueError):
        inverse_frequency_weights(np.array([0, 0, 1]))            # no early examples


# --- the loss value ------------------------------------------------------------------------------------------
def test_hand_worked_loss_with_clipping():
    loss, _ = _loss_and_grad(clip=True)
    assert loss == pytest.approx(3.3, abs=1e-5)


def test_hand_worked_loss_without_clipping():
    loss, _ = _loss_and_grad(clip=False)
    assert loss == pytest.approx(6.3, abs=1e-5)


def test_perfect_output_has_zero_loss():
    for clip in (True, False):
        loss, _ = _loss_and_grad(clip, y=[-1.0, 0.0, 1.0, 0.0], t=[-1, 0, 1, 0])
        assert loss == pytest.approx(0.0, abs=1e-7)


def test_correct_decisions_cost_nothing_when_clipped():
    # The hand-set network fires both neurons of the right group: y = 2t. Decisions are all correct.
    t = [-1, 0, 0, 1]
    y = [2.0 * v for v in t]
    w = inverse_frequency_weights(np.array(t, dtype=np.int8))     # [4/3, 2/3, 4/3]
    clipped = WeightedMSE(w, clip_output=True)(torch.tensor(y), torch.tensor(t, dtype=torch.int8)).item()
    raw = WeightedMSE(w, clip_output=False)(torch.tensor(y), torch.tensor(t, dtype=torch.int8)).item()
    assert clipped == pytest.approx(0.0, abs=1e-7)
    assert raw == pytest.approx(2.0 / 3.0, abs=1e-6)              # the penalty clipping removes


def test_class_weight_scales_that_class():
    # Same errors, but the weight on label +1 doubles (2 -> 4). Only sample 3 has that label; its weighted
    # error was 2 * 1.6^2 = 5.12 and becomes 10.24, so the batch mean rises by 5.12 / 4 = 1.28.
    base, _ = _loss_and_grad(clip=True, w=[2.0, 0.5, 2.0])
    heavier, _ = _loss_and_grad(clip=True, w=[2.0, 0.5, 4.0])
    assert heavier - base == pytest.approx(5.12 / 4, abs=1e-5)


# --- gradients -----------------------------------------------------------------------------------------------
def test_gradient_with_straight_through_clip():
    # grad_i = 2 * c(t_i) * (clip(y_i) - t_i) / N
    _, grad = _loss_and_grad(clip=True)
    assert np.allclose(grad, [0.0, 2.0, 0.1, -1.6], atol=1e-6)


def test_confidently_wrong_output_still_gets_a_gradient():
    # y = +2 but the label is -1. A plain clamp would give this sample gradient 0 and it would never be fixed.
    _, grad = _loss_and_grad(clip=True)
    assert grad[1] > 0                                            # positive gradient -> gradient descent lowers y


def test_plain_clamp_would_have_zero_gradient_there():
    # Documents WHY clip_straight_through exists.
    yt = torch.tensor(Y, requires_grad=True)
    t = torch.tensor(T)
    w = torch.tensor(W)
    (w[t + 1] * (torch.clamp(yt, -1, 1) - t) ** 2).mean().backward()
    assert yt.grad[1].item() == 0.0


def test_gradient_without_clip():
    _, grad = _loss_and_grad(clip=False)
    assert np.allclose(grad, [-1.0, 3.0, 0.1, -1.6], atol=1e-6)


def test_clip_straight_through_forward_and_backward():
    y = torch.tensor([-3.0, -1.0, 0.25, 1.0, 5.0], requires_grad=True)
    out = clip_straight_through(y)
    assert out.tolist() == [-1.0, -1.0, 0.25, 1.0, 1.0]           # forward: clipped, exactly
    out.sum().backward()
    assert y.grad.tolist() == [1.0, 1.0, 1.0, 1.0, 1.0]           # backward: identity, even outside [-1, 1]


# --- module behaviour ----------------------------------------------------------------------------------------
def test_class_weights_are_not_learnable():
    loss_fn = WeightedMSE(W)
    assert list(loss_fn.parameters()) == []                       # the optimizer must never touch them
    assert "w" in dict(loss_fn.named_buffers())


def test_accepts_int8_labels_as_produced_by_splits():
    # make_split returns labels as int8
    loss = WeightedMSE(W)(torch.tensor(Y), torch.tensor(T, dtype=torch.int8))
    assert loss.item() == pytest.approx(3.3, abs=1e-5)


def test_rejects_bad_inputs():
    with pytest.raises(ValueError):
        WeightedMSE([1.0, 1.0])                                   # needs three weights
    loss_fn = WeightedMSE(W)
    with pytest.raises(ValueError):
        loss_fn(torch.zeros(3), torch.zeros(4, dtype=torch.int8))  # shape mismatch
    with pytest.raises(ValueError):
        loss_fn(torch.zeros(2), torch.tensor([0, 2], dtype=torch.int8))  # label 2 is invalid