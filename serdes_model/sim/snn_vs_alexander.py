"""SNN phase detector vs the Alexander baseline in the same closed loop, on the three baseline plots (overlaid):
    1. lock time distribution (coarse+MMCM and MMCM-only, PSCLK 200 MHz, ideal channel)
    2. jitter tolerance (coarse+MMCM)
    3. BER vs random jitter (coarse+MMCM)

    python -m serdes_model.sim.snn_vs_alexander results/snn_vs_alexander [--quick]

Same loop, same loop filter, same DCO; only the detector in the PhaseDetector slot changes.
Detectors: Alexander, SNN with the hand-set weights (identical decisions to Samer's run1), SNN run2 (trained
from random weights). Writes one CSV per study with a "detector" column, three overlaid PNGs and summary.csv.
"""
import os
import sys
import time
from dataclasses import replace

import numpy as np

from serdes_model.analysis.ber import ber_from_margin
from serdes_model.analysis.jitter_tolerance import jitter_tolerance, link_passes
from serdes_model.cdr.pd_alexander import AlexanderPD
from serdes_model.cdr.pd_snn import SNNPD
from serdes_model.config import LinkConfig
from serdes_model.sim.cdr_baseline import SCHEMES, ber_vs_rj, lock_time_study, sigma_for_ber, write_csv

DETECTORS = {
    "Alexander": AlexanderPD,
    "SNN hand-set (= run1)": lambda: SNNPD(preset="handset"),
    "SNN trained (run2)": lambda: SNNPD(preset="run2"),
}
COLORS = {"Alexander": "#1f77b4", "SNN hand-set (= run1)": "#ff7f0e", "SNN trained (run2)": "#2ca02c"}


