"""
Training loop for the SNN phase detector.

Purpose: fit the weights by gradient descent. Each epoch draws FRESH simulated data (a new stream), so the
network never sees the same example twice; validation uses one fixed stream so epochs are comparable. The best
model by validation loss is saved. The test set is NOT touched here (see evaluate.py).

One training step (this is the whole algorithm, everything else is bookkeeping):
    1. y    = model(windows)            forward pass: encoder -> LIF layer -> decoder
    2. loss = loss_fn(y, labels)        how wrong is the batch?  (losses.py)
    3. loss.backward()                  gradient dL/dW for all 16 weights (through the surrogate, surrogate.py)
    4. optimizer.step()                 W <- W - (step computed by Adam from the gradient)
    5. optimizer.zero_grad()            clear the gradients so the next batch starts from zero

Run from the repo root:
    python -m serdes_model.training.train --out experiments/run1
    python -m serdes_model.training.train --overfit            # sanity check, see below

Sanity checks built in:
    * every run starts with one backward pass and stops if the gradient is zero or not finite
    * --overfit trains on 64 fixed windows from a random start; the loss must fall close to zero
      (if a model cannot memorize 64 examples, the training code is broken, not the data)
"""
import argparse
import json
from pathlib import Path

import numpy as np
import torch

from serdes_model.training.losses import WeightedMSE, inverse_frequency_weights
from serdes_model.training.model import SNNPhaseDetector
from serdes_model.training.splits import CONDITIONS, make_split


def build_model(cfg: dict) -> SNNPhaseDetector:
    if cfg.get("qformat"):
        raise NotImplementedError("quantization-aware training needs training/quant.py (not written yet)")
    model = SNNPhaseDetector(n_early=cfg["n_early"], n_late=cfg["n_late"], threshold=cfg["threshold"],
                             leak=cfg["leak"], k=cfg["surrogate_k"], qformat=None, init_noise=cfg["init_noise"])
    if cfg.get("init", "handset") == "random":
        # forget the hand-set weights: start from random numbers in [0, 1) and let training find the rule
        with torch.no_grad():
            model.weight.copy_(torch.rand_like(model.weight))
    return model


def to_tensors(windows: np.ndarray, labels: np.ndarray):
    return torch.from_numpy(windows), torch.from_numpy(labels)


def hard_decisions(y: torch.Tensor) -> np.ndarray:
    "Soft decoder output -> the -1/0/+1 decision the deployed detector would make."
    return torch.clamp(torch.round(y), -1, 1).to(torch.int8).numpy()


def accuracy(labels: np.ndarray, pred: np.ndarray) -> float:
    return float((labels == pred).mean())


def recalls(labels: np.ndarray, pred: np.ndarray):
    "Per-class recall for labels (-1, 0, +1): of the windows that truly are early, how many did we call early?"
    return [float((pred[labels == c] == c).mean()) if (labels == c).any() else float("nan") for c in (-1, 0, 1)]


@torch.no_grad()
def evaluate_loss(model, loss_fn, windows, labels):
    "Loss, accuracy and per-class recall on a fixed set. No weight update happens here."
    model.eval()
    x, t = to_tensors(windows, labels)
    y = model(x)
    pred = hard_decisions(y)
    return loss_fn(y, t).item(), accuracy(labels, pred), recalls(labels, pred)


def check_gradient(model, loss_fn, windows, labels):
    "One backward pass on a batch. A zero or non-finite gradient means learning cannot happen; stop early."
    model.zero_grad()
    x, t = to_tensors(windows, labels)
    loss_fn(model(x), t).backward()
    g = model.weight.grad
    ok = g is not None and bool(torch.isfinite(g).all()) and float(g.abs().sum()) > 0
    print(f"gradient check: mean |dL/dW| = {g.abs().mean().item():.2e}, nonzero entries = {(g != 0).sum().item()}/{g.numel()}")
    model.zero_grad()
    if not ok:
        raise RuntimeError("gradient is zero or not finite: check the surrogate and that spike_fn is imported in model.py")


