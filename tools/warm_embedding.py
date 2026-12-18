"""Fetch the ECHO embedding once and make sure it loads without a network (setup.sh calls this; safe to run again).

    python tools/warm_embedding.py            # exit 0 = ready for offline use, 1 = not available (one English line says why)

ECHO 의 원본 코드 · weight 는 DAL wrapper 가 HuggingFace cache 에서 읽는다. 현장에는 네트워크가 없을 수 있으므로 ① 먼저 offline
으로 열어 보고(이미 받아 둔 경우 네트워크를 안 쓴다) ② 안 되면 online 으로 한 번 받은 뒤 ③ 새 프로세스에서 다시 offline 으로
연다. 사람이 HF_HUB_OFFLINE=1 을 준 실행에서는 ② 를 하지 않는다. 데모 전체에서 네트워크를 쓰는 곳은 이 ② 하나다.
여는 일은 엔진과 같은 코드(app/engine/embed.py 의 Embedder)로 한다 — 여기서 되면 데모에서도 된다.
DAL 폴더에는 아무것도 쓰지 않는다(Embedder 가 bytecode 를 .cache 로 돌린다).
"""
import argparse
import importlib.util
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent


def _load(name, path):
    """Load one repo file by path (no sys.path change)."""
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def open_once() -> int:
    """Open the model the way the engine does and run one 10 s window. Exit code 0/1."""
    import numpy as np
    C = _load("_demo_config", REPO / "app" / "config.py")
    emb = _load("_demo_embed", REPO / "app" / "engine" / "embed.py")
    notes = []
    t0 = time.perf_counter()
    e = emb.Embedder(C, notes.append)
    if not e.ok:
        print((e.note or "; ".join(notes) or "unknown reason").splitlines()[0][:300])
        return 1
    x = np.random.default_rng(0).standard_normal(int(C.SR) * 10).astype(np.float32) * 0.05
    t1 = time.perf_counter()
    v = e.embed(x)
    if v is None or not np.isfinite(v).all():
        print("the model opened but returned no finite embedding")
        return 1
    print(f"{C.EMB_MODEL} {C.EMB_VARIANT}: {len(v)} dims, opened in {t1 - t0:.1f} s, {time.perf_counter() - t1:.2f} s per 10 s window")
    return 0


def child(offline: bool):
    env = dict(os.environ)
    if offline:
        env["HF_HUB_OFFLINE"] = "1"
    else:
        env.pop("HF_HUB_OFFLINE", None)
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--open"], env=env, cwd=str(REPO),
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    out = (p.stdout or "").strip().splitlines()
    return p.returncode == 0, (out[-1] if out else "no output")


def main() -> int:
    ap = argparse.ArgumentParser("warm_embedding", description="Fetch the ECHO embedding once and check that it loads offline.")
    ap.add_argument("--open", action="store_true", help=argparse.SUPPRESS)
    if ap.parse_args().open:
        return open_once()
    ok, line = child(offline=True)
    if not ok and os.environ.get("HF_HUB_OFFLINE", "").strip().upper() in ("1", "ON", "YES", "TRUE"):      # HuggingFace 가 참으로 읽는 값
        print(f"      embedding not available: not in the local cache ({line}); HF_HUB_OFFLINE is set, so nothing was downloaded")
        return 1
    if not ok:
        print(f"      not in the local cache yet ({line}) - fetching once, this needs a network ...", flush=True)
        got, why = child(offline=False)
        if not got:
            print(f"      embedding not available: {why}")
            return 1
        ok, line = child(offline=True)
        if not ok:
            print(f"      embedding was fetched but does not open offline: {line}")
            return 1
    print(f"      embedding ready (opens without a network): {line}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