def main(out_dir="results/snn_vs_alexander", quick=False, detectors=DETECTORS):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    os.makedirs(out_dir, exist_ok=True)
    base = LinkConfig()
    t0 = time.time()
    summary = {name: {"detector": name} for name in detectors}

    # ---------------- 1. Lock time ----------------
    n_runs = 20 if quick else 100
    rows, dists = [], {}
    for name, factory in detectors.items():
        for scheme, kw in SCHEMES.items():
            cfg = replace(base, **kw)
            flag, true, flist, _ = lock_time_study(cfg, factory, n_runs=n_runs)
            rows.append({"detector": name, "scheme": scheme, **{f"flag_{k}": v for k, v in flag.items()}})
            dists[(name, scheme)] = flist
            summary[name][f"lock_max_ui_{scheme}"] = flag.get("max")
            summary[name][f"lock_median_ui_{scheme}"] = flag.get("median")
            summary[name][f"lock_failed_{scheme}"] = flag["failed"]
            print(f"[lock] {name:22s} {scheme:12s} {flag}")
    write_csv(os.path.join(out_dir, "lock_time.csv"), rows)

    fig, ax = plt.subplots(figsize=(8, 4.8))
    for (name, scheme), flist in dists.items():
        ok = np.sort([t for t in flist if t is not None])
        ax.plot(ok, np.arange(1, len(ok) + 1) / len(flist), drawstyle="steps-post", color=COLORS.get(name),
                ls="-" if scheme == "coarse+MMCM" else "--", label=f"{name}, {scheme}")
    ax.axvline(1000, ls=":", color="red", lw=1, label="target 1000 UI")
    ax.set_xlabel("lock time by flag (UI)")
    ax.set_ylabel(f"fraction of {n_runs} random start phases locked")
    ax.set_title("Lock time: SNN vs Alexander (ideal channel, PSCLK 200 MHz)")
    ax.grid(True, alpha=0.3)
    ax.legend(loc="lower right", fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "lock_time_cdf.png"), dpi=150)
    plt.close(fig)
    print(f"  ({time.time() - t0:.0f} s)")

    # ---------------- 2. BER vs RJ ----------------
    sigmas = [0.04, 0.06, 0.08, 0.10, 0.12, 0.14] if quick else [0.03, 0.04, 0.05, 0.06, 0.07, 0.08, 0.09,
                                                                 0.10, 0.11, 0.12, 0.13, 0.14, 0.16]
    n_ber = 50_000 if quick else 300_000
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    xs = np.linspace(0.02, 0.18, 200)
    ber_all = []
    for name, factory in detectors.items():
        r = ber_vs_rj(base, factory, sigmas, n_ber)
        ber_all += [{"detector": name, **x} for x in r]
        margin = float(np.median([x["margin_ui"] for x in r if x["rj_sigma_ui"] <= 0.1]))
        s9 = sigma_for_ber(1e-9, margin)
        summary[name]["locked_margin_ui"] = round(margin, 4)
        summary[name]["rj_sigma_for_ber_1e-9"] = round(s9, 4)
        print(f"[ber] {name:22s} margin {margin:.3f} UI -> BER 1e-9 at RJ <= {s9:.4f} UI rms; measured: "
              + ", ".join(f"{x['rj_sigma_ui']:.2f}:{x['errors']}" for x in r))
        c = COLORS.get(name)
        ax.semilogy(xs, [ber_from_margin(margin, s) for s in xs], "--", lw=1, color=c)
        meas = [(x["rj_sigma_ui"], x["ber_measured"]) for x in r if x["errors"] > 0]
        zero = [(x["rj_sigma_ui"], 0.5 / x["bits_compared"]) for x in r if x["errors"] == 0]
        if meas:
            ax.semilogy(*zip(*meas), "o", color=c, label=f"{name} (margin {margin:.2f} UI)")
        if zero:
            ax.semilogy(*zip(*zero), "o", mfc="none", color=c)
        ax.axvline(s9, ls=":", color=c, lw=1)
    write_csv(os.path.join(out_dir, "ber_vs_rj.csv"), ber_all)
    ax.axhline(1e-9, ls="--", color="red", lw=1, label="target 1e-9")
    ax.set_ylim(1e-15, 1)
    ax.set_xlabel("RJ sigma (UI rms)")
    ax.set_ylabel("BER")
    ax.set_title("BER vs random jitter (dots measured, dashed = extrapolated,\n"
                 f"open = no errors in {n_ber:,} bits, dotted = 1e-9 crossing)", fontsize=10)
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(fontsize=8, loc="lower right")
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "ber_vs_rj.png"), dpi=150)
    plt.close(fig)
    print(f"  ({time.time() - t0:.0f} s)")

    # ---------------- 3. Jitter tolerance (coarse+MMCM) ----------------
    freqs = np.logspace(3, 7, 5 if quick else 9)
    cfg = replace(base, **SCHEMES["coarse+MMCM"])
    jtol_rows = []
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    for name, factory in detectors.items():
        passes = link_passes(cfg, factory, n_bits_after_lock=20_000 if quick else 100_000)
        f, a = jitter_tolerance(passes, freqs, iters=5 if quick else 8)
        jtol_rows += [{"detector": name, "freq_hz": x, "max_uipp": y} for x, y in zip(f, a)]
        summary[name]["jtol_min_uipp"] = round(float(a.min()), 3)
        print(f"[jtol] {name:22s} " + ", ".join(f"{x:.0f} Hz: {y:.3f}" for x, y in zip(f, a)))
        ax.loglog(f, a, "o-", color=COLORS.get(name), label=name)
        print(f"  ({time.time() - t0:.0f} s)")
    write_csv(os.path.join(out_dir, "jtol.csv"), jtol_rows)
    ax.axhline(0.2, ls="--", color="red", lw=1, label="target 0.2 UIpp")
    ax.set_xlabel("SJ frequency (Hz)")
    ax.set_ylabel("tolerated SJ (UIpp)")
    ax.set_title("Jitter tolerance (coarse+MMCM, zero errors, RJ floor 0.01 UI)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, "jtol.png"), dpi=150)
    plt.close(fig)

    write_csv(os.path.join(out_dir, "summary.csv"), list(summary.values()))
    print(f"done in {time.time() - t0:.0f} s; files in {out_dir}")
    return summary


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0] if args else "results/snn_vs_alexander", quick="--quick" in sys.argv)
