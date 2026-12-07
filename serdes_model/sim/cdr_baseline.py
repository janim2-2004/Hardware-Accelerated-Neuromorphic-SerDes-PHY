"""Baseline characterisation of a detector in the closed loop: lock time, JTOL, frequency offset, BER vs RJ.

    python -m serdes_model.sim.cdr_baseline results/ [--quick]

Compares the default acquisition (coarse slot select + MMCM, PSCLK 200 MHz) with MMCM-only (no coarse select).
Writes CSV files and PNG plots into the output folder. Pass a different detector factory to compare (SNN later):
    main(out_dir, detector_factory=SNNPD, name="snn")
"""
import csv
import os
import sys
import time
from dataclasses import replace

import numpy as np

from serdes_model.analysis.ber import ber_from_margin
from serdes_model.analysis.jitter_tolerance import jitter_tolerance, link_passes
from serdes_model.analysis.lock_time import lock_time_ui, summarize, true_lock_time_ui
from serdes_model.cdr.cdr_loop import CDRLoop, expected_shift_ui
from serdes_model.cdr.pd_alexander import AlexanderPD
from serdes_model.channel.chain import build_channel
from serdes_model.config import LinkConfig
from serdes_model.sim.link import run_link
from serdes_model.tx.prbs import PRBS
from serdes_model.tx.serializer import serialize

# The two acquisition schemes being compared. "default" is what the RTL will build.
SCHEMES = {
    "coarse+MMCM": dict(coarse_select=True),
    "MMCM-only": dict(coarse_select=False),
}


def lock_time_study(cfg, detector_factory, n_runs=100, n_ui=4000, seed=0):
    """Lock time over n_runs random start phases. Returns (flag_summary, true_summary, flag_list, true_list)."""
    rng = np.random.default_rng(seed)
    edges = build_channel(cfg).apply(serialize(PRBS(cfg.prbs_order).next_bits(n_ui + 4), cfg.ui_s))
    flag, true = [], []
    for start in rng.uniform(0, 1, n_runs):
        tr = CDRLoop(cfg, detector_factory()).run(edges, n_ui, init_phase_ui=start,
                                                  shift_ui=expected_shift_ui(cfg, n_ui))
        flag.append(lock_time_ui(tr["lock"], cfg.lock_window_ui))
        true.append(true_lock_time_ui(tr["true_err_ui"]))
    return summarize(flag), summarize(true), flag, true


def ppm_sweep(cfg, detector_factory, ppms, n_bits=20_000):
    """Lock + zero errors at each frequency offset. Returns rows and the largest ppm before the first failure."""
    rows, best, failed = [], 0.0, False
    for ppm in ppms:
        r = run_link(replace(cfg, freq_offset_ppm=ppm), detector=detector_factory(), n_bits=n_bits)
        ok = bool(r["locked"] and r["errors"] == 0)
        rows.append({"ppm": ppm, "locked": r["locked"], "lock_time_ui": r["lock_time_ui"],
                     "errors": r["errors"], "bits_compared": r["bits_compared"],
                     "dco_dropped": r["traces"]["dco_dropped"], "pass": ok})
        if ok and not failed:
            best = ppm
        failed = failed or not ok
    return rows, best


def ber_vs_rj(cfg, detector_factory, sigmas, n_bits):
    """Measured closed-loop BER at each RJ sigma, plus the Q-function extrapolation from the measured margin.

    margin = 0.5 UI minus the mean |true phase error| after lock: how far the data sample (slot2) sits from
    the nearest edge on average. That margin goes into ber_from_margin for the extrapolated value.
    """
    rows = []
    for s in sigmas:
        r = run_link(replace(cfg, rj_sigma_ui=s), detector=detector_factory(), n_bits=n_bits)
        lt = r["lock_time_ui"] if r["lock_time_ui"] is not None else n_bits // 2
        offset = float(np.mean(np.abs(r["traces"]["true_err_ui"][lt:])))
        margin = 0.5 - offset
        rows.append({"rj_sigma_ui": s, "locked": r["locked"], "errors": r["errors"],
                     "bits_compared": r["bits_compared"], "ber_measured": r["ber"],
                     "mean_abs_phase_err_ui": offset, "margin_ui": margin,
                     "ber_extrapolated": ber_from_margin(margin, s)})
    return rows


