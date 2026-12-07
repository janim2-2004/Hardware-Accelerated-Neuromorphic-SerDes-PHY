"""Closes the loop: samples -> detector -> loop filter -> DCO -> new sampling phase.

One iteration per UI k:
  1. settle the DCO (apply a step whose PSDONE time has passed)
  2. sample the line at  k*UI + (j/osr)*UI + phase,  j = 0..osr-1,  phase = coarse_offset + dco.phase_s
  3. build the window [previous slot(osr-1), slot0..slot(osr-1)]
  4. coarse acquisition first (detector output forced to 0); after the jump, the detector runs
  5. loop filter -> DCO command; lock detector
  6. record telemetry (I4)
Sign convention: phase > 0 = sampling later; detector +1 = late; DCO step -1 = earlier.
Hardware counterpart: the full CDR (M2 datapath + M1/M2 detector + M4 loop/DCO).
"""
import numpy as np

from serdes_model.cdr.coarse_select import CoarseSelector
from serdes_model.cdr.dco_mmcm import MMCMDCO
from serdes_model.cdr.lock_detector import LockDetector
from serdes_model.cdr.loop_filter import LoopFilter
from serdes_model.cdr.pd_base import PhaseDetector
from serdes_model.common.rng import STREAM_CDR, make_rng
from serdes_model.common.signals import EdgeStream
from serdes_model.config import LinkConfig

TRACE_KEYS = ("error", "dco_cmd", "phase_ui", "lock", "true_err_ui", "rx_bit", "coarse_jump")


def wrap_ui(x):
    """Wrap a phase in UI into [-0.5, 0.5)."""
    return (np.asarray(x, dtype=float) + 0.5) % 1.0 - 0.5


def expected_shift_ui(cfg: LinkConfig, n_ui: int) -> np.ndarray:
    """Where the channel moved the edges near UI k, from the impairments we know exactly (ppm and SJ).
    Used only for the ground-truth trace; the loop never sees it. Random jitter averages out and is ignored."""
    k = np.arange(n_ui, dtype=float)
    shift = cfg.freq_offset_ppm * 1e-6 * k
    if cfg.sj_amplitude_ui and not cfg.channel_bypass:
        shift = shift + cfg.sj_amplitude_ui * np.sin(2 * np.pi * cfg.sj_freq_hz * k * cfg.ui_s)
    return shift


class CDRLoop:
    def __init__(self, cfg: LinkConfig, detector: PhaseDetector):
        self.cfg, self.detector = cfg, detector
        self.dco = MMCMDCO(cfg) # Phase Shifter
        self.lf = LoopFilter(cfg.lf_kp, cfg.lf_ki, acc_max=cfg.lf_acc_max, int_max=cfg.lf_int_max)   # PI Loop Filter
        self.ld = LockDetector(cfg.lock_window_ui, cfg.lock_max_imbalance, cfg.lock_min_transitions) # Loop Detector
        self.cs = CoarseSelector(cfg.osr, cfg.coarse_window_ui) if cfg.coarse_select else None       # Coarse Selector

    def start_phase_ui(self, init_phase_ui=None) -> float:
        if init_phase_ui is None:
            init_phase_ui = self.cfg.init_phase_ui
        if init_phase_ui is None:
            init_phase_ui = float(make_rng(self.cfg.seed, STREAM_CDR).uniform(0.0, 1.0))
        return float(init_phase_ui)

    def run(self, edges: EdgeStream, n_ui: int, init_phase_ui=None, shift_ui=None) -> dict:
        cfg = self.cfg 
        det = self.detector
        ui = cfg.ui_s # UI in seconds
        osr = cfg.osr

        for block in (det, self.dco, self.lf, self.ld):
            block.reset()
        if(self.cs):
            self.cs.reset()

        offsets = np.arange(osr) / osr * ui 
        coarse_s = self.start_phase_ui(init_phase_ui) * ui
        shift = np.zeros(n_ui) if shift_ui is None else np.asarray(shift_ui, dtype=float)
        tr = {key: np.zeros(n_ui) for key in TRACE_KEYS}
        prev_last = int(edges.level_at(coarse_s - ui / osr))      # sample just before UI 0

        # Loop through all the bit periods
        for k in range(n_ui):
            t = k * ui

            # Settle the DCO
            self.dco.settle(t)

            # Sampling
            phase = coarse_s + self.dco.phase_s
            s = edges.level_at(t + offsets + phase)

            # Build the window [last sample of prev UI, s0, s1, s2, s3]
            window = np.empty(osr + 1, dtype=np.uint8)
            window[0], window[1:] = prev_last, s
            prev_last = int(s[-1])

            acquiring = self.cs is not None and not self.cs.done
            if acquiring:
                jump = self.cs.update(window)
                if jump:
                    coarse_s += jump * ui / osr
                    det.reset()                     # its remembered sample belongs to the old grid
                    tr["coarse_jump"][k] = jump
                error = 0
            else:
                error = det.update(window)

            cmd = self.lf.update(error, self.dco.ready(t))
            if cmd:
                self.dco.command(t, cmd)
            if acquiring:
                locked = False
            elif det.has_dead_band:
                locked = self.ld.update(error, active=bool(np.any(window[1:] != window[:-1])))
            else:
                locked = self.ld.update(error)

            tr["error"][k] = error
            tr["dco_cmd"][k] = cmd
            tr["phase_ui"][k] = phase / ui
            tr["lock"][k] = locked
            tr["true_err_ui"][k] = wrap_ui(phase / ui - shift[k])
            tr["rx_bit"][k] = s[det.data_slot]
        tr["rx_bit"] = tr["rx_bit"].astype(np.uint8)
        tr["lock"] = tr["lock"].astype(bool)
        tr["dco_accepted"] = self.dco.accepted
        tr["dco_dropped"] = self.dco.dropped
        return tr