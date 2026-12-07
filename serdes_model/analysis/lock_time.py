"""Lock time from the telemetry traces.

lock_time_ui      : what the hardware can see: first UI where the lock flag rises and then stays high
                    for stable_window UIs. None if it never does.
true_lock_time_ui : what only the model can see: first UI after which |true phase error| stays below tol.
Hardware counterpart: lock-time metric from telemetry timestamps.
"""
import numpy as np


def lock_time_ui(lock_flags: np.ndarray, stable_window: int = 64):
    run = 0
    for i, flag in enumerate(np.asarray(lock_flags, dtype=bool)):
        run = run + 1 if flag else 0
        if run >= stable_window:
            return i - stable_window + 1
    return None


def true_lock_time_ui(true_err_ui: np.ndarray, tol_ui: float = 0.05, min_tail: int = 64):
    err = np.abs(np.asarray(true_err_ui, dtype=float))
    bad = np.flatnonzero(err >= tol_ui)
    first_good = 0 if bad.size == 0 else int(bad[-1]) + 1
    return first_good if len(err) - first_good >= min_tail else None


def summarize(lock_times) -> dict:
    """Median / 95th percentile / max over many runs; runs that never locked count as failures."""
    ok = np.array([t for t in lock_times if t is not None], dtype=float)
    out = {"runs": len(lock_times), "failed": len(lock_times) - len(ok)}
    if len(ok):
        out.update(median=float(np.median(ok)), p95=float(np.percentile(ok, 95)), max=float(ok.max()))
    return out
