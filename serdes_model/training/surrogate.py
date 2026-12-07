"""
Surrogate-gradient spike function.

Purpose: the firing step (spike if v >= threshold) has zero slope everywhere except at the threshold, so
backpropagation gets no learning signal through it. This keeps the hard step in the forward pass (so the
network that trains is the network that is deployed) and substitutes a smooth bump in the backward pass only.

Backward slope (fast sigmoid):  1 / (1 + k * |x|)^2   with x = v - threshold; larger k = sharper bump.
"""
import torch


class FastSigmoidSpike(torch.autograd.Function):
    @staticmethod
    def forward(ctx, x, k):
        ctx.save_for_backward(x)
        ctx.k = k
        return (x >= 0).to(x.dtype)

    @staticmethod
    def backward(ctx, grad_output):
        (x,) = ctx.saved_tensors
        slope = 1.0 / (1.0 + ctx.k * x.abs()) ** 2
        return grad_output * slope, None          # no gradient for k


def spike_fn(x: torch.Tensor, k: float = 25.0) -> torch.Tensor:
    "Spike (1.0) where x >= 0, with the surrogate gradient on the way back."
    return FastSigmoidSpike.apply(x, k)