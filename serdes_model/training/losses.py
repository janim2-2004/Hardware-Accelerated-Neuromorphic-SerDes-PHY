"""
Loss for the SNN phase detector.

Purpose: turn "how wrong is the network?" into one number that training tries to shrink (see train.py).
For each window the decoder gives a soft output y and the data generator gives the true label t in {-1, 0, +1}
(-1 = sampling early, 0 = hold, +1 = sampling late). The loss over a batch of N windows is

    L = (1/N) * sum_n  c(t_n) * (clip(y_n, -1, +1) - t_n)^2

It is a squared error with two additions, each fixing a specific problem:

1. Class weights c(t).
   About half of all windows carry no timing information, so their label is hold (0). With no weighting, hold
   windows dominate the loss and "always say hold" scores deceptively well. We use c(t) = N / (3 * n_t), where
   n_t is how many windows have label t. Then every class contributes the same total weight (N/3) however
   common it is, and the average weight per window is exactly 1.

2. Clipping the output to [-1, +1].
   The decoder returns (late spikes) - (early spikes). With two neurons per group, a correct early window gives
   y = -2 while its label is -1. A plain squared error would charge a penalty for a decision that is already
   right, and training would drag the weights away from the working hand-set solution (measured: the hand-set
   network is 100% accurate, yet its unclipped loss is 0.667 on clean data). Clipping makes the loss judge the
   same value the deployed detector outputs, clip(y, -1, +1).

   The clip is "straight-through": the forward value is clipped, but the backward pass treats the clip as if it
   were not there (gradient 1). A plain clamp would give 0 gradient to every output outside [-1, +1], including
   confidently wrong ones such as y = +2 when the label is -1, so those would never get corrected.

Set clip_output=False to see the unclipped behaviour for comparison.
"""
import numpy as np
import torch
import torch.nn as nn

CLASSES = (-1, 0, 1)        # label values; class index = label + 1


def inverse_frequency_weights(labels) -> np.ndarray:
    """
    Class weights for labels (-1, 0, +1), in that order: c(t) = N / (3 * n_t).

    Rarer class -> larger weight. Raises if a label is outside {-1, 0, +1} or a class has no examples
    (that means the data generator has a bug, and a weight for an empty class would be meaningless).
    """
    labels = np.asarray(labels)
    if not np.isin(labels, CLASSES).all():
        raise ValueError(f"labels must be in {CLASSES}, got values {np.unique(labels).tolist()}")
    counts = np.array([(labels == c).sum() for c in CLASSES], dtype=float)
    missing = [c for c, n in zip(CLASSES, counts) if n == 0]
    if missing:
        raise ValueError(f"no examples with label(s) {missing}: cannot compute class weights")
    return labels.size / (len(CLASSES) * counts)


def clip_straight_through(y: torch.Tensor, low: float = -1.0, high: float = 1.0) -> torch.Tensor:
    """
    Forward value: clip(y, low, high).  Backward: gradient 1 everywhere (the clip is ignored).

    How it works: y - y.detach() is exactly 0 in the forward pass but carries the gradient of y, so adding it
    to the (gradient-free) clipped value gives the clipped number with the identity gradient.
    """
    return y.clamp(low, high).detach() + (y - y.detach())


class WeightedMSE(nn.Module):
    """
    Class-weighted squared error between the decoder output y and the label (see module docstring).

    class_weights: three numbers, for labels (-1, 0, +1) in that order (use inverse_frequency_weights).
    They are stored as a buffer, not a parameter, so the optimizer never changes them.
    """

    def __init__(self, class_weights, clip_output: bool = True):
        super().__init__()
        w = torch.as_tensor(np.asarray(class_weights), dtype=torch.float32)
        if w.shape != (len(CLASSES),):
            raise ValueError(f"class_weights must have {len(CLASSES)} entries (labels -1, 0, +1), got shape {tuple(w.shape)}")
        self.register_buffer("w", w)
        self.clip_output = clip_output

    def forward(self, y: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
        "y: soft decoder output [B] (float). target: true labels [B] in {-1, 0, +1} (any integer dtype)."
        if y.shape != target.shape:
            raise ValueError(f"y and target must have the same shape, got {tuple(y.shape)} and {tuple(target.shape)}")
        t = target.long()
        if t.numel() > 0 and (t.min() < -1 or t.max() > 1):
            raise ValueError("target labels must be in {-1, 0, +1}")
        if self.clip_output:
            y = clip_straight_through(y)
        err = y - t.to(y.dtype)
        return (self.w[t + 1] * err ** 2).mean()