"""녹음 장부 · 셋업 초안(draft)과 적용본(applied) · 예시/외부 녹음 목록.

click calib.py 의 상태 기계를 옮겼다(통계는 버렸다). 그쪽 원칙이 그대로 산다:
- **모은 것은 초안이다.** 데모 화면은 '데모 화면에 적용'(사람의 Apply)을 누를 때까지 옛 기준으로 돈다.
  click 의 보정이 문턱을 스스로 옮기지 않은 것과 같은 이유 — "아까는 범위 안이었는데 왜 지금은?" 에
  답할 수 있어야 한다.
- **제안만 한다.** 기준 자리 제안(proposal)은 보여 주기만 하고 dial 은 사람이 옮긴다.
- **잘못된 기준은 못 들어온다.** 녹음 체크에 걸린 정상은 기준 정상으로 넣지 않는다(견본은 표시만 하고 허용, ENGINE_v1 §8).
- **무엇이 열리는지(unlocked)는 서버가 정한다** — 페이지가 개수로 다시 계산하지 않는다(click I21 과 같은 원칙).

이름 규칙(목업과 같음): 셋업 정상 N1…, 셋업 불량 F1…, 데모 화면 검사 M{오늘 녹음한 모터 수:02d}.
녹음 id(R0001…)는 **프로세스 동안 다시 쓰지 않는다** — 엔진이 id 로 특징을 cache 하므로, 세션을
비운 뒤 같은 id 를 다른 녹음에 주면 옛 특징이 붙는다.

경로는 밖으로 나가지 않는다: 외부 녹음은 L01… label 로만, 예시는 id 로만 보낸다.

스레드: 상태를 바꾸는 메서드는 파이프라인 스레드에서만 부른다. HTTP · hello 는 lock 을 잡고 읽는다.

같은 모터를 두 대로 세지 않는다(r86 F6): 녹음마다 출처 식별자(source_key — 같은 예시 · 외부 녹음 · CLI 파일이면
같은 값, 마이크는 None)를 녹음을 시작할 때 고정해 두고, 엔진에는 meta 'motor' 로 넘긴다. 초안의 개수(정상 5대 등)도
이 값으로 센다 — 같은 파일을 다섯 번 가져온 것은 한 대다. 마이크로 한 대를 여러 번 녹음한 것은 서버가 알아볼 수 없다.
"""
import hashlib
import json
import os
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

from . import config as C
from .audio import load_audio, load_head
from .trigger import StartDetector

ROLE_OF = {"normal": "normal", "fault": "fault", "inspect": "test", "noise": "noise"}


def state_of(n_normal: int, n_fault: int) -> str:
    """데모 상태(ENGINE_v1 §0): 정상 0 · 불량 0 → s0 / 정상 1–4 → diff / 정상 ≥5 → s1n · s2 / 정상 0 · 불량 ≥1 → s1f."""
    if n_normal >= C.N_FOR_VERDICT:
        return "s2" if n_fault > 0 else "s1n"
    if n_normal >= 1:
        return "diff"
    return "s1f" if n_fault > 0 else "s0"


def check_ok(check) -> bool:
    return bool(check is None or check.get("ok", True))


class Rec:
    """녹음 1건. audio 는 pre-roll 포함 float32 @ SR — 만든 뒤 바꾸지 않는다(여러 스레드가 읽는다)."""

    __slots__ = ("id", "label", "role", "audio", "pre_s", "trigger", "t0_abs", "created", "check",
                 "stored", "memo", "source", "source_key", "analysis", "disp", "noise_info")

    def __init__(self, rid, label, role, audio, pre_s, trigger, t0_abs=None, check=None,
                 memo="", source=None, source_key=None):
        self.id, self.label, self.role = rid, label, role
        self.audio = np.ascontiguousarray(audio, dtype=np.float32)
        self.pre_s = float(pre_s)
        self.trigger = trigger
        self.t0_abs = None if t0_abs is None else int(t0_abs)
        self.created = time.time()
        self.check = check
        # 메시지 모양(견본 목록 · 지도 점의 "stored" 칸)을 깨지 않으려고 칸만 남겼다 — 늘 False 다. 값을 켜는 길은
        # 없다(셋업의 표시 · 예시의 표시 · 예시 묶음의 표시를 모두 뺐다, 2026-12-16 피드백 E2).
        self.stored = False
        self.memo = memo or ""
        self.source = source                    # {"kind","id","label"} — 출처(경로 아님)
        self.source_key = source_key            # 'example:<id>' · 'library:<id>' · 'file:<digest>' · None(마이크)
        self.analysis = None                    # {"applied_rev","axes","verdict","state"} 마지막 분석
        self.disp = None                        # 표시 묶음 cache (기준과 무관)
        self.noise_info = None

    @property
    def dur_s(self) -> float:
        """pre-roll 뒤 길이(ARCH §5: dur_s 12.0 · pre_s 1.0). 방 소음은 pre-roll 이 없어 전체 길이."""
        return round(max(0.0, len(self.audio) / C.SR - self.pre_s), 3)

    @property
    def total_s(self) -> float:
        return round(len(self.audio) / C.SR, 3)

    def as_engine(self):
        """엔진 apply 의 Rec = (id, label, audio, meta). meta 의 pre_s 로 엔진이 t0 를 찾는다.
        출처를 알면 meta 'motor' 로 넘긴다 — 엔진이 같은 파일의 녹음끼리 견주지 않고 한 대로 센다."""
        meta = {"role": self.role, "pre_s": self.pre_s,
                "dur_s": self.dur_s, "trigger": self.trigger}
        if self.source_key is not None:
            meta["motor"] = self.source_key
        return (self.id, self.label, self.audio, meta)

    def summary(self, t0_session: float) -> dict:
        v = (self.analysis or {}).get("verdict") or {}
        return {"id": self.id, "label": self.label, "role": self.role, "dur_s": self.dur_s,
                "total_s": self.total_s, "pre_s": round(self.pre_s, 3), "trigger": self.trigger, "t0_abs": self.t0_abs,
                "check": self.check, "stored": self.stored, "memo": self.memo,
                "t_s": round(self.created - t0_session, 1),
                "verdict": v.get("kind"), "s": v.get("s")}


