"""
Scoring: turns (true labels, predictions) into numbers, so the trained SNN and every baseline are scored the
same way on the same frozen test slices.

Why this file exists: validation loss during training says the network learned something. It does not say whether
that is good. Good has to be measured against alternatives, per condition, with metrics that cannot be fooled by
the fact that most windows are "hold".

Methods compared (each is just a function: windows [N, 5] uint8 -> decisions [N] in {-1, 0, +1}):
    always_hold          : never corrects anything. The accuracy to beat; its recall on early and late is zero.
    transition_rule      : early if the only transition is in gap B, late if the only one is in gap D, else hold.
                           This is the hand-set network written as plain code (the stand-in for cdr/pd_alexander.py).
    lookup_table         : for each of the 32 possible windows, the label that is most common in training data.
                           The best ANY classifier of these 5 samples can do (it is a ceiling, not a competitor).
                           Fitted two ways: for plain accuracy, and "balanced" (every class counts equally).
    trained SNNs         : checkpoints saved by train.py.

Metrics, per condition:
    accuracy      : fraction of windows decided correctly (dominated by the common hold class)
    balanced acc. : mean of the per-class recalls (early, hold, late), so rare classes count as much as hold
    recall e/h/l  : of the windows that truly are early / hold / late, how many were decided that way
    wrong-way     : fraction of ALL windows that are truly early but called late, or truly late but called early.
                    These steer a CDR the wrong way, so they are worse than a missed correction.

The test set is frozen: run this once per finished experiment, never tune against it.

Run from the repo root:
    python -m serdes_model.training.evaluate --ckpt handset=experiments/run1/best.pt random=experiments/run2/best.pt

Every run also saves the table as a CSV (one row per condition and method), by default to
experiments/eval_<date>_<time>.csv so earlier results are never overwritten. Choose the file with --csv PATH.

"""
import argparse
import csv
import json
from datetime import datetime
from pathlib import Path

import numpy as np

LABELS = (-1, 0, 1)
_BIT_WEIGHTS = np.array([16, 8, 4, 2, 1])
LUT_FIT_FIRST_STREAM = 100_000        # train-block stream indices used to fit the lookup table (training epochs use 0..)


# ---------------------------------------------------------------------------------------------- metrics

def accuracy(true, pred) -> float:
    return float(np.mean(np.asarray(true) == np.asarray(pred)))


def confusion_matrix(true, pred) -> np.ndarray:
    "Rows = true label (-1, 0, +1), columns = predicted label."
    true, pred = np.asarray(true), np.asarray(pred)
    return np.array([[np.sum((true == t) & (pred == p)) for p in LABELS] for t in LABELS])


def recalls(true, pred) -> np.ndarray:
    "Per-class recall (early, hold, late). NaN for a class that does not occur in `true`."
    cm = confusion_matrix(true, pred)
    totals = cm.sum(axis=1)
    return np.where(totals > 0, cm.diagonal() / np.maximum(totals, 1), np.nan)


def wrong_way_rate(true, pred) -> float:
    "Fraction of all windows that are truly early but decided late, or truly late but decided early."
    true, pred = np.asarray(true), np.asarray(pred)
    return float(np.mean(((true == -1) & (pred == 1)) | ((true == 1) & (pred == -1))))


def report(true, pred) -> dict:
    r = recalls(true, pred)
    return {"accuracy": accuracy(true, pred),
            "balanced_accuracy": float(np.nanmean(r)),
            "recall_early_hold_late": [None if np.isnan(x) else round(float(x), 4) for x in r],
            "wrong_way": wrong_way_rate(true, pred),
            "confusion": confusion_matrix(true, pred).tolist()}


# ---------------------------------------------------------------------------------------------- baselines

def predict_always_hold(windows) -> np.ndarray:
    return np.zeros(len(windows), dtype=np.int8)


def predict_transition_rule(windows) -> np.ndarray:
    "Early if the only transition is in gap B, late if the only one is in gap D, else hold (same as the hand-set net)."
    gaps = np.abs(np.diff(np.asarray(windows).astype(int), axis=1)).astype(bool)    # [N, 4]: A, B, C, D
    early = gaps[:, 1] & ~gaps[:, 3]
    late = gaps[:, 3] & ~gaps[:, 1]
    return np.where(early, -1, np.where(late, 1, 0)).astype(np.int8)


def pattern_index(windows) -> np.ndarray:
    "Each 5-bit window as an integer 0..31 (prev is the most significant bit)."
    return np.asarray(windows).astype(int) @ _BIT_WEIGHTS


def fit_lookup_table(windows, labels, balanced: bool = False) -> np.ndarray:
    """
    Best decision for each of the 32 patterns, learned by counting. Patterns never seen default to hold.

    balanced=False: pick the most common label for the pattern (maximizes plain accuracy).
    balanced=True : weight each label by 1 / (how common that class is overall), which maximizes balanced accuracy
                    and is closer to what the class-weighted training loss asks for.
    """
    idx, labels = pattern_index(windows), np.asarray(labels)
    counts = np.zeros((32, 3))
    for j, c in enumerate(LABELS):
        counts[:, j] = np.bincount(idx[labels == c], minlength=32)
    if balanced:
        counts = counts / np.maximum(counts.sum(axis=0), 1)
    table = (np.argmax(counts, axis=1) - 1).astype(np.int8)
    table[counts.sum(axis=1) == 0] = 0
    return table


