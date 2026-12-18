"""Motor embedding = ECHO through DAL (read-only dependency), with a graceful fallback (spec §4.3 · §17.12).

- DAL 은 그대로 불러 쓴다: `DAL.models.get_model("echo", variant="small-v2", sample_rate=48000, device="cpu")`.
  DAL 폴더에는 아무것도 쓰지 않는다 — import 전에 sys.pycache_prefix 를 cache 폴더로 돌린다.
- 이 프로세스에는 ECHO 만 올린다(BEATs 를 먼저 올리면 ECHO 의 module 이름을 가린다 — 12-16 관측).
- HF_HUB_OFFLINE 은 환경이 정한 대로 둔다(행사장에서는 run 쪽이 1 로 준다).
- DAL · torch · 가중치 어느 하나라도 없으면 embedding 없이 돈다: ok = False, 영어 log 한 줄, 판정은 T = G_band.
- 단위는 하나씩 넣는다(config EMB_BATCH 참고): 실시간과 사후 계산이 같은 숫자를 낸다.
"""
import hashlib
import os
import sys
import time
from pathlib import Path

import numpy as np


class Embedder:
    def __init__(self, C, log):
        self.C = C
        self._log = log
        self.ok = False
        self.note = None            # why the embedding is off (English, one line) or None
        self.dim = None
        self.load_s = None
        self.sig = None             # model · variant · rate · fingerprint of the loaded weights (cache key)
        self._model = None
        self._torch = None
        self._failed = 0
        if not bool(getattr(C, "EMB_ENABLE", False)):
            self.note = "switched off in config (EMB_ENABLE)"
            log(f"embedding off: {self.note} - the verdict uses the band distance only")
            return
        if int(C.EMB_SR) != int(C.SR):
            self.note = f"EMB_SR {C.EMB_SR} differs from SR {C.SR}"
            log(f"WARN embedding off: {self.note} - the verdict uses the band distance only")
            return
        t0 = time.perf_counter()
        try:
            cache = getattr(C, "CACHE_DIR", None)
            if cache is not None:
                pyc = Path(cache) / "pyc"
                pyc.mkdir(parents=True, exist_ok=True)
                sys.pycache_prefix = str(pyc)           # before DAL is imported: nothing is written inside DAL
            else:
                sys.dont_write_bytecode = True
            os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
            import torch
            torch.set_num_threads(int(C.EMB_THREADS))
            from DAL.models import get_model
            model = get_model(str(C.EMB_MODEL), variant=str(C.EMB_VARIANT), sample_rate=int(C.EMB_SR),
                              device="cpu").eval()
            self._torch, self._model = torch, model
            v = self._run(np.zeros(int(C.SR), np.float32) + np.float32(1e-4))      # one second: shape check
            if v is None or v.ndim != 1 or v.size < 8:
                raise RuntimeError("unexpected embedding shape")
            self.dim = int(v.size)
            self.sig = f"{C.EMB_MODEL}:{C.EMB_VARIANT}:{C.EMB_SR}:{self._fingerprint()}"
            self.ok = True
            self.load_s = time.perf_counter() - t0
        except Exception as e:
            self._model = None
            self.note = f"{type(e).__name__}: {str(e).splitlines()[0][:160] if str(e) else 'no detail'}"
            log(f"WARN embedding off ({self.note}) - the verdict uses the band distance only")

    def _fingerprint(self) -> str:
        """Short hash of what the loaded model answers to one fixed sound: other weights under the same name, or the same
        numbers in another order, give another key, so vectors kept in the cache are never mixed with them. Eight sums
        over the whole vector with fixed weights, rounded coarsely (another CPU gives the same key)."""
        t = np.arange(int(self.C.SR)) / float(self.C.SR)
        v = self._run((0.1 * np.sin(2 * np.pi * (200.0 * t + 900.0 * t * t))).astype(np.float32)).astype(np.float64)
        v = v / (float(np.sqrt(np.dot(v, v))) + 1e-12)
        w = np.cos(np.outer(np.arange(1, 9) * 0.7390851, np.arange(v.size)))          # no weight repeats along the vector
        return hashlib.sha1((np.round(w @ v, 2) + 0.0).astype("<f4").tobytes()).hexdigest()[:8]

    def _run(self, x: np.ndarray):
        torch = self._torch
        with torch.inference_mode():
            t = torch.from_numpy(np.ascontiguousarray(x, dtype=np.float32))[None, :]
            v = self._model.extract_features(t)
        v = np.asarray(v.detach().cpu().numpy(), dtype=np.float32)
        return v[0] if v.ndim == 2 else v

    def embed(self, x: np.ndarray):
        """Raw utterance-level vector (float32 [dim]) of one window, or None when it failed."""
        if not self.ok:
            return None
        try:
            v = self._run(x)
            if v.shape != (self.dim,) or not np.isfinite(v).all():
                raise RuntimeError("bad embedding output")
            return v
        except Exception as e:
            self._failed += 1
            if self._failed <= 3:
                self._log(f"WARN embedding of a window failed ({type(e).__name__}: {e}) - that window does not vote")
            return None

    def bench(self, x: np.ndarray, n: int = 3):
        """Median seconds per window (after one warm-up call)."""
        if not self.ok:
            return None
        self.embed(x)
        ts = []
        for _ in range(max(1, n)):
            t0 = time.perf_counter()
            self.embed(x)
            ts.append(time.perf_counter() - t0)
        return float(np.median(ts))