class Session:
    def __init__(self, examples_dir=None, library_dir=None, scan_library=False):
        """scan_library = 외부 녹음마다 '재생하면 모터 시작이 저절로 잡히는가'를 미리 살핀다(_scan_library_starts) —
        서버만 켠다. doctor · selftest 처럼 목록만 필요한 쪽은 그 시간을 쓰지 않는다."""
        self.lock = threading.RLock()
        self.t0 = time.time()
        self.examples_dir = Path(examples_dir or C.EXAMPLES_DIR)
        self.examples = []                      # [{id, label, role, kind, stored(늘 False), quiet_head, note, dur_s, _path}]
        self.presets = {}                       # name → {noise, normals, faults}
        self.library = []                       # [{id, label, dur_s, sr, quiet_head(true · false · 모름 None), _path}]
        self.cli_file = None                    # (label, audio) — --file 로 준 파일
        self._cli_key = None                    # 그 파일의 출처 식별자 'file:<digest>'(경로 자체는 담지 않는다)
        self._cache = OrderedDict()             # (kind, id) → audio (LRU)
        self._seq = 0                           # 녹음 id — 프로세스 동안 단조 증가
        self.setup_rev = 0
        self.applied_rev = 0
        self.session_rev = 0
        self._load_examples()
        self._load_library(library_dir)
        if scan_library:
            self._scan_library_starts()
        self._clear_session()

    # ── 초기화 ──────────────────────────────────────────────────
    def _clear_session(self):
        self.recs = {}                          # id → Rec
        self.order = []                         # 녹음 순서(id)
        self.motor_seq = 0                      # 오늘 녹음한 모터 수(검사 이름 M07 의 숫자)
        self.n_inspect = 0
        self._clear_setup()
        self.applied = None                     # 엔진 AppliedInfo (적용본)
        self.applied_setup_rev = self.setup_rev
        self.applied_ids = {"noise": None, "normals": [], "faults": []}
        self.applied_noise_info = None

    def _clear_setup(self):
        self.noise_id = None
        self.normals = []                       # 초안 정상 id (녹음 순서)
        self.faults = []                        # 초안 불량 id
        self._n_next = 1
        self._f_next = 1

    # ── 이름 · id ───────────────────────────────────────────────
    def new_id(self) -> str:
        with self.lock:
            self._seq += 1
            return f"R{self._seq:04d}"

    def preview_label(self, purpose: str) -> str:
        """다음 녹음이 받을 이름(녹음 시작 때 화면에 미리 보인다). 취소되면 같은 이름을 다음이 쓴다."""
        with self.lock:
            if purpose == "noise":
                return "noise"
            if purpose == "normal":
                return f"N{self._n_next}"
            if purpose == "fault":
                return f"F{self._f_next}"
            return f"M{self.motor_seq + 1:02d}"

    # ── 장부 변경 (파이프라인 스레드) ──────────────────────────
    def add_recording(self, rid, purpose, audio, pre_s, trigger, t0_abs=None, check=None,
                      source=None) -> Rec:
        with self.lock:
            role = ROLE_OF[purpose]
            label = self.preview_label(purpose)
            rec = Rec(rid, label, role, audio, pre_s, trigger, t0_abs, check, source=source,
                      source_key=self._key_of(source))
            self.recs[rid] = rec
            self.order.append(rid)
            if role == "noise":
                self._replace_noise(rid)
            else:
                self.motor_seq += 1
                if role == "normal":
                    self._n_next += 1
                    self.normals.append(rid)
                    self.setup_rev += 1
                elif role == "fault":
                    self._f_next += 1
                    self.faults.append(rid)
                    self.setup_rev += 1
                else:
                    self.n_inspect += 1
            self.session_rev += 1
            self._evict()
            return rec

    def _replace_noise(self, rid):
        old = self.noise_id
        self.noise_id = rid
        self.setup_rev += 1
        if old and old != rid and old not in self._applied_set():
            self._drop(old)

    def set_noise_info(self, rid, info):
        with self.lock:
            rec = self.recs.get(rid)
            if rec is not None:
                rec.noise_info = info

    def get(self, rid):
        with self.lock:
            return self.recs.get(rid)

    # ── 출처 식별 (같은 파일 = 같은 모터) ─────────────────────
    def source_key(self, kind, sid):
        """출처 → 'example:<id>' · 'library:<id>' · 'file:<digest>'(CLI 파일), 마이크 · 모름은 None.
        같은 파일로 만든 녹음은 같은 값이다 — 엔진이 그 녹음끼리 견주지 않고, 개수는 한 대로 센다."""
        if sid is None:
            return None
        if kind in ("example", "library"):
            return f"{kind}:{sid}"
        if kind == "file" and str(sid) == "0":
            return self._cli_key
        return None

    def _key_of(self, source):
        if not isinstance(source, dict):
            return None
        return self.source_key(source.get("kind"), source.get("id"))

    def exclude_for(self, rec_id, source=None) -> list:
        """rec_id 와 같은 출처로 만든 셋업 녹음(초안 · 적용본의 정상 · 불량) id — 분석이 그 녹음과 견주지 않게
        (기준에 넣은 파일을 다시 검사하면 자기 사본을 '닮은 정상' 으로 골랐다, r86 F6).
        아직 장부에 없는 녹음(분석 중인 캡처)은 source(녹음을 시작할 때 고정한 출처)로 찾는다. 출처를 모르면 []."""
        with self.lock:
            rec = self.recs.get(rec_id) if rec_id is not None else None
            key = rec.source_key if rec is not None else self._key_of(source)
            if key is None:
                return []
            a = self.applied_ids
            ids = set(self.normals) | set(self.faults) | set(a["normals"]) | set(a["faults"])
            return sorted(r for r in ids if r != rec_id and r in self.recs
                          and self.recs[r].source_key == key)

    def _n_motors(self, rids) -> int:
        """서로 다른 모터 수 — 출처가 같으면 한 대, 출처를 모르는 녹음(마이크)은 저마다 한 대."""
        seen = set()
        for rid in rids:
            r = self.recs.get(rid)
            if r is not None:
                seen.add(r.source_key if r.source_key is not None else ("rec", rid))
        return len(seen)

    def delete(self, rid) -> bool:
        """셋업 목록에서 뺀다. 적용본에 들어 있는 녹음은 다음 적용 전까지 장부에 남긴다
        (데모 화면이 아직 그 녹음을 '닮은 정상' 으로 가리킬 수 있다)."""
        with self.lock:
            if rid == "noise":
                rid = self.noise_id
            if not rid:
                return False
            hit = False
            if rid == self.noise_id:
                self.noise_id = None
                hit = True
            if rid in self.normals:
                self.normals.remove(rid)
                hit = True
            if rid in self.faults:
                self.faults.remove(rid)
                hit = True
            if not hit:
                return False
            if rid not in self._applied_set():
                self._drop(rid)
            self.setup_rev += 1
            self.session_rev += 1
            return True

    def meta(self, rid, memo=None) -> bool:
        """셋업 녹음의 메모(현장에서 들은 말)를 바꾼다. 바꿀 수 있는 것은 메모뿐이다."""
        with self.lock:
            rec = self.recs.get(rid)
            if rec is None or rid not in (self.normals + self.faults):
                return False
            if memo is not None:
                rec.memo = str(memo)[:C.MEMO_MAX]
            self.setup_rev += 1
            self.session_rev += 1
            return True

    def reset_setup(self):
        with self.lock:
            keep = self._applied_set()
            for rid in [self.noise_id] + self.normals + self.faults:
                if rid and rid not in keep:
                    self._drop(rid)
            self._clear_setup()
            self.setup_rev += 1
            self.session_rev += 1

    def reset_session(self):
        """세션을 통째로 비운다(녹음 id 만 이어 간다 — 엔진 cache 와 섞이지 않게)."""
        with self.lock:
            self._clear_session()
            self.setup_rev += 1
            self.session_rev += 1

    def _drop(self, rid):
        self.recs.pop(rid, None)
        if rid in self.order:
            self.order.remove(rid)

    def _applied_set(self):
        a = self.applied_ids
        return set([a["noise"]] if a["noise"] else []) | set(a["normals"]) | set(a["faults"])

    def _evict(self):
        """메모리 상한 — 오래된 검사 녹음부터 비운다(셋업 · 적용본 녹음은 건드리지 않는다)."""
        if len(self.recs) <= C.SESSION_MAX_RECS:
            return
        keep = self._applied_set() | set(self.normals) | set(self.faults) | {self.noise_id}
        for rid in list(self.order):
            if len(self.recs) <= C.SESSION_MAX_RECS:
                break
            if rid not in keep and self.recs.get(rid) is not None and self.recs[rid].role == "test":
                self._drop(rid)

    # ── 적용 ────────────────────────────────────────────────────
    def apply_inputs(self):
        """엔진 apply 에 넘길 것: (noise audio|None, normals[Rec tuple], faults[Rec tuple], 빠진 정상 id).

        정상은 체크 결과와 무관하게 **전부** 넘긴다 — 엔진이 지금 적용하는 방 소음으로 다시 검사해 쓸 것만
        쓰고(used), 그 결과가 적용본이 된다(commit_applied). 가져올 때의 체크는 그때 적용돼 있던 방 소음 기준이라
        방 소음을 다시 녹음하면 낡는다(r86 F7: 낡은 체크로 정상 6대가 '적용됨'인데 엔진은 0대였다).
        체크에 실패한 정상은 여전히 기준에 못 들어간다 — 엔진이 거른다. 마지막 칸은 호환용으로 늘 빈 목록."""
        with self.lock:
            noise = self.recs.get(self.noise_id) if self.noise_id else None
            normals = [self.recs[r].as_engine() for r in self.normals if r in self.recs]
            faults = [self.recs[r].as_engine() for r in self.faults if r in self.recs]
            return (noise.audio if noise is not None else None), normals, faults, []

    def noise_for_apply(self):
        """적용을 시작하는 순간의 초안 방 소음 (id, noise_info) — apply_inputs 가 엔진에 넘기는 소리와 같은 녹음. 없으면
        (None, None). 적용본은 끝날 때 초안을 다시 읽지 않고 이 값으로 확정한다(commit_applied noise=, r86 round 2 F5/F7)."""
        with self.lock:
            rec = self.recs.get(self.noise_id) if self.noise_id else None
            if rec is None:
                return None, None
            ni = rec.noise_info
            return rec.id, (dict(ni) if isinstance(ni, dict) else ni)

    def commit_applied(self, info: dict, used_normals, used_faults, setup_rev_at: int, noise=None):
        """엔진 apply 결과를 적용본으로 확정. setup_rev_at = apply 를 시작할 때의 초안 revision.
        noise = 엔진에 넘긴 방 소음의 (id, noise_info) — apply 를 시작할 때 고정한 값(noise_for_apply). 주지 않으면(옛 호출)
        지금 초안의 방 소음을 쓴다 — 적용 중에 끝난 다른 방 소음 녹음이 적용본 id 를 가로챌 수 있다.

        적용본 정상 = 엔진이 실제로 쓴 것(used)만. 엔진이 이번 방 소음으로 다시 낸 녹음 체크는 녹음에 되적어
        초안 chip · 개수(unlocked · draft_state)도 같은 기준을 따르게 한다. used 를 주지 않는 엔진(stub)은
        넘긴 정상을 그대로 적용본으로 본다."""
        info = info if isinstance(info, dict) else {}
        with self.lock:
            eng = {}
            for d in list(info.get("normals") or []) + list(info.get("faults") or []):
                if isinstance(d, dict) and d.get("id") is not None:
                    eng[str(d["id"])] = d
            for rid, d in eng.items():          # 녹음 체크 = 방금 적용한 방 소음 기준의 엔진 검사
                rec = self.recs.get(rid)
                if rec is not None and isinstance(d.get("check"), dict):
                    rec.check = d["check"]
            if isinstance(info.get("normals"), list):
                normal_ids = [r[0] for r in used_normals
                              if str(r[0]) in eng and eng[str(r[0])].get("used", True) is not False]
            else:
                normal_ids = [r[0] for r in used_normals]
            if noise is None:                   # 옛 호출 — 지금 초안의 방 소음
                rec = self.recs.get(self.noise_id) if self.noise_id else None
                noise_id, noise_info = (rec.id, rec.noise_info) if rec is not None else (None, None)
            else:
                noise_id, noise_info = noise
            self.applied = info
            self.applied_rev += 1
            self.applied_setup_rev = setup_rev_at
            self.applied_ids = {"noise": noise_id,
                                "normals": normal_ids,
                                "faults": [r[0] for r in used_faults]}
            self.applied_noise_info = noise_info
            # 초안에도 적용본에도 없는 셋업 녹음은 이제 비운다
            live = self._applied_set() | set(self.normals) | set(self.faults) | {self.noise_id}
            for rid in list(self.recs):
                if rid not in live and self.recs[rid].role != "test":
                    self._drop(rid)

    def applied_state(self) -> str:
        with self.lock:
            return (self.applied or {}).get("state") or "s0"

    def noise_level_db(self):
        """데모 화면이 쓰는 방 소음 level(적용본). 없거나 측정 실패(ok=false)면 None."""
        with self.lock:
            return _noise_db(self.applied_noise_info)

    def draft_noise_level_db(self):
        with self.lock:
            rec = self.recs.get(self.noise_id) if self.noise_id else None
            return _noise_db(rec.noise_info if rec else None)

    def applied_noise_id(self):
        """데모 화면 분석이 쓰는 방 소음 녹음의 id(결과 level.noise_id, r86 round 2 K1). 적용본에 방 소음이 없거나 측정이
        실패했으면(ok=false — 엔진도 기준으로 쓰지 않는다, K6) None."""
        with self.lock:
            ni = self.applied_noise_info
            if isinstance(ni, dict) and ni.get("ok") is False:
                return None
            return self.applied_ids.get("noise")

    # ── 스냅샷 (lock 안에서 복사) ───────────────────────────────
    def counts(self) -> dict:
        with self.lock:
            setup = len(self.normals) + len(self.faults)
            return {"setup": setup, "inspect": self.n_inspect, "total": setup + self.n_inspect}

    def _n_ok_normals(self):
        """체크를 통과한 초안 정상의 **모터 수**(같은 출처는 한 대 — 엔진의 n_motor 와 같은 약속)."""
        return self._n_motors([r for r in self.normals if r in self.recs and check_ok(self.recs[r].check)])

    def unlocked(self) -> dict:
        """셋업 카드 '데모 화면에 적용되는 것' — 초안 기준(녹음한 것에 따라 저절로 정해진다). 개수는 모터 수."""
        with self.lock:
            nn, nf = self._n_ok_normals(), self._n_motors(self.faults)
            return {"axes": True,                                   # 녹음 한 번이면(데모 화면 녹음 포함)
                    "compare": self._n_motors(self.normals + self.faults) >= 2,   # 2대 이상
                    "diff_ab": nn >= 1,                             # 정상 1대부터
                    "range": nn >= C.N_FOR_VERDICT,                 # 정상 5대부터
                    "sensitivity": nn >= C.N_FOR_VERDICT and nf == 0,   # 견본이 없을 때
                    "samples": nn >= C.N_FOR_VERDICT and nf >= 1}   # 정상 5대 + 불량

    def setup_snapshot(self, busy=None) -> dict:
        with self.lock:
            app = self.applied or {}
            s_n = {d.get("id"): d.get("s") for d in (app.get("normals") or []) if isinstance(d, dict)}
            s_f = {d.get("id"): d.get("s") for d in (app.get("faults") or []) if isinstance(d, dict)}
            applied_set = self._applied_set()
            noise = self.recs.get(self.noise_id) if self.noise_id else None
            ni = (noise.noise_info if noise is not None else None) or {}
            normals = []
            for rid in self.normals:
                r = self.recs.get(rid)
                if r is None:
                    continue
                normals.append({"id": r.id, "label": r.label, "check": r.check, "s": s_n.get(r.id),
                                "applied": r.id in applied_set, "excluded": not check_ok(r.check),
                                "dur_s": r.dur_s, "memo": r.memo})
            faults = []
            for rid in self.faults:
                r = self.recs.get(rid)
                if r is None:
                    continue
                faults.append({"id": r.id, "label": r.label, "check": r.check, "stored": r.stored,
                               "memo": r.memo, "s": s_f.get(r.id), "applied": r.id in applied_set,
                               "dur_s": r.dur_s})
            order, order_ids = [], []
            for rid in self.order:
                if rid in self.normals:
                    order.append("normal")
                elif rid in self.faults:
                    order.append("fault")
                else:
                    continue
                order_ids.append(rid)
            an = self.applied_noise_info
            prop = app.get("proposal") or {"pos": None, "reason": "none"}

            def row(d):                         # 적용본 한 줄 — 엔진이 이번 적용에서 낸 그대로
                # 안 쓴 까닭도 그대로 넘긴다: dup_of = 같은 모터의 대표 녹음 id(정상 사본, 체크 실패 아님) · reason = 검사였다면
                # 보류됐을 이름(듣기용 견본, r86 round 2 K2 · K3). 엔진이 안 주면 null.
                return {"id": d.get("id"), "label": d.get("label"), "s": d.get("s"),
                        "used": d.get("used", True) is not False, "check": d.get("check"),
                        "stored": False, "dup_of": d.get("dup_of"), "reason": d.get("reason")}
            a_normals = [row(d) for d in (app.get("normals") or []) if isinstance(d, dict)]
            a_faults = [row(d) for d in (app.get("faults") or []) if isinstance(d, dict)]
            n_motor = app.get("n_motor")        # 엔진이 센 서로 다른 정상 모터 수(같은 파일 여러 번 = 한 대)
            if isinstance(n_motor, bool) or not isinstance(n_motor, int):
                n_motor = self._n_motors(self.applied_ids["normals"])   # 그 값을 안 주는 엔진이면 출처로 센다
            # 견본 수 = 엔진이 쓸 수 있다고 본 견본만(체크 실패 · 검사였다면 보류됐을 견본은 듣기용 — used=false,
            # 상태 · 대수에서 빠진다, r86 round 2 K2). 그 값을 안 주는 엔진이면 used 로, 목록도 없으면 넘긴 견본 수.
            n_fault = app.get("n_fault")
            if isinstance(n_fault, bool) or not isinstance(n_fault, int):
                n_fault = (sum(1 for d in a_faults if d["used"]) if isinstance(app.get("faults"), list)
                           else len(self.applied_ids["faults"]))
            return {
                "setup_rev": self.setup_rev, "applied_rev": self.applied_rev,
                "dirty": self.setup_rev != self.applied_setup_rev,
                "busy": busy,
                "noise": {"done": noise is not None, "id": self.noise_id,
                          "level_db": ni.get("level_db"), "profile": ni.get("profile"),
                          "peaks": ni.get("peaks"), "ok": ni.get("ok")},
                "normals": normals, "faults": faults,
                "order": order, "order_ids": order_ids,
                "unlocked": self.unlocked(),
                "proposal": {"pos": prop.get("pos"), "reason": prop.get("reason")},
                # n_normal = 엔진이 쓴 정상 녹음 수 · n_motor = 그중 서로 다른 모터 수(화면의 '기준 정상 N대').
                # normals · faults = 엔진이 이번 적용에서 낸 목록 그대로(used · check) — 초안을 고쳐도 바뀌지 않는다.
                "applied": {"n_normal": len(self.applied_ids["normals"]),
                            "n_motor": int(n_motor),
                            "n_fault": int(n_fault),
                            "normals": a_normals, "faults": a_faults,
                            "noise": ({"level_db": an.get("level_db"), "profile": an.get("profile"),
                                       "peaks": an.get("peaks"), "ok": an.get("ok")}
                                      if an else None),
                            "state": app.get("state") or "s0",
                            "map": app.get("map")},
                "state": app.get("state") or "s0",
                "draft_state": state_of(self._n_ok_normals(), self._n_motors(self.faults)),
                # 셋업 카드의 '정상 N대' · '판정은 5대부터 · N대 더' 는 녹음 수가 아니라 모터 수로 센다
                # (같은 파일을 여러 번 넣으면 한 대 — draft_state · unlocked 와 같은 약속)
                "draft_n_motor": self._n_ok_normals(),
                "draft_n_fault": self._n_motors(self.faults),
            }

    def session_snapshot(self) -> dict:
        with self.lock:
            return {"recs": [self.recs[r].summary(self.t0) for r in self.order if r in self.recs],
                    "counts": self.counts(), "session_rev": self.session_rev,
                    "motor_seq": self.motor_seq}

    # ── 예시 · 외부 녹음 ───────────────────────────────────────
    def _load_examples(self):
        """examples.json 을 읽는다. 없거나 깨졌거나 열 수 없으면 예시 없이 뜬다(한 줄 로그)."""
        man = self.examples_dir / "examples.json"
        try:
            if not man.is_file():
                return
        except OSError as e:
            # Python 3.10 의 is_file 은 '없음' 밖의 stat 오류(권한 없음 · 이름이 너무 김 등)를 그대로 올린다 — 그게
            # Session() 을, 곧 서버 시작을 끝냈다(r86 round 2 F21). 마이크 데모까지 막지 않는다.
            print(f"[examples] cannot open examples.json ({type(e).__name__}) - no examples listed")
            return
        try:
            meta = json.loads(man.read_text(encoding="utf-8"))
        except Exception as e:
            print(f"[examples] cannot read examples.json: {e}")
            return
        items, presets = meta, None
        if isinstance(meta, dict):
            presets = meta.get("presets")
            items = meta.get("items") or meta.get("examples") or meta.get("files") or []
        if not isinstance(items, list):
            print("[examples] examples.json has no item list - ignored")
            return
        import soundfile as sf
        for it in items:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            sid = str(it["id"])
            path = self.examples_dir / str(it.get("file") or f"{sid}.wav")
            try:                                # 헤더를 실제로 해독해 본다(크기 문턱이 아니라 내용으로)
                inf = sf.info(str(path))
                dur = inf.frames / float(inf.samplerate)
                if inf.frames <= 0:
                    raise RuntimeError("no frames")
            except Exception as e:
                print(f"[examples] skipped {sid}: {e}")
                continue
            role = str(it.get("role", ""))
            # quiet_head = 그 파일이 조용한 머리(방 소음)로 시작하는가 — 생성기가 적어 둔 값 그대로(true · false), 모르면
            # null. 페이지가 '고르자마자 시작'을 정할 때 쓴다: false 면 파일 처음부터 담고('start'), 아니면 자동 시작을
            # 기다린다('resume'). stored 는 manifest 에 무엇이 적혀 있든 읽지 않는다(칸만 남긴다, 늘 False).
            qh = it.get("quiet_head")
            self.examples.append({"id": sid, "label": str(it.get("label") or sid),
                                  "role": role, "kind": _role_kind(role),
                                  "stored": False,
                                  "quiet_head": qh if isinstance(qh, bool) else None,
                                  "note": it.get("note"), "dur_s": round(dur, 3), "_path": path,
                                  "_intent": it.get("intent"), "_onset": it.get("onset_s")})
        self.presets = self._resolve_presets(presets)

    def _resolve_presets(self, given):
        """예시 묶음 → {noise: id, normals: [id], faults: [id]}.
        examples.json 의 presets(항목이 id 문자열이든 {id, label, …} 든)가 있으면 그것을, 없으면 config.PRESETS.
        항목에 다른 칸(옛 manifest 의 stored 등)이 적혀 있어도 id 만 읽는다 — 묶음은 녹음에 아무 표시도 달지 않는다."""
        ids = {e["id"]: e for e in self.examples}
        out = {}
        src = given if isinstance(given, dict) and given else C.PRESETS

        def norm(lst):
            res = []
            if lst is None:
                return res
            if not isinstance(lst, list):       # 손으로 고친 manifest: 그 칸만 비우고 서버는 뜬다(r86 F21)
                print("[examples] a preset field is not a list - ignored")
                return res
            for x in lst:
                sid = x.get("id") if isinstance(x, dict) else x
                if not sid:
                    continue
                res.append(str(sid))
            return res

        for name, spec in src.items():
            try:                                # 묶음 하나가 이상해도 그 묶음만 빠진다(서버 시작은 막지 않는다)
                noise, normals, faults = None, [], []
                if isinstance(spec, dict):
                    nz = spec.get("noise")
                    noise = (nz.get("id") if isinstance(nz, dict) else nz) or None
                    normals = norm(spec.get("normals"))
                    faults = norm(spec.get("faults"))
                elif isinstance(spec, list):           # id 목록이면 예시의 role 로 가른다
                    for sid in norm(spec):
                        e = ids.get(sid)
                        if e is None:
                            continue
                        if e["kind"] == "noise":
                            noise = sid
                        elif e["kind"] == "normal":
                            normals.append(sid)
                        elif e["kind"] == "fault":
                            faults.append(sid)
                out[str(name)] = {"noise": None if noise is None else str(noise), "normals": normals,
                                  "faults": faults}
            except Exception as e:
                print(f"[examples] a preset entry could not be read ({type(e).__name__}) - ignored")
        out.setdefault("clear", {"noise": None, "normals": [], "faults": []})
        return out

    def intent_of(self, sid):
        """examples.json 의 intent({range, axis, also}) — selftest 가 엔진과 맞대 본다(성능 주장 아님)."""
        e = next((x for x in self.examples if x["id"] == sid), None)
        return (e or {}).get("_intent")

    def onset_of(self, sid):
        e = next((x for x in self.examples if x["id"] == sid), None)
        v = (e or {}).get("_onset")
        return float(v) if isinstance(v, (int, float)) else None

    def _load_library(self, library_dir):
        d = library_dir or C.LIBRARY_DIR
        if not d:
            return
        # 폴더를 못 읽어도(권한 없음 · macOS 개인정보 보호 폴더 · 분리된 디스크) 서버는 뜬다 — 마이크 데모까지
        # 막지 않는다(r86 F21). 로그에는 오류 종류만, 경로는 찍지 않는다.
        try:
            p = Path(d).expanduser()
            found = p.is_dir()
        except (OSError, RuntimeError, ValueError) as e:
            print(f"[library] cannot open the external recordings folder ({type(e).__name__}) - "
                  "no external recordings listed")
            return
        if not found:
            print("[library] folder not found - no external recordings listed")
            return
        if _inside_repo(p):
            print("[library] WARN: the external recordings folder is inside the repo tree - "
                  "keep customer recordings outside the repository")
        import soundfile as sf

        def _listed(f):
            try:
                return f.suffix.lower() in C.LIBRARY_EXTS and f.is_file()
            except OSError:                     # 항목 하나의 stat 실패 = 그 항목만 건너뛴다
                return False
        try:
            files = sorted(f for f in p.iterdir() if _listed(f))
        except OSError as e:
            print(f"[library] cannot list the external recordings folder ({type(e).__name__}) - "
                  "no external recordings listed")
            return
        # 엔진은 12 kHz(ENG_FMAX)까지 본다 — 그 두 배보다 낮은 rate 로 녹음한 파일은 위쪽 대역이 비어 있어,
        # 48 kHz 기준과 견주면 멀쩡한 모터도 '범위 밖'이 된다(r86 F15: 16 kHz 녹음이 s=4.5). 목록에 넣지 않는다.
        min_sr = 2.0 * float(C.ENG_FMAX)
        n_skip = n_low = 0
        for f in files:
            try:
                inf = sf.info(str(f))
                if inf.frames <= 0:
                    raise RuntimeError("no frames")
                sr = int(inf.samplerate)
            except Exception:
                n_skip += 1
                continue
            if sr < min_sr:
                n_low += 1
                continue
            lid = f"L{len(self.library) + 1:02d}"
            self.library.append({"id": lid, "label": lid, "dur_s": round(inf.frames / float(sr), 3),
                                 "sr": sr, "quiet_head": None, "_path": f})
        if n_low:
            print(f"[library] {n_low} file(s) recorded below {min_sr:.0f} Hz not listed - "
                  f"their top analysis bands (up to {float(C.ENG_FMAX) / 1000:g} kHz) are empty")
        # 파일 이름은 찍지 않는다 — 고객 · 품번이 들어 있을 수 있다. 순서 = 파일 이름 순.
        print(f"[library] {len(self.library)} file(s) listed as L01..L{len(self.library):02d} "
              f"(sorted by file name)" + (f", {n_skip} unreadable skipped" if n_skip else ""))

    def _scan_library_starts(self):
        """외부 녹음마다 quiet_head 를 채운다: 그 파일을 처음부터 재생하면 모터 시작이 저절로 잡히는가(true · false),
        시간 안에 못 살폈거나 못 읽었으면 None(모름). 화면이 이 값으로 '고르면 바로 시작'을 정한다 — true · 모름이면 자동
        시작을 기다리고('resume'), false 면 파일 처음부터 담는다('start'). 예시는 생성기가 적어 둔 값(examples.json)을 쓴다.

        현장 녹음은 모터가 이미 도는 중에 시작한 것이 흔하다 — 그런 파일은 자동 시작이 영영 안 걸려, 고르고 기다려도
        아무것도 담기지 않았다. 살피는 규칙은 따로 만들지 않고 실제 trigger 를 그대로 돌린다(quiet_head_of).
        서버 시작을 LIBRARY_HEAD_BUDGET_S 보다 오래 붙잡지 않는다. 로그에는 개수만(파일 이름은 찍지 않는다)."""
        if not self.library:
            return
        # 처음 한 번의 준비(scipy.signal 을 처음 불러오는 것 · 필터 설계)는 시간 상한에 넣지 않는다 — 서버를 막 띄운 직후에는
        # 그것만으로 몇 초가 걸려, 첫 파일 하나만 살피고 나머지가 모두 '모름'으로 남았다(2026-12-17 실측).
        try:
            quiet_head_of(np.zeros(int(0.2 * C.SR), dtype=np.float32))
        except Exception:
            pass
        t_end = time.monotonic() + float(C.LIBRARY_HEAD_BUDGET_S)
        n_done = n_auto = n_head = n_open = n_bad = 0
        for e in self.library:
            if time.monotonic() >= t_end:
                break
            n_done += 1
            try:
                x, whole = load_head(e["_path"], C.LIBRARY_HEAD_SCAN_S)
                e["quiet_head"] = quiet_head_of(x, whole)
            except Exception:                   # 못 읽는 파일 = 모름(고르면 그때 오류로 알린다)
                n_bad += 1
                continue
            n_auto += e["quiet_head"] is True
            n_head += e["quiet_head"] is False
            n_open += e["quiet_head"] is None
        left = len(self.library) - n_done
        wait = n_open + n_bad + left            # 모름으로 남은 파일 — 화면은 자동 시작을 기다린다
        print(f"[library] start check: {n_auto} file(s) start by themselves (quiet head), {n_head} are recorded "
              f"from the file start"
              + (f", {wait} undecided and wait for the motor start ("
                 + ", ".join(t for t in (f"{n_open} with no start in the first {float(C.LIBRARY_HEAD_SCAN_S):g} s" if n_open else "",
                                         f"{n_bad} unreadable" if n_bad else "",
                                         f"{left} not checked within {float(C.LIBRARY_HEAD_BUDGET_S):g} s" if left else "")
                             if t) + ")" if wait else ""))

    def examples_payload(self):
        return [{k: v for k, v in e.items() if not k.startswith("_")} for e in self.examples]

    def library_payload(self):
        return [{"id": e["id"], "label": e["label"], "dur_s": e["dur_s"],
                 "resampled": e["sr"] != C.SR, "quiet_head": e.get("quiet_head")} for e in self.library]

    def find_source(self, kind, sid):
        if kind == "example":
            return next((e for e in self.examples if e["id"] == sid), None)
        if kind == "library":
            return next((e for e in self.library if e["id"] == sid), None)
        if kind == "file" and self.cli_file is not None and str(sid) == "0":
            return {"id": "0", "label": self.cli_file[0]}
        return None

    def set_cli_file(self, label, audio, path=None):
        """--file 로 준 파일. 출처 식별자는 그 절대 경로의 digest(경로를 못 받았으면 내용의 digest) —
        같은 파일로 만든 셋업 녹음과 검사 녹음을 같은 모터로 묶는 데만 쓰고, 경로 자체는 어디에도 싣지 않는다."""
        self.cli_file = (label, np.ascontiguousarray(audio, dtype=np.float32))
        h = hashlib.blake2b(digest_size=8)
        try:
            if path is None:
                raise ValueError("no path")
            h.update(os.fsencode(os.path.abspath(os.path.expanduser(str(path)))))
        except Exception:
            h = hashlib.blake2b(self.cli_file[1].tobytes(), digest_size=8)
        self._cli_key = "file:" + h.hexdigest()

    def load_source(self, kind, sid):
        """예시 · 외부 녹음 · CLI 파일 → (audio float32 @ SR, info). 실패는 (None, None) + 한 줄 로그.
        해독본은 몇 개만 기억해 둔다(외부 폴더가 클 수 있다)."""
        if kind == "file":
            if self.cli_file is None or str(sid) != "0":
                return None, None
            return self.cli_file[1], {"id": "0", "label": self.cli_file[0], "kind": "file"}
        e = self.find_source(kind, sid)
        if e is None:
            return None, None
        key = (kind, sid)
        with self.lock:
            a = self._cache.get(key)
            if a is not None:
                self._cache.move_to_end(key)
        if a is None:
            try:
                a = load_audio(e["_path"], label=e["label"])
            except Exception as ex:
                # 해독기 오류 문자열에는 절대 경로 · 파일 이름이 들어 있다 — 외부 녹음은 label 과 오류 종류만(r86 F24)
                why = ex if kind == "example" else type(ex).__name__
                print(f"[{'examples' if kind == 'example' else 'library'}] cannot read {e['label']}: {why}")
                return None, None
            with self.lock:
                self._cache[key] = a
                while len(self._cache) > C.LIBRARY_CACHE:
                    self._cache.popitem(last=False)
        info = {"id": e["id"], "label": e["label"], "kind": kind, "role": e.get("role")}
        return a, info

    def source_url(self, kind, sid):
        return f"/src/{kind}/{sid}.wav"