def predict_lookup(table, windows) -> np.ndarray:
    return table[pattern_index(windows)]


# ---------------------------------------------------------------------------------------------- trained models

def load_checkpoint(path):
    "Rebuild the torch model saved by train.py and put it in eval mode."
    import torch
    from serdes_model.training.train import build_model
    ckpt = torch.load(path)
    model = build_model(ckpt["config"])
    model.load_state_dict(ckpt["state_dict"])
    model.eval()
    return model


def torch_predict(model, windows) -> np.ndarray:
    "Hard -1/0/+1 decisions from a torch model (round and clip the soft output, as the deployed detector would)."
    import torch
    model.eval()
    with torch.no_grad():
        y = model(torch.from_numpy(np.asarray(windows)))
    return torch.clamp(torch.round(y), -1, 1).to(torch.int8).numpy()


# ---------------------------------------------------------------------------------------------- running it

def evaluate_methods(methods: dict, slices: dict) -> dict:
    "methods = {name: predict_fn}, slices = {condition: (windows, labels)}  ->  results[condition][method] = report."
    return {cond: {name: report(labels, fn(windows)) for name, fn in methods.items()}
            for cond, (windows, labels) in slices.items()}


def format_results(results: dict) -> str:
    lines = []
    for cond, by_method in results.items():
        lines.append(f"\n{cond}")
        lines.append(f"  {'method':24s} {'acc':>6s} {'bal.acc':>8s}   recall early/hold/late   wrong-way")
        for name, r in by_method.items():
            rec = "/".join("  - " if x is None else f"{x:.2f}" for x in r["recall_early_hold_late"])
            lines.append(f"  {name:24s} {r['accuracy']:6.3f} {r['balanced_accuracy']:8.3f}   {rec:>22s}   {r['wrong_way']:.4f}")
    return "\n".join(lines)


CSV_COLUMNS = ["condition", "method", "n_windows", "accuracy", "balanced_accuracy",
               "recall_early", "recall_hold", "recall_late", "wrong_way"]


def results_to_rows(results: dict) -> list:
    "One flat row per (condition, method). A recall that does not exist (class absent from the slice) is left empty."
    rows = []
    for cond, by_method in results.items():
        for name, r in by_method.items():
            re_, rh, rl = r["recall_early_hold_late"]
            rows.append({"condition": cond, "method": name, "n_windows": int(np.sum(r["confusion"])),
                         "accuracy": round(r["accuracy"], 4), "balanced_accuracy": round(r["balanced_accuracy"], 4),
                         "recall_early": "" if re_ is None else re_, "recall_hold": "" if rh is None else rh,
                         "recall_late": "" if rl is None else rl, "wrong_way": round(r["wrong_way"], 4)})
    return rows


def write_csv(results: dict, path) -> Path:
    "Save the results table as a CSV that opens in Excel, pandas, etc. Creates the folder if needed."
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(results_to_rows(results))
    return path


def build_methods(train_streams: int, checkpoints: dict) -> dict:
    "Always-hold, the transition rule, two lookup tables fitted on fresh training streams, plus any checkpoints."
    from serdes_model.training.splits import make_split
    parts = [make_split("train", 20_000, index=LUT_FIT_FIRST_STREAM + i) for i in range(train_streams)]
    w = np.concatenate([p[0] for p in parts])
    y = np.concatenate([p[1] for p in parts])
    acc_table, bal_table = fit_lookup_table(w, y), fit_lookup_table(w, y, balanced=True)
    methods = {"always_hold": predict_always_hold,
               "transition_rule": predict_transition_rule,
               "lookup_table (acc)": lambda x: predict_lookup(acc_table, x),
               "lookup_table (balanced)": lambda x: predict_lookup(bal_table, x)}
    for name, path in checkpoints.items():
        model = load_checkpoint(path)
        methods[f"snn: {name}"] = lambda x, m=model: torch_predict(m, x)
    return methods


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ckpt", nargs="*", default=[], help="name=path/to/best.pt (any number)")
    ap.add_argument("--n", type=int, default=10_000, help="windows per test condition")
    ap.add_argument("--fit-streams", type=int, default=5, help="training streams used to fit the lookup tables")
    ap.add_argument("--csv", default=None,
                    help="where to save the table (default: experiments/eval_<date>_<time>.csv)")
    ap.add_argument("--out", default=None, help="optional path for a JSON copy of the results (includes confusion matrices)")
    args = ap.parse_args()

    from serdes_model.training.splits import test_slices
    checkpoints = dict(item.split("=", 1) for item in args.ckpt)
    methods = build_methods(args.fit_streams, checkpoints)
    results = evaluate_methods(methods, test_slices(args.n))
    print(format_results(results))
    csv_path = args.csv or f"experiments/eval_{datetime.now():%Y%m%d_%H%M%S}.csv"
    print(f"\nsaved table to {write_csv(results, csv_path)}")
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()