def overfit_test(cfg: dict, loss_fn):
    "Train on one tiny fixed batch from a random start. Passing means the pipeline can learn at all."
    torch.manual_seed(cfg["seed"])
    model = build_model({**cfg, "init": "random"})
    w, y = make_split("train", 64, index=0, condition=CONDITIONS["clean"])
    x, t = to_tensors(w, y)
    opt = torch.optim.Adam(model.parameters(), lr=1e-2)
    for step in range(301):
        loss = loss_fn(model(x), t)
        if step % 50 == 0:
            acc = accuracy(y, hard_decisions(model(x).detach()))
            print(f"  step {step:3d}  loss {loss.item():.4f}  accuracy on the 64 windows {acc:.3f}")
        opt.zero_grad()
        loss.backward()
        opt.step()
    print("PASS if the loss ends near 0 and accuracy near 1.0 (the hand-set network scores 1.0 on clean data).")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(Path(__file__).parent / "configs" / "default.json"))
    ap.add_argument("--out", default="experiments/run")
    ap.add_argument("--overfit", action="store_true", help="run the tiny-batch sanity check and exit")
    args = ap.parse_args()

    cfg = json.loads(Path(args.config).read_text())
    torch.manual_seed(cfg["seed"])

    # class weights come from the class balance of one training stream (see losses.py)
    _, y_balance = make_split("train", 20_000, index=0)
    loss_fn = WeightedMSE(inverse_frequency_weights(y_balance))
    print("class weights (early, hold, late):", [round(float(c), 3) for c in loss_fn.w])

    if args.overfit:
        overfit_test(cfg, loss_fn)
        return

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    model = build_model(cfg)
    optimizer = torch.optim.Adam(model.parameters(), lr=cfg["lr"])

    val_w, val_y = make_split("val", cfg["val_windows"], index=0, condition=CONDITIONS["train_mix"])
    check_gradient(model, loss_fn, *make_split("train", 256, index=0))

    # reference points: what does "no learning" score?
    v_loss, v_acc, v_rec = evaluate_loss(model, loss_fn, val_w, val_y)
    print(f"always-hold accuracy {float((val_y == 0).mean()):.3f} (the number to beat)")
    print(f"before training: val loss {v_loss:.4f}  val acc {v_acc:.3f}  recall early/hold/late "
          f"{v_rec[0]:.2f}/{v_rec[1]:.2f}/{v_rec[2]:.2f}")

    history, best, bad_epochs = [], float("inf"), 0
    for epoch in range(cfg["epochs"]):
        model.train()
        tr_w, tr_y = make_split("train", cfg["windows_per_epoch"], index=epoch)    # fresh stream each epoch
        X, Y = to_tensors(tr_w, tr_y)
        order = torch.randperm(len(X))                                             # shuffle within the stream
        running, n_batches = 0.0, 0
        for i in range(0, len(X), cfg["batch_size"]):
            batch = order[i:i + cfg["batch_size"]]
            loss = loss_fn(model(X[batch]), Y[batch])
            optimizer.zero_grad()
            loss.backward()
            optimizer.step()
            running += loss.item()
            n_batches += 1

        val_loss, val_acc, rec = evaluate_loss(model, loss_fn, val_w, val_y)
        history.append({"epoch": epoch, "train_loss": running / n_batches, "val_loss": val_loss, "val_acc": val_acc,
                        "recall_early": rec[0], "recall_hold": rec[1], "recall_late": rec[2]})
        print(f"epoch {epoch:3d}  train loss {running / n_batches:.4f}  val loss {val_loss:.4f}  "
              f"val acc {val_acc:.3f}  recall e/h/l {rec[0]:.2f}/{rec[1]:.2f}/{rec[2]:.2f}")

        if val_loss < best - 1e-6:
            best, bad_epochs = val_loss, 0
            torch.save({"state_dict": model.state_dict(), "config": cfg, "epoch": epoch, "val_loss": val_loss},
                       out / "best.pt")
        else:
            bad_epochs += 1
            if bad_epochs >= cfg["patience"]:
                print("early stopping: validation loss has not improved for", cfg["patience"], "epochs")
                break

    (out / "history.json").write_text(json.dumps(history, indent=2))
    ckpt = torch.load(out / "best.pt")
    print(f"best epoch {ckpt['epoch']} (val loss {ckpt['val_loss']:.4f}); learned weights, rows = neurons "
          f"(early first), columns = gaps A B C D:")
    print(np.round(ckpt["state_dict"]["weight"].numpy(), 2))


if __name__ == "__main__":
    main()