def sigma_for_ber(target=1e-9, margin_ui=0.5):
    """RJ sigma at which the extrapolated BER reaches target (bisection on ber_from_margin)."""
    lo, hi = 1e-3, 0.5
    for _ in range(60):
        mid = 0.5 * (lo + hi)
        lo, hi = (mid, hi) if ber_from_margin(margin_ui, mid) < target else (lo, mid)
    return lo


def write_csv(path, rows):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)


def _fmt(d):
    return ", ".join(f"{k}={v:.0f}" if isinstance(v, float) else f"{k}={v}" for k, v in d.items())


def main(out_dir="results", quick=False, detector_factory=AlexanderPD, name="alexander"):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from serdes_model.analysis.plots import plot_tolerance_mask

    os.makedirs(out_dir, exist_ok=True)
    base = LinkConfig()                      # coarse select on, PSCLK 200 MHz
    t0 = time.time()
    summary = {}

    # ---------------- 1. Lock time: coarse+MMCM vs MMCM-only, PSCLK 100 / 200 MHz ----------------
    n_runs = 20 if quick else 100
    rows, dists = [], {}
    for scheme, kw in SCHEMES.items():
        for ps in (200e6, 100e6):
            cfg = replace(base, ps_clk_hz=ps, **kw)
            flag, true, flist, tlist = lock_time_study(cfg, detector_factory, n_runs=n_runs)
            rows.append({"scheme": scheme, "ps_clk_mhz": ps / 1e6,
                         **{f"flag_{k}": v for k, v in flag.items()},
                         **{f"true_{k}": v for k, v in true.items()}})
            dists[(scheme, ps)] = (flist, tlist)
            print(f"[lock time] {scheme:12s} PSCLK {ps / 1e6:.0f} MHz  flag: {_fmt(flag)}  |  true: {_fmt(true)}")
    write_csv(os.path.join(out_dir, f"{name}_lock_time.csv"), rows)
    summary["lock_time"] = rows

    fig, ax = plt.subplots(figsize=(8, 4.5))
    for (scheme, ps), (flist, _) in dists.items():
        ok = np.sort([t for t in flist if t is not None])
        ax.plot(ok, np.arange(1, len(ok) + 1) / len(flist), drawstyle="steps-post",
                label=f"{scheme}, PSCLK {ps / 1e6:.0f} MHz")
    ax.axvline(1000, ls="--", color="red", lw=1, label="target 1000 UI")
    ax.set_xlabel("lock time by flag (UI)")
    ax.set_ylabel(f"fraction of {n_runs} random start phases locked")
    ax.set_title(f"{name}: lock time distribution (ideal channel)")
    ax.grid(True, alpha=0.3)
    ax.legend(loc="lower right")
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, f"{name}_lock_time_cdf.png"), dpi=150)
    plt.close(fig)

    print(f"  ({time.time() - t0:.0f} s)")

    # ---------------- 2. Frequency offset (numbers only: CSV + console) ----------------
    ppms = [0, 50, 100, 150, 200, 250, 275, 300, 350, 400]
    ppm_rows = []
    for scheme, kw in SCHEMES.items():
        r, best = ppm_sweep(replace(base, **kw), detector_factory, ppms, n_bits=20_000)
        ppm_rows += [{"scheme": scheme, **x} for x in r]
        summary[f"max_ppm_{scheme}"] = best
        detail = ", ".join("%s:%s" % (x["ppm"], "ok" if x["pass"] else "FAIL") for x in r)
        print(f"[ppm] {scheme:12s} max trackable = {best} ppm  ({detail})")
    write_csv(os.path.join(out_dir, f"{name}_ppm.csv"), ppm_rows)
    print(f"  ({time.time() - t0:.0f} s)")

    # ---------------- 3. BER vs RJ, measured and extrapolated ----------------
    sigmas = [0.06, 0.08, 0.10, 0.12, 0.14, 0.16] if quick else [0.05, 0.06, 0.07, 0.08, 0.09, 0.10, 0.11,
                                                                0.12, 0.13, 0.14, 0.16]
    n_ber = 50_000 if quick else 300_000
    ber_rows = ber_vs_rj(base, detector_factory, sigmas, n_ber)
    write_csv(os.path.join(out_dir, f"{name}_ber_vs_rj.csv"), ber_rows)
    for x in ber_rows:
        print(f"[ber] sigma {x['rj_sigma_ui']:.2f} UI: measured {x['errors']}/{x['bits_compared']} = "
              f"{x['ber_measured']:.2e}, extrapolated {x['ber_extrapolated']:.2e} "
              f"(margin {x['margin_ui']:.3f} UI)")
    margin = float(np.median([x["margin_ui"] for x in ber_rows if x["rj_sigma_ui"] <= 0.1]))
    s_1e9 = sigma_for_ber(1e-9, margin)
    summary["sigma_for_1e-9"] = s_1e9
    print(f"[ber] median locked margin {margin:.3f} UI -> BER 1e-9 at RJ sigma <= {s_1e9:.4f} UI rms")

    fig, ax = plt.subplots(figsize=(7, 4.5))
    xs = np.linspace(0.03, 0.18, 200)
    ax.semilogy(xs, [ber_from_margin(margin, s) for s in xs], "k--", lw=1,
                label=f"extrapolated Q({margin:.3f}/sigma)")
    meas = [(x["rj_sigma_ui"], x["ber_measured"]) for x in ber_rows if x["errors"] > 0]
    zero = [(x["rj_sigma_ui"], 0.5 / x["bits_compared"]) for x in ber_rows if x["errors"] == 0]
    if meas:
        ax.semilogy(*zip(*meas), "o", label=f"measured, closed loop ({n_ber:,} bits)")
    if zero:
        ax.semilogy(*zip(*zero), "o", mfc="none", color="gray", label="no errors seen (plotted at 0.5/bits)")
    ax.axhline(1e-9, ls="--", color="red", lw=1, label="target 1e-9")
    ax.axvline(s_1e9, ls=":", color="red", lw=1)
    ax.set_ylim(1e-15, 1)
    ax.set_xlabel("RJ sigma (UI rms)")
    ax.set_ylabel("BER")
    ax.set_title(f"{name}: BER vs random jitter (coarse+MMCM, PSCLK 200 MHz)")
    ax.grid(True, which="both", alpha=0.3)
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out_dir, f"{name}_ber_vs_rj.png"), dpi=150)
    plt.close(fig)
    print(f"  ({time.time() - t0:.0f} s)")

    # ---------------- 4. Jitter tolerance, both schemes ----------------
    freqs = np.logspace(3, 7, 5 if quick else 9)
    jtol_rows, masks = [], {}
    for scheme, kw in SCHEMES.items():
        passes = link_passes(replace(base, **kw), detector_factory,
                             n_bits_after_lock=20_000 if quick else 100_000)
        f, a = jitter_tolerance(passes, freqs, iters=5 if quick else 8)
        masks[scheme] = (f, a)
        jtol_rows += [{"scheme": scheme, "freq_hz": x, "max_uipp": y} for x, y in zip(f, a)]
        print(f"[jtol] {scheme:12s} " + ", ".join(f"{x:.0f} Hz: {y:.3f}" for x, y in zip(f, a)))
        print(f"  ({time.time() - t0:.0f} s)")
    write_csv(os.path.join(out_dir, f"{name}_jtol.csv"), jtol_rows)
    ax = None
    for i, (scheme, (f, a)) in enumerate(masks.items()):
        ax = plot_tolerance_mask(f, a, f"{name}, {scheme}", ax=ax, target_uipp=0.2 if i == 0 else None)
    ax.set_title(f"{name}: jitter tolerance (zero errors, RJ floor 0.01 UI)")
    ax.figure.tight_layout()
    ax.figure.savefig(os.path.join(out_dir, f"{name}_jtol.png"), dpi=150)
    plt.close(ax.figure)

    print(f"done in {time.time() - t0:.0f} s; files in {out_dir}")
    return summary


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    main(args[0] if args else "results", quick="--quick" in sys.argv)