def auto_start_sample(x):
    """x(float32 @ SR, 파일의 처음부터)를 재생했을 때 모터 시작 trigger 가 거는 자리(sample) 또는 None.
    파이프라인이 파일을 고르고 재생한 직후에 하는 것과 같은 순서로 실제 trigger 를 돌린다: 새 입력이라 방 소음 기준이
    비어 있고(_on_source_switch 의 reset), 재생을 누르면 먼저 조용함을 요구하며(_on_resumed 의 hold), 전환 경계 뒤
    TRIG_SWITCH_GUARD_S 는 보지 않는다. trigger 를 고치지 않고 부르기만 한다 — 그 규칙이 바뀌면 이 답도 같이 바뀐다."""
    det = StartDetector()
    det.trigger.hold()
    return det.feed(0, x, int(round(C.TRIG_SWITCH_GUARD_S * C.SR)))


def quiet_head_of(x, whole=True):
    """이 소리를 파일로 재생하면 모터 시작이 저절로(쓸 만한 자리에서) 잡히는가 → True · False · None(모름).
    whole = x 가 파일 전체인가(False = 앞부분만 읽었다).
    - 잡힌다 → True. 다만 잡힌 자리 뒤에 남은 소리가 한 번 녹음의 최소 길이(REC_MIN_S)보다 짧으면 False — 파일 끝
      가까이의 level 변화에 걸린 것이라 그 녹음은 '짧음'으로 보류된다. 파일 처음부터 담는 쪽이 낫다.
    - 끝까지 안 잡힌다 → False(모터가 이미 도는 중에 시작한 녹음 · 머리가 너무 짧은 녹음).
    - 앞부분만 읽었는데 안 잡혔다 → None(더 뒤에서 시작할 수도 있다 — 자동 시작을 기다리게 둔다)."""
    t0 = auto_start_sample(x)
    if t0 is None:
        return False if whole else None
    return bool(not whole or (len(x) - int(t0)) >= C.REC_MIN_S * C.SR)


def _noise_db(ni):
    """방 소음 측정(noise_info)의 level(dBFS) 또는 None. 측정에 실패한 소음(ok=false: 디지털 무음 · 깨진 녹음)은 기준이
    아니다 — 엔진도 '방 소음을 안 잰 것'으로 친다(r86 round 2 K6). 그대로 쓰면 무음 10초가 −197 dBFS 기준이 되어 상태 줄에
    '방 소음보다 +177 dB' 가 떴고, trigger 의 예비 기준(broadband)도 모든 소리를 시작으로 봤다."""
    if not isinstance(ni, dict) or ni.get("ok") is False:
        return None
    v = ni.get("level_db")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
        return None
    return float(v)


def _role_kind(role: str) -> str:
    r = (role or "").lower()
    if "noise" in r or r == "room":
        return "noise"
    if r.startswith("normal"):
        return "normal"
    if r.startswith("fault") or r == "stored":
        return "fault"
    return "other"


def _inside_repo(p: Path) -> bool:
    try:
        p.resolve().relative_to(C.REPO)
        return True
    except Exception:
        return False


def inside_repo(p) -> bool:
    return _inside_repo(Path(p))
