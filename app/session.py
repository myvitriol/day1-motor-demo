"""녹음 장부 · 셋업 초안(draft)과 적용본(applied) · 예시/외부 녹음 목록.

click calib.py 의 상태 기계를 옮겼다(통계는 버렸다). 그쪽 원칙이 그대로 산다:
- **모은 것은 초안이다.** 데모 화면은 '데모 화면에 적용'(사람의 Apply)을 누를 때까지 옛 기준으로 돈다.
  click 의 보정이 문턱을 스스로 옮기지 않은 것과 같은 이유 — "아까는 범위 안이었는데 왜 지금은?" 에
  답할 수 있어야 한다.
- **제안만 한다.** 기준 자리 제안(proposal)은 보여 주기만 하고 dial 은 사람이 옮긴다.
- **잘못된 기준은 못 들어온다.** 체크에 걸린 정상은 엔진이 기준에 넣지 않는다(견본은 듣기용으로 남긴다).
- **무엇이 열리는지(unlocked)는 서버가 정한다** — 페이지가 개수로 다시 계산하지 않는다(click 과 같은 원칙).
- **예시 묶음은 옆에서 만든다**(prepare). 엔진이 그 기준을 받아들인 뒤에야 초안이 바뀐다(commit_applied) — 실패하면 아무것도 바뀌지 않는다.
- **판정에는 그것을 잰 기준의 번호가 붙어 다닌다**(applied_rev). 목록에는 지금 적용본으로 잰 판정만 싣는다.

이름: 정상은 모터마다 N1 · N2 …, 같은 모터를 또 담으면 N1-2 · N1-3, 불량 견본 F1 · F2 …, 데모 화면 검사 M01 · M02 …,
방 소음은 '방 소음'. 이름은 **녹음을 시작할 때 잡아 둔다**(reserve_label) — 듣는 동안 셋업이 바뀌어도 화면에 나간 이름이 결과까지
그대로다. 녹음 id(R0001…)는 **프로세스 동안 다시 쓰지 않는다** — 엔진이 id 로 실시간 단위를 기억하므로, 세션을 비운 뒤 같은 id 를
다른 녹음에 주면 옛 단위가 붙는다.

같은 모터를 두 대로 세지 않는다: 녹음마다 **모터 이름표**(motor)를 시작할 때 고정한다 — 예시는 manifest 의 motor(ex:…),
외부 녹음 · CLI 파일은 그 파일(같은 파일 = 같은 모터), 마이크는 녹음마다 새 모터이고 '같은 모터 한 번 더'(same_as)일 때만
그 정상 녹음의 이름표를 물려받는다. 상태(한 대 기준 · 여러 대)와 개수는 전부 이 이름표로 센다. 마이크로 한 대를 여러 번
담으면서 same_as 를 안 쓴 것은 서버가 알아볼 수 없다. 같은 **소리**(복사한 파일 · 파일의 조각)는 이름표와 상관없이 엔진이 내용으로
알아본다 — 초안의 개수도 같은 소리는 한 번만 센다(_draft_stats).

경로는 밖으로 나가지 않는다: 외부 녹음은 L01… label 로만, 예시는 id 로만 보낸다.

스레드: 상태를 바꾸는 메서드는 파이프라인 스레드에서만 부른다. HTTP · hello · 엔진 스레드는 lock 을 잡고 읽는다.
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
from .audio import _COARSE, read_audio

ROLE_OF = {"normal": "normal", "fault": "fault", "inspect": "test", "noise": "noise"}
NOISE_LABEL = "방 소음"                        # 화면에 그대로 나가는 이름(로그에는 쓰지 않는다)
ANA_WIN_N = int(round(C.ANA_WIN_S * C.SR))     # 판정 단위(10초)와 간격(2.5초), sample
ANA_HOP_N = int(round(C.ANA_HOP_S * C.SR))


def n_windows(n_samples: int) -> int:
    """녹음 하나의 10초 단위 수(2.5초 간격, 겹침) — 엔진과 같은 식."""
    return 0 if n_samples < ANA_WIN_N else (int(n_samples) - ANA_WIN_N) // ANA_HOP_N + 1


def state_of(n_motor: int, n_block: int, n_fault: int):
    """(상태, 장면) — 엔진의 규칙과 같다. n_block = 쓸 수 있는 겹치지 않는 10초 수(한 대일 때만 본다)."""
    if n_motor == 1 and n_block >= C.BASE_MIN_BLOCKS:
        return "base", "S"
    if n_motor >= C.N_FOR_VERDICT:
        return "range", "M"
    if n_motor >= 1:
        return "diff", None
    return ("faults" if n_fault > 0 else "s0"), None


def check_ok(check) -> bool:
    return bool(check is None or check.get("ok", True))


def at_dial(v, pos, units=None):
    """판정 하나를 판정 기준 자리 pos 로 읽는다 → 새 dict(읽을 판정이 없으면 v 그대로). 결과의 verdict · window · window.take · 감도
    시연의 단 · 장부에 적어 둔 판정이 전부 이 함수 하나를 거친다 — 자리를 옮긴 뒤 어느 화면은 안, 어느 화면은 밖이 되지 않게.
    안/밖은 엔진이 낸 ring_in[pos] 그대로다(다시 비교하지 않는다: 보낸 r 은 반올림한 값이다). ring_in 이 비었으면(hold · none ·
    locked) 판정이 아니므로 건드리지 않는다. units = 표결한 단위들(votes) — 안 · 밖 개수를 다시 센다."""
    if not isinstance(v, dict) or v.get("kind") not in ("in", "out"):
        return v
    inside = (v.get("ring_in") or {}).get(str(pos))
    if inside is None:
        return v
    m = float(C.RANK_MARGIN[pos])
    out = dict(v, kind="in" if inside else "out")
    if units is not None and v.get("margin") != m:    # 엔진이 이미 이 자리로 센 개수면 그대로 둔다
        n_in = sum(1 for u in units if (u.get(str(pos)) if isinstance(u, dict) else u <= m))
        out["n_in"], out["n_out"] = n_in, len(units) - n_in
    if "margin" in v:
        out["margin"] = m
    return out


def votes(windows) -> list:
    """결과의 windows 에서 표결한 단위들(at_dial 의 units) — 단위마다 엔진이 반올림 전 값으로 낸 자리별 안/밖(ring_in). 반올림한 r 로 다시
    세면 1.0002 가 1.000 이 되어 '밖'인데 '안 9 · 밖 0' 이 된다. 그 칸이 없는 결과(엔진 v2.3 까지)는 반올림한 r 로 센다."""
    out = []
    for w in windows or []:
        ring = w.get("ring_in")
        if isinstance(ring, dict):
            if any(x is not None for x in ring.values()):      # 셋 다 null = 세지 않는 단위
                out.append(ring)
        elif w.get("vote") and w.get("r") is not None:
            out.append(w["r"])
    return out


def passed(windows) -> list:
    """결과의 windows 에서 단위마다 '쓸 수 있는 10초였나'(체크 통과) — 녹음 순서 그대로. 기록 화면의 5축 그림이 못 쓰는 단위의 점을
    빼는 데 쓴다(데모 화면은 결과의 windows 로 같은 일을 한다)."""
    return [(w.get("check") or {}).get("ok") is not False for w in windows or []]


def audio_digest(audio) -> str:
    """소리 전체(float32 sample)의 digest — 같은 소리를 두 번 담았는지 본다."""
    return hashlib.blake2b(np.ascontiguousarray(audio, dtype=np.float32), digest_size=16).hexdigest()


def engine_inputs(noise, normals, faults, setup_rev=None) -> dict:
    """엔진 apply 에 넘길 것 {noise, noise_id, normals, faults, setup_rev} — 녹음(Take)들에서."""
    return {"noise": None if noise is None else noise.audio, "noise_id": None if noise is None else noise.id,
            "normals": [t.as_engine() for t in normals], "faults": [t.as_engine() for t in faults], "setup_rev": setup_rev}


class Names:
    """셋업 녹음의 이름 번호: 새 모터 N1 · N2 …, 같은 모터를 또 담으면 N1-2 · N1-3, 불량 F1 · F2 …. 지운 번호는 다시 쓰지 않는다."""

    def __init__(self):
        self.n = self.f = 1                     # 다음 새 모터 · 다음 불량의 번호
        self.motors = {}                        # 모터 이름표 → [번호, 그 모터로 나간 이름 수]

    def take(self, purpose, motor, again):
        """다음 이름 → (이름, 기록). again = 그 모터의 정상 녹음이 이미 있다. 기록은 give_back 에 돌려준다."""
        if purpose == "fault":
            self.f += 1
            return f"F{self.f - 1}", ("fault", self.f - 1, 1, None)
        if again and motor in self.motors:
            row = self.motors[motor]
            row[1] += 1
            return f"N{row[0]}-{row[1]}", ("normal", row[0], row[1], motor)
        self.n += 1
        self.motors[motor] = [self.n - 1, 1]
        return f"N{self.n - 1}", ("normal", self.n - 1, 1, motor)

    def give_back(self, book):
        """버린 녹음의 이름을 되돌린다 — **자기가 잡은 것이** 그 줄의 마지막 이름일 때만. 그 사이 남이 잡은 번호를 되돌리면 같은 이름이
        두 번 나간다(N2 · N2-2 · N2-2)."""
        kind, no, count, motor = book
        if kind == "fault":
            if self.f == no + 1:
                self.f = no
        elif self.motors.get(motor) == [no, count]:
            if count > 1:
                self.motors[motor][1] = count - 1
            elif self.n == no + 1:
                self.n = no
                del self.motors[motor]


class Take:
    """녹음 1건. audio 는 float32 @ SR — 만든 뒤 바꾸지 않는다(여러 스레드가 읽고, 엔진은 sample 로 같은 녹음을 알아본다)."""

    __slots__ = ("id", "label", "role", "audio", "trigger", "t0_abs", "created", "check", "n_block_valid", "motor",
                 "memo", "source", "sr_orig", "analysis", "disp", "noise_info", "_digest")

    def __init__(self, rid, label, role, audio, trigger, t0_abs=None, check=None, motor=None, source=None,
                 sr_orig=None, digest=None):
        self.id, self.label, self.role = rid, label, role
        self.audio = np.ascontiguousarray(audio, dtype=np.float32)
        self.trigger = trigger                  # "button" | "file" | "import"
        self.t0_abs = None if t0_abs is None else int(t0_abs)
        self.created = time.time()
        self.check = check                      # 엔진 체크 {ok, flags, n_win, n_valid, counts} 또는 None(아직)
        self.n_block_valid = None               # 쓸 수 있는 겹치지 않는 10초 수 — 엔진이 낸 값(아직 모르면 None)
        self.motor = motor                      # 모터 이름표(방 소음 · 마이크 검사는 None)
        self.memo = ""
        self.source = source                    # {"kind","id","label"} — 출처(경로 아님)
        self.sr_orig = sr_orig                  # 파일의 원래 sample rate(마이크는 None)
        self.analysis = None                    # {"applied_rev","axes","verdict","units","state","scene"} 마지막 분석(verdict 는 엔진이 낸 그대로)
        self._digest = digest                   # 소리의 digest(셋업 녹음은 엔진 스레드에서 미리 낸다)
        self.disp = None                        # 표시 묶음 cache (기준과 무관)
        self.noise_info = None

    @property
    def dur_s(self) -> float:
        return round(len(self.audio) / C.SR, 3)

    @property
    def n_win(self) -> int:
        return n_windows(len(self.audio))

    @property
    def n_block(self) -> int:
        return len(self.audio) // ANA_WIN_N

    @property
    def blocks_ok(self) -> int:
        """기준으로 셀 수 있는 겹치지 않는 10초 수(엔진이 아직 안 봤으면 길이로)."""
        return self.n_block if self.n_block_valid is None else int(self.n_block_valid)

    @property
    def digest(self) -> str:
        if self._digest is None:
            self._digest = audio_digest(self.audio)
        return self._digest

    def set_analysis(self, res: dict, applied_rev: int):
        """분석 결과에서 목록 · /rec/{id} 가 다시 보여 줄 것만 적어 둔다. 판정은 엔진이 낸 그대로 — 읽을 때 자리에 맞춘다(judged).
        더 새 기준으로 잰 것이 이미 있으면 바꾸지 않는다(늦게 끝난 /rec 의 분석)."""
        if res.get("disp") is not None:
            self.disp = res["disp"]
        if self.analysis is None or self.analysis["applied_rev"] <= applied_rev:
            self.analysis = {"applied_rev": applied_rev, "axes": res.get("axes"), "verdict": res.get("verdict"),
                             "units": votes(res.get("windows")), "passed": passed(res.get("windows")),
                             "state": res.get("state"), "scene": res.get("scene")}

    def judged(self, pos, applied_rev=None) -> dict:
        """마지막 분석 {applied_rev, axes, verdict, state, scene} — 판정은 판정 기준 자리 pos 로 읽는다. applied_rev 를 주면 그 기준으로
        잰 것만: 분석한 적이 없거나 다른 기준으로 잰 것이면 {}."""
        a = self.analysis
        if a is None or (applied_rev is not None and a["applied_rev"] != applied_rev):
            return {}
        return dict(a, verdict=at_dial(a["verdict"], pos, a["units"]))

    def meta(self) -> dict:
        return {"motor": self.motor, "role": self.role, "sr_orig": self.sr_orig, "dur_s": self.dur_s}

    def as_engine(self):
        """엔진 apply 의 take = (id, label, audio, meta)."""
        return (self.id, self.label, self.audio, self.meta())

    def set_check(self, d):
        """엔진이 낸 체크(적용본 한 줄 · 결과의 rec · check())를 받아 적는다."""
        if not isinstance(d, dict):
            return
        chk = d.get("check") if isinstance(d.get("check"), dict) else (d if "flags" in d else None)
        if chk is not None:
            self.check = {k: chk.get(k) for k in ("ok", "flags", "n_win", "n_valid", "counts")}
        if d.get("n_block_valid") is not None:
            self.n_block_valid = int(d["n_block_valid"])

    def summary(self, t0_session: float, pos, applied_rev) -> dict:
        """목록의 한 줄. applied_rev(줄) = 이 녹음을 마지막으로 잰 기준의 번호. 그것이 지금 적용본(applied_rev)이 아니면 판정은 비운다 —
        기준을 비운 뒤에 목록에 옛 '안'이 남지 않게."""
        v = self.judged(pos, applied_rev).get("verdict") or {}
        return {"id": self.id, "label": self.label, "role": self.role, "motor": self.motor, "dur_s": self.dur_s,
                "n_win": self.n_win, "n_block": self.n_block, "trigger": self.trigger,
                "check": self.check, "memo": self.memo, "t_s": round(self.created - t0_session, 1),
                "applied_rev": (self.analysis or {}).get("applied_rev"), "verdict": v.get("kind"), "r": v.get("r")}


class Session:
    def __init__(self, examples_dir=None, library_dir=None):
        self.lock = threading.RLock()
        self.t0 = time.time()
        self.examples_dir = Path(examples_dir or C.EXAMPLES_DIR)
        self.examples = []                      # [{id, label, role, kind, scene, motor, use, dur_s, note, _path, _sr, _intent}]
        self.presets = {}                       # name → {noise, normals, faults}
        self.library = []                       # [{id, label, dur_s, sr, _path}]
        self.cli_file = None                    # (label, audio, sr) — --file 로 준 파일
        self._cli_key = None                    # 그 파일의 출처 식별자 'file:<digest>'(경로 자체는 담지 않는다)
        self._cache = OrderedDict()             # (kind, id) → (audio, 원본 rate) (LRU)
        self._seq = 0                           # 녹음 id — 프로세스 동안 단조 증가
        self.setup_rev = 0
        self.applied_rev = 0
        self.session_rev = 0
        self._load_examples()
        self._load_library(library_dir)
        self._clear_session()

    # ── 초기화 ──────────────────────────────────────────────────
    def _clear_session(self):
        self.recs = {}                          # id → Take
        self.order = []                         # 녹음 순서(id)
        self.n_inspect = 0                      # 데모 화면에서 검사한 수
        self._m_next = 1                        # 다음 검사의 번호(M01 …)
        self._held = {}                         # 진행 중인 녹음 id → (이름, 그 이름의 기록) — reserve_label
        self._clear_setup()
        self.applied = None                     # 엔진 AppliedInfo 그대로(적용본)
        self.applied_setup_rev = self.setup_rev
        self.applied_ids = {"noise": None, "normals": [], "faults": []}

    def _clear_setup(self):
        self.noise_id = None
        self.normals = []                       # 초안 정상 id (녹음 순서)
        self.faults = []                        # 초안 불량 id
        self.names = Names()

    # ── 이름 · id ───────────────────────────────────────────────
    def new_id(self) -> str:
        with self.lock:
            self._seq += 1
            return f"R{self._seq:04d}"

    def _known_motor(self, motor) -> bool:
        """이 모터의 정상 녹음이 초안에 남아 있거나 지금 듣는 중이다(예약) — 그러면 다음 것은 그 번호를 잇는다(N1-2)."""
        return motor is not None and (any(r in self.recs and self.recs[r].motor == motor for r in self.normals)
                                      or any(b is not None and b[0] == "normal" and b[3] == motor for _l, b in self._held.values()))

    def reserve_label(self, rid, purpose: str, motor=None) -> str:
        """녹음 rid 의 이름을 정하고 그 번호를 잡아 둔다(녹음을 시작할 때). 듣는 동안 다른 녹음을 가져오거나 지워도 이 이름은 그대로고,
        남이 같은 번호를 받지 않는다 — 화면에 N1-2 로 시작한 녹음은 N1-2 로 저장된다."""
        with self.lock:
            book = None
            if purpose == "noise":
                label = NOISE_LABEL
            elif purpose == "inspect":
                no, self._m_next = self._m_next, self._m_next + 1
                label, book = f"M{no:02d}", ("inspect", no, 1, None)
            else:
                label, book = self.names.take(purpose, motor, self._known_motor(motor))
            self._held[rid] = (label, book)
            return label

    def release_label(self, rid):
        """버린 녹음의 이름을 돌려놓는다 — 그 뒤에 잡힌 번호가 없으면 다음 녹음이 같은 이름을 쓴다."""
        with self.lock:
            _label, book = self._held.pop(rid, (None, None))
            if book is None:
                return
            if book[0] != "inspect":
                self.names.give_back(book)
            elif self._m_next == book[1] + 1:
                self._m_next = book[1]

    # ── 장부 변경 (파이프라인 스레드) ──────────────────────────
    def add_take(self, rid, purpose, audio, trigger, t0_abs=None, motor=None, source=None, sr_orig=None,
                 digest=None) -> Take:
        with self.lock:
            role = ROLE_OF[purpose]
            if rid not in self._held:               # 가져오기는 듣는 시간이 없다 — 지금 이름을 정한다
                self.reserve_label(rid, purpose, motor)
            label = self._held.pop(rid)[0]
            tk = Take(rid, label, role, audio, trigger, t0_abs, motor=None if role == "noise" else motor,
                      source=source, sr_orig=sr_orig, digest=digest)
            self._put(tk)
            return tk

    def _put(self, tk, evict=True):
        """녹음 하나를 장부에(lock 안에서). 셋업 녹음이면 초안에도. evict=False = 부르는 쪽이 다 넣은 뒤에 한 번 비운다(_evict)."""
        self.recs[tk.id] = tk
        self.order.append(tk.id)
        if tk.role == "noise":
            self._replace_noise(tk.id)
        elif tk.role == "test":
            self.n_inspect += 1
        else:
            (self.normals if tk.role == "normal" else self.faults).append(tk.id)
            self.setup_rev += 1
        self.session_rev += 1
        if evict:
            self._evict()

    @staticmethod
    def _imported(rid, label, motor, d) -> Take:
        """가져온 파일 하나 {role, audio, info, source, digest, noise_info | check} → 녹음."""
        tk = Take(rid, label, ROLE_OF[d["role"]], d["audio"], "import", motor=None if d["role"] == "noise" else motor,
                  source=d["source"], sr_orig=d["info"].get("sr_orig"), digest=d.get("digest"))
        tk.noise_info = d.get("noise_info")
        tk.set_check(d.get("check"))
        return tk

    def add_import(self, d) -> Take:
        """가져온 파일 하나를 초안에 담는다."""
        with self.lock:
            rid = self.new_id()
            motor = d["info"].get("motor") or f"take:{rid}"
            label = self.reserve_label(rid, d["role"], motor)
            del self._held[rid]
            tk = self._imported(rid, label, motor, d)
            self._put(tk)
            return tk

    def prepare(self, items) -> dict:
        """가져온 파일들로 새 셋업을 **옆에** 만든다 → {takes, names, inp(엔진 apply 에 넘길 것)}. 지금 초안 · 적용본은 그대로다 —
        commit_applied(aside=…) 가 바꾼다. 이름은 빈 셋업에 차례로 담은 것과 같다."""
        names, takes = Names(), []
        for d in items:
            rid, label = self.new_id(), NOISE_LABEL
            motor = d["info"].get("motor") or f"take:{rid}"
            if d["role"] != "noise":
                label, _book = names.take(d["role"], motor, motor in names.motors)
            takes.append(self._imported(rid, label, motor, d))
        by = {r: [t for t in takes if t.role == r] for r in ("noise", "normal", "fault")}
        return {"takes": takes, "names": names, "inp": engine_inputs((by["noise"] or [None])[-1], by["normal"], by["fault"])}

    def setup_total_s(self, replace_noise=False) -> float:
        """메모리에 있는 셋업 녹음(초안 + 적용본) 길이의 합(초). replace_noise = 새 방 소음이 들어올 자리 — 그때 비워질 지금 것은 뺀다."""
        with self.lock:
            skip = self.noise_id if replace_noise and self.noise_id not in self._applied_set() else None
            return sum(t.dur_s for r, t in self.recs.items() if t.role != "test" and r != skip)

    def in_setup(self, rid) -> bool:
        """지금 초안에 있는 녹음인가."""
        with self.lock:
            return rid is not None and (rid == self.noise_id or rid in self.normals or rid in self.faults)

    def _replace_noise(self, rid):
        old = self.noise_id
        self.noise_id = rid
        self.setup_rev += 1
        if old and old != rid and old not in self._applied_set():
            self._drop(old)

    def set_noise_info(self, rid, info):
        with self.lock:
            tk = self.recs.get(rid)
            if tk is not None:
                tk.noise_info = info

    def get(self, rid):
        with self.lock:
            return self.recs.get(rid)

    # ── 출처 · 모터 식별 ────────────────────────────────────────
    def source_key(self, kind, sid):
        """출처 → 'example:<id>' · 'library:<id>' · 'file:<digest>'(CLI 파일), 마이크 · 모름은 None.
        같은 파일로 만든 녹음은 같은 값이다."""
        if sid is None:
            return None
        if kind in ("example", "library"):
            return f"{kind}:{sid}"
        if kind == "file" and str(sid) == "0":
            return self._cli_key
        return None

    def motor_of_source(self, kind, sid):
        """파일의 모터 이름표: 예시는 manifest 의 motor(같은 모터의 예시가 여럿일 수 있다), 나머지 파일은 그 파일 자체.
        마이크 · 방 소음 예시는 None."""
        if kind == "example":
            e = self.find_source(kind, sid)
            if e is None or _role_kind(e.get("role")) == "noise":
                return None
            return f"ex:{e.get('motor') or sid}"
        return self.source_key(kind, sid)

    def motor_of_take(self, rid):
        """'같은 모터 한 번 더'(same_as)가 가리키는 초안 정상 녹음의 모터 이름표. 그런 녹음이 없으면 None."""
        with self.lock:
            tk = self.recs.get(rid) if rid in self.normals else None
            return tk.motor if tk is not None else None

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
            for lst in (self.normals, self.faults):
                if rid in lst:
                    lst.remove(rid)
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
            tk = self.recs.get(rid)
            if tk is None or rid not in (self.normals + self.faults):
                return False
            if memo is not None:
                tk.memo = str(memo)[:C.MEMO_MAX]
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
        """세션을 비운다: 검사 녹음 · 초안 · 개수 · 이름. 적용본과 그 녹음은 **다음 적용(빈 셋업)이 끝날 때까지** 남긴다 — 엔진은 그때까지
        옛 기준을 들고 있다(그 적용이 실패하면 옛 적용본이 그대로 남는다). 녹음 id 는 이어 간다(엔진이 기억하는 단위와 섞이지 않게)."""
        with self.lock:
            keep = self._applied_set()
            self.recs = {r: t for r, t in self.recs.items() if r in keep}
            self.order = [r for r in self.order if r in self.recs]
            self.n_inspect = 0
            if not any(b and b[0] == "inspect" for _l, b in self._held.values()):
                self._m_next = 1                # 요청 직후에 시작해 살아 있는 검사가 있으면 그 번호 다음부터 — 이름이 겹치지 않게
            self._clear_setup()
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
        """메모리 상한 — 녹음 길이의 합이 SESSION_MAX_S 를 넘으면 오래된 검사 녹음부터 비운다(셋업 · 적용본 녹음은 건드리지
        않는다. 방금 넣은 것도 남긴다)."""
        total = sum(t.dur_s for t in self.recs.values())
        if total <= C.SESSION_MAX_S:
            return
        for rid in list(self.order)[:-1]:
            if total <= C.SESSION_MAX_S:
                break
            tk = self.recs.get(rid)
            if tk is not None and tk.role == "test":
                total -= tk.dur_s
                self._drop(rid)

    # ── 적용 ────────────────────────────────────────────────────
    def apply_inputs(self) -> dict:
        """엔진 apply 에 넘길 것 {noise, normals, faults, noise_id, setup_rev} — 시작하는 순간에 고정한다(끝날 때 초안을 다시
        읽으면 그 사이 끝난 다른 녹음이 적용본을 가로챈다).

        정상은 체크 결과와 무관하게 **전부** 넘긴다 — 엔진이 지금 적용하는 방 소음으로 다시 검사해 쓸 것만 쓴다(used).
        가져올 때의 체크는 그때 적용돼 있던 방 소음 기준이라 방 소음을 다시 녹음하면 낡는다."""
        with self.lock:
            return engine_inputs(self.recs.get(self.noise_id) if self.noise_id else None,
                                 [self.recs[r] for r in self.normals if r in self.recs],
                                 [self.recs[r] for r in self.faults if r in self.recs], self.setup_rev)

    def commit_applied(self, info: dict, inp: dict, aside: dict = None):
        """엔진 apply 결과(info)를 적용본으로 확정. inp = 그 apply 에 넘긴 것. aside = prepare 로 만들어 둔 새 셋업이면 초안도 그것으로
        바꾼다(적용본 = 초안, 고친 것 없음) — 둘이 한 lock 안이라 그 사이의 모습은 아무도 못 본다.
        엔진이 이번 방 소음으로 다시 낸 체크는 녹음에 되적어 초안의 chip · 개수(unlocked · draft)도 같은 기준을 따르게 한다."""
        info = info if isinstance(info, dict) else {}
        with self.lock:
            if aside is not None:
                self.reset_setup()
                for tk in aside["takes"]:       # 메모리 상한은 옛 기준을 내려놓은 뒤에 한 번만 본다 — 옛 기준과 새 묶음을 함께 세며
                    self._put(tk, evict=False)  # 비우면 남길 수 있는 검사 녹음까지 지운다
                self.names = aside["names"]
                inp["setup_rev"] = self.setup_rev
            for d in list(info.get("normals") or []) + list(info.get("samples") or []):
                tk = self.recs.get(str(d.get("id"))) if isinstance(d, dict) else None
                if tk is not None:
                    tk.set_check(d)
            self.applied = info
            self.applied_rev += 1
            self.applied_setup_rev = inp["setup_rev"]
            self.applied_ids = {"noise": inp.get("noise_id"),
                                "normals": [t[0] for t in inp["normals"]],
                                "faults": [t[0] for t in inp["faults"]]}
            # 초안에도 적용본에도 없는 셋업 녹음은 이제 비운다
            live = self._applied_set() | set(self.normals) | set(self.faults) | {self.noise_id}
            for rid in list(self.recs):
                if rid not in live and self.recs[rid].role != "test":
                    self._drop(rid)
            self._evict()

    def applied_state(self) -> str:
        with self.lock:
            return (self.applied or {}).get("state") or "s0"

    def applied_has_samples(self) -> bool:
        with self.lock:
            return bool((self.applied or {}).get("has_samples"))

    def noise_level_db(self):
        """데모 화면이 쓰는 방 소음 level(적용본). 없거나 측정 실패(ok=false)면 None."""
        with self.lock:
            return _noise_db((self.applied or {}).get("noise"))

    def applied_noise_id(self):
        """데모 화면 분석이 쓰는 방 소음 녹음의 id(결과 level.noise_id). 적용본에 방 소음이 없거나 측정이 실패했으면
        (엔진도 기준으로 쓰지 않는다) None."""
        with self.lock:
            return self.applied_ids.get("noise") if _noise_db((self.applied or {}).get("noise")) is not None else None

    # ── 스냅샷 (lock 안에서 복사) ───────────────────────────────
    def counts(self) -> dict:
        with self.lock:
            setup = len(self.normals) + len(self.faults)
            return {"setup": setup, "inspect": self.n_inspect, "total": setup + self.n_inspect}

    def _draft_stats(self):
        """초안의 (서로 다른 정상 모터 수, 쓸 수 있는 겹치지 않는 10초 수, 쓸 수 있는 견본 수).
        적용한 그대로면 엔진이 낸 수다. 고친 초안은 여기서 어림한다: 같은 소리(전체 sample 이 같다)는 한 번만, 지난 적용이 '다른 녹음에
        들어 있는 소리'(reason dup)라고 한 녹음은 그 녹음이 초안에 남아 있는 동안 세지 않고, 소리를 나눠 가져 한 모터로 묶인
        녹음들(motor_no 가 같다)은 한 대로 센다 — 적용하자마자 개수가 바뀌지 않게."""
        app = self.applied or {}
        if self.setup_rev == self.applied_setup_rev:
            return tuple(int(app.get(k) or 0) for k in ("n_motor", "n_block", "n_sample"))
        rows = {str(d.get("id")): d for d in app.get("normals") or [] if isinstance(d, dict)}
        one = {}                                # 모터 이름표 → 지난 적용이 묶은 모터
        for rid in self.normals:
            no = (rows.get(rid) or {}).get("motor_no")
            if no is not None and rid in self.recs:
                one[self.recs[rid].motor] = ("applied", no)
        motors, heard, n_block = set(), set(), 0
        for rid in self.normals:
            tk, d = self.recs.get(rid), rows.get(rid) or {}
            if tk is None or not check_ok(tk.check) or tk.n_win == 0:
                continue
            if d.get("used") is False and d.get("reason") == "dup" and d.get("dup_of") in self.normals:
                continue
            if tk.digest in heard:
                continue
            heard.add(tk.digest)
            motors.add(one.get(tk.motor, tk.motor if tk.motor is not None else ("take", rid)))
            n_block += tk.blocks_ok
        n_fault = sum(1 for rid in self.faults
                      if rid in self.recs and check_ok(self.recs[rid].check) and self.recs[rid].n_win > 0)
        return len(motors), n_block, n_fault

    def unlocked(self) -> dict:
        """셋업 카드 '데모 화면에 적용되는 것' — 초안 기준(담은 것에 따라 저절로 정해진다)."""
        with self.lock:
            nm, nb, nf = self._draft_stats()
            state, _scene = state_of(nm, nb, nf)
            ref = state in ("base", "range")
            return {"observe": True,                    # 녹음 한 번이면
                    "base": state == "base",            # 한 대 60초
                    "diff": state == "diff",            # 2–4대, 또는 한 대인데 60초가 안 된다
                    "range": state == "range",          # 5대부터
                    "samples": nf >= 1,                 # 쓸 수 있는 견본 하나부터
                    "sensitivity": ref and nf == 0}     # 판정 기준이 있고 견본이 없을 때

    def setup_snapshot(self, busy=None) -> dict:
        with self.lock:
            app = self.applied or {}
            rows = {str(d.get("id")): d for d in list(app.get("normals") or []) + list(app.get("samples") or [])
                    if isinstance(d, dict)}
            noise = self.recs.get(self.noise_id) if self.noise_id else None
            ni = (noise.noise_info if noise is not None else None) or {}

            def row(rid):
                tk = self.recs.get(rid)
                if tk is None:
                    return None
                d = rows.get(rid) or {}
                return {"id": tk.id, "label": tk.label, "motor": tk.motor, "dur_s": tk.dur_s,
                        # n_valid · n_block_valid = 그중 쓸 수 있는 것(엔진이 아직 안 봤으면 null)
                        "n_win": tk.n_win, "n_valid": (tk.check or {}).get("n_valid"),
                        "n_block": tk.n_block, "n_block_valid": tk.n_block_valid, "check": tk.check,
                        # applied = 지금 적용본에 들어 있다 · used = 엔진이 실제로 썼다(아직 적용 안 했으면 null)
                        "applied": rid in rows, "used": d.get("used"), "dup_of": d.get("dup_of"),
                        "reason": d.get("reason"), "r": d.get("r"), "memo": tk.memo}
            normals = [r for r in map(row, self.normals) if r is not None]
            faults = [r for r in map(row, self.faults) if r is not None]
            order, order_ids = [], []
            for rid in self.order:
                kind = "normal" if rid in self.normals else ("fault" if rid in self.faults else None)
                if kind:
                    order.append(kind)
                    order_ids.append(rid)
            prop = app.get("proposal") or {}
            nm, nb, nf = self._draft_stats()
            dstate, dscene = state_of(nm, nb, nf)
            # 적용본 = 엔진이 낸 AppliedInfo 그대로(새 칸도 저절로 화면까지 간다). 이름만 하나 바꾼다: samples → faults.
            applied = {k: v for k, v in app.items() if k not in ("samples", "proposal")}
            applied["faults"] = list(app.get("samples") or [])
            applied["normals"] = list(app.get("normals") or [])
            applied["state"] = app.get("state") or "s0"
            applied["has_samples"] = bool(app.get("has_samples"))
            applied["floored"] = bool(app.get("floored"))
            for k in ("n_motor", "n_take", "n_block", "n_win", "n_sample"):
                applied[k] = int(app.get(k) or 0)
            for k in ("scene", "embedding", "noise", "map", "axes", "unit", "n_unit", "thr", "margins", "outlier"):
                applied.setdefault(k, None)
            if isinstance(applied["noise"], dict):
                applied["noise"] = dict(applied["noise"], id=self.applied_ids.get("noise"))
            return {
                "setup_rev": self.setup_rev, "applied_rev": self.applied_rev,
                "dirty": self.setup_rev != self.applied_setup_rev,
                "busy": busy,
                "state": applied["state"], "scene": applied["scene"],
                "noise": {"done": noise is not None, "id": self.noise_id,
                          "level_db": ni.get("level_db"), "profile": ni.get("profile"),
                          "peaks": ni.get("peaks"), "ok": ni.get("ok"), "flags": ni.get("flags"),
                          "dur_s": noise.dur_s if noise is not None else None},
                "normals": normals, "faults": faults,
                "order": order, "order_ids": order_ids,
                "unlocked": self.unlocked(),
                "proposal": {"pos": prop.get("pos"), "reason": prop.get("reason") or "few_normals"},
                # 초안의 개수는 녹음 수가 아니라 모터 수로 센다(같은 파일 · 같은 모터를 여러 번 넣으면 한 대)
                "draft": {"state": dstate, "scene": dscene, "n_motor": nm, "n_block": nb, "n_fault": nf},
                # 적용본 = 엔진이 이번 적용에서 낸 그대로(used · check · reason · dup_of · r) — 초안을 고쳐도 바뀌지 않는다
                "applied": applied,
            }

    def session_snapshot(self, pos=C.DIAL_DEFAULT) -> dict:
        """녹음 목록 — 안/밖은 지금 적용본으로 잰 것만, 판정 기준 자리 pos 로 읽는다. now_s = 줄의 t_s 와 같은 시계로 본 지금
        (화면이 t_s 를 벽시계 시각으로 옮길 때 쓴다)."""
        with self.lock:
            return {"recs": [self.recs[r].summary(self.t0, pos, self.applied_rev) for r in self.order if r in self.recs],
                    "counts": self.counts(), "session_rev": self.session_rev, "now_s": round(time.time() - self.t0, 1)}

    # ── 예시 · 외부 녹음 ───────────────────────────────────────
    def _load_examples(self):
        """examples.json 을 읽는다. 없거나 깨졌거나 열 수 없으면 예시 없이 뜬다(한 줄 로그)."""
        man = self.examples_dir / "examples.json"
        try:
            if not man.is_file():
                return
        except OSError as e:
            # Python 3.10 의 is_file 은 '없음' 밖의 stat 오류(권한 없음 · 이름이 너무 김 등)를 그대로 올린다 — 그대로 두면
            # Session() 을, 곧 서버 시작을 끝낸다. 마이크 데모까지 막지 않는다.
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
            motor = it.get("motor")
            self.examples.append({"id": sid, "label": str(it.get("label") or sid),
                                  "role": str(it.get("role") or ""), "kind": it.get("kind"),
                                  "scene": it.get("scene"), "motor": None if motor is None else str(motor),
                                  "use": it.get("use"), "dur_s": round(dur, 3), "note": it.get("note"),
                                  "_path": path, "_sr": int(inf.samplerate),
                                  "_intent": it.get("intent")})
        self.presets = self._resolve_presets(presets)

    def _resolve_presets(self, given):
        """예시 묶음 → {noise: id, normals: [id], faults: [id]}.
        examples.json 의 presets(항목이 id 문자열이든 {id, label, …} 든)가 있으면 그것을, 없으면 config.PRESETS.
        항목에 다른 칸이 적혀 있어도 id 만 읽는다 — 이름(N1 · F1 …)은 서버가 넣은 순서대로 붙인다."""
        ids = {e["id"]: e for e in self.examples}
        out = {}
        src = given if isinstance(given, dict) and given else C.PRESETS

        def norm(lst):
            res = []
            if lst is None:
                return res
            if not isinstance(lst, list):       # 손으로 고친 manifest: 그 칸만 비우고 서버는 뜬다
                print("[examples] a preset field is not a list - ignored")
                return res
            for x in lst:
                sid = x.get("id") if isinstance(x, dict) else x
                if sid:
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
                        kind = _role_kind(ids[sid]["role"]) if sid in ids else None
                        if kind == "noise":
                            noise = sid
                        elif kind == "normal":
                            normals.append(sid)
                        elif kind == "fault":
                            faults.append(sid)
                out[str(name)] = {"noise": None if noise is None else str(noise), "normals": normals,
                                  "faults": faults}
            except Exception as e:
                print(f"[examples] a preset entry could not be read ({type(e).__name__}) - ignored")
        out.setdefault("clear", {"noise": None, "normals": [], "faults": []})
        return out

    def preset_names(self) -> list:
        """화면 메뉴 순서(config PRESET_ORDER) → manifest 에만 있는 다른 묶음 → 비우기."""
        first = [n for n in C.PRESET_ORDER if n in self.presets and n != "clear"]
        rest = [n for n in self.presets if n not in C.PRESET_ORDER]
        return first + rest + (["clear"] if "clear" in self.presets else [])

    def intent_of(self, sid):
        """examples.json 의 intent({range: in · out · null, axis, also}) — selftest 가 엔진과 맞대 본다(성능 주장 아님)."""
        e = next((x for x in self.examples if x["id"] == sid), None)
        return (e or {}).get("_intent")

    def _load_library(self, library_dir):
        d = library_dir or C.LIBRARY_DIR
        if not d:
            return
        # 폴더를 못 읽어도(권한 없음 · macOS 개인정보 보호 폴더 · 분리된 디스크) 서버는 뜬다 — 마이크 데모까지
        # 막지 않는다. 로그에는 오류 종류만, 경로는 찍지 않는다.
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
        # 48 kHz 기준과 견주면 멀쩡한 모터도 '범위 밖'이 된다. 목록에 넣지 않는다. 8 bit 로 저장한 파일(_COARSE)은 읽기(read_audio)가
        # 받지 않는다 — 고르면 실패할 줄도 목록에 넣지 않는다.
        min_sr = 2.0 * float(C.ENG_FMAX)
        n_skip = n_coarse = n_low = n_short = n_long = 0
        for f in files:
            try:
                inf = sf.info(str(f))
                if inf.frames <= 0:
                    raise RuntimeError("no frames")
                sr = int(inf.samplerate)
                coarse = str(inf.subtype).upper() in _COARSE
            except Exception:
                n_skip += 1
                continue
            if coarse:
                n_coarse += 1
                continue
            if sr < min_sr:
                n_low += 1
                continue
            lid = f"L{len(self.library) + 1:02d}"
            dur = inf.frames / float(sr)
            n_short += dur < C.TAKE_MIN_S
            n_long += dur > C.TAKE_MAX_S
            self.library.append({"id": lid, "label": lid, "dur_s": round(dur, 3), "sr": sr, "_path": f})
        if n_coarse:
            print(f"[library] {n_coarse} file(s) stored as 8-bit audio not listed - too coarse to judge; use 16 or 24-bit recordings")
        if n_low:
            print(f"[library] {n_low} file(s) recorded below {min_sr:.0f} Hz not listed - "
                  f"their top analysis bands (up to {float(C.ENG_FMAX) / 1000:g} kHz) are empty")
        # 파일 이름은 찍지 않는다 — 고객 · 품번이 들어 있을 수 있다. 순서 = 파일 이름 순.
        print(f"[library] {len(self.library)} file(s) listed as L01..L{len(self.library):02d} "
              f"(sorted by file name)" + (f", {n_skip} unreadable skipped" if n_skip else ""))
        if n_short:
            print(f"[library] {n_short} file(s) are shorter than {C.TAKE_MIN_S:g} s - too short to judge")
        if n_long:
            print(f"[library] {n_long} file(s) are longer than {C.TAKE_MAX_S:g} s - only the first "
                  f"{C.TAKE_MAX_S:g} s are used")

    def examples_payload(self):
        return [{k: v for k, v in e.items() if not k.startswith("_")} for e in self.examples]

    def library_payload(self):
        return [{"id": e["id"], "label": e["label"], "dur_s": e["dur_s"], "resampled": e["sr"] != C.SR,
                 "too_short": e["dur_s"] < C.TAKE_MIN_S} for e in self.library]

    def find_source(self, kind, sid):
        if kind == "example":
            return next((e for e in self.examples if e["id"] == sid), None)
        if kind == "library":
            return next((e for e in self.library if e["id"] == sid), None)
        if kind == "file" and self.cli_file is not None and str(sid) == "0":
            return {"id": "0", "label": self.cli_file[0]}
        return None

    def set_cli_file(self, label, audio, path=None, sr=None):
        """--file 로 준 파일. 출처 식별자는 그 절대 경로의 digest(경로를 못 받았으면 내용의 digest) —
        같은 파일로 만든 셋업 녹음과 검사 녹음을 같은 모터로 묶는 데만 쓰고, 경로 자체는 어디에도 싣지 않는다."""
        self.cli_file = (label, np.ascontiguousarray(audio, dtype=np.float32), sr)
        h = hashlib.blake2b(digest_size=8)
        try:
            if path is None:
                raise ValueError("no path")
            h.update(os.fsencode(os.path.abspath(os.path.expanduser(str(path)))))
        except Exception:
            h = hashlib.blake2b(self.cli_file[1].tobytes(), digest_size=8)
        self._cli_key = "file:" + h.hexdigest()

    def load_source(self, kind, sid):
        """예시 · 외부 녹음 · CLI 파일 → (audio float32 @ SR, info{id, label, kind, role, motor, sr_orig}). 실패는
        (None, None) + 한 줄 로그. 앞에서부터 TAKE_MAX_S 까지만 읽는다 — 듣기 · 가져오기 · 화면 재생이 같은 소리를 쓴다.
        해독본은 몇 개만 기억해 둔다(외부 폴더가 클 수 있다)."""
        if kind == "file":
            if self.cli_file is None or str(sid) != "0":
                return None, None
            lab, a, sr = self.cli_file
            return a, {"id": "0", "label": lab, "kind": "file", "role": None,
                       "motor": self.motor_of_source("file", "0"), "sr_orig": sr}
        e = self.find_source(kind, sid)
        if e is None:
            return None, None
        key = (kind, sid)
        with self.lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
        if hit is None:
            try:
                hit = read_audio(e["_path"], label=e["label"], max_s=C.TAKE_MAX_S)
            except Exception as ex:
                # 해독기 오류 문자열에는 절대 경로 · 파일 이름이 들어 있다 — 외부 녹음은 label 과 오류 종류만
                why = ex if kind == "example" else type(ex).__name__
                print(f"[{'examples' if kind == 'example' else 'library'}] cannot read {e['label']}: {why}")
                return None, None
            with self.lock:
                self._cache[key] = hit
                while len(self._cache) > C.LIBRARY_CACHE:
                    self._cache.popitem(last=False)
        return hit[0], {"id": e["id"], "label": e["label"], "kind": kind, "role": e.get("role"),
                        "motor": self.motor_of_source(kind, sid), "sr_orig": hit[1]}

    def source_url(self, kind, sid):
        return f"/src/{kind}/{sid}.wav"


def _noise_db(ni):
    """방 소음 측정(noise_info · applied.noise)의 level(dBFS) 또는 None. 측정에 실패한 소음(ok=false: 디지털 무음 · 깨진 녹음)은
    기준이 아니다 — 엔진도 '방 소음을 안 잰 것'으로 친다. 그대로 쓰면 무음 10초가 −197 dBFS 기준이 되어
    상태 줄에 '방 소음보다 +177 dB' 가 떴다."""
    if not isinstance(ni, dict) or ni.get("ok") is False:
        return None
    v = ni.get("level_db")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not np.isfinite(v):
        return None
    return float(v)


def _role_kind(role) -> str:
    r = (role or "").lower()
    if "noise" in r or r == "room":
        return "noise"
    if r.startswith("normal"):
        return "normal"
    if r.startswith("fault"):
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
