"""Plot helpers: BER vs. impairment, lock transient, jitter-tolerance mask, SNN-vs-baseline overlays.

Responsibility: small matplotlib wrappers that draw onto a caller-supplied Axes (or make one), so
several curves (e.g. baseline vs SNN) can be overlaid on the same plot.
"""
import numpy as np


def plot_ber_vs_impairment(x, ber, xlabel: str, label: str = "", ax=None, floor: float | None = None,
                           logx: bool = False):
    """BER on a log axis against one swept impairment.

    A BER of exactly 0 cannot be drawn on a log axis, so zeros are drawn at `floor` (use about
    0.5 / bits_compared, the smallest rate the run could resolve) with open markers, meaning "no errors seen".
    Returns the Axes.
    """
    import matplotlib.pyplot as plt
    if ax is None:
        _, ax = plt.subplots()
    x, ber = np.asarray(x, dtype=float), np.asarray(ber, dtype=float)
    floor = floor if floor else 1e-6
    nonzero = ber > 0
    ax.semilogy(x[nonzero], ber[nonzero], "o-", label=label or None)
    if (~nonzero).any():
        ax.semilogy(x[~nonzero], np.full((~nonzero).sum(), floor), "o", mfc="none", color="gray",
                    label="no errors seen" if label else None)
    if logx:
        ax.set_xscale("log")
    ax.set_xlabel(xlabel)
    ax.set_ylabel("BER")
    ax.grid(True, which="both", alpha=0.3)
    return ax


def plot_lock_transient(traces: dict, ax=None, label: str = ""):
    """True phase error (UI), DCO phase (UI) and the lock flag against UI. The main debugging plot.
    Returns the Axes (lock flag drawn on a twin axis)."""
    import matplotlib.pyplot as plt
    if ax is None:
        _, ax = plt.subplots(figsize=(8, 4))
    k = np.arange(len(traces["true_err_ui"]))
    ax.plot(k, traces["true_err_ui"], label=f"{label} true phase error".strip())
    ax.plot(k, traces["phase_ui"], alpha=0.6, label=f"{label} sampling phase".strip())
    ax.axhline(0, color="gray", lw=0.5)
    ax.set_xlabel("UI")
    ax.set_ylabel("UI")
    ax2 = ax.twinx()
    ax2.fill_between(k, 0, np.asarray(traces["lock"], dtype=float), color="green", alpha=0.15, step="post")
    ax2.set_ylim(0, 1.05)
    ax2.set_yticks([0, 1], ["unlocked", "locked"])
    ax.legend(loc="upper right")
    ax.grid(True, alpha=0.3)
    return ax


def plot_tolerance_mask(freqs_hz, max_amp_uipp, label: str, ax=None, target_uipp: float | None = 0.2):
    """Jitter-tolerance mask: max SJ amplitude (UIpp) against SJ frequency, log-log. Overlay detectors by
    passing the same ax. Draws the target as a dashed line."""
    import matplotlib.pyplot as plt
    if ax is None:
        _, ax = plt.subplots()
    ax.loglog(freqs_hz, max_amp_uipp, "o-", label=label)
    if target_uipp:
        ax.axhline(target_uipp, ls="--", color="red", lw=1, label=f"target {target_uipp} UIpp")
    ax.set_xlabel("SJ frequency (Hz)")
    ax.set_ylabel("tolerated SJ (UIpp)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend()
    return ax
