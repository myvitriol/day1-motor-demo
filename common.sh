#!/usr/bin/env bash
# run.sh 와 setup.sh 가 공유하는 조각들. 같은 로직을 양쪽에 복사해 두면 한쪽만 고쳐져
# 어긋난다 — click 데모에서 실제로 "정지"가 setup.sh 에만 있어서, setup 이 필요 없는 두 번째
# 실행에서는 옛 서버가 살아 있는 채로 새 서버가 포트를 못 잡고 lock 파일만 지우고 죽었다.
#
# 이 파일은 실행하지 않고 `. common.sh` 로 읽어 쓴다. bash 3.2(macOS 기본)에서도 돈다.
# 호출하는 스크립트는 `set -euo pipefail` 이다 — 여기의 모든 줄이 그 아래에서 살아남아야 한다.

# 합성 예시의 manifest. tools/make_examples.py 가 setup 때 만든다(git 제외).
# 경로는 app/config.py 의 EXAMPLES_DIR · SELFTEST_DIR 과 같아야 한다.
EXAMPLES_MANIFEST="web/assets/examples/examples.json"
SELFTEST_MANIFEST=".selftest_examples/examples.json"

# 돌고 있는 데모를 정지한다. run.py 가 남긴 .run.lock 의 PID 만 정확히 겨냥한다 —
# `pgrep -f` 패턴으로 찾으면 그 문자열을 명령줄에 가진 **자기 셸까지 잡아** 스크립트가
# 스스로 죽는다(click 데모 실측). 포트(기본 8766)로 찾지도 않는다 — 그 포트를 쥔 것이
# 우리 데모라는 보장이 없다.
#
# PID 는 재사용된다 — 낡은 lock(SIGTERM · 터미널 닫기로 남는다)이 남의 프로세스를 가리킬 수 있다.
# 그래서 서버가 시작할 때 자기 lock 에 적어 둔 **신원 두 줄**이 지금의 ps 출력과 둘 다 같을 때만
# 신호를 보낸다:
#   4번째 줄 = `ps -ww -p PID -o command=`(명령줄 전체) · 5번째 줄 = `ps -p PID -o lstart=`(시작 시각).
# 둘 다 LC_ALL=C TZ=UTC 로 재고 앞뒤 공백을 뗀다 — app/main.py serve() 가 쓸 때와 같은 명령 · 같은
# 환경이어야 한다(바꾸면 양쪽 · doctor.py 를 같이). 시작 시각까지 보므로 같은 venv python 으로 띄운
# 다른 프로그램(노트북 kernel · 테스트)은 걸리지 않는다. 확인은 TERM 직전 · 기다리는 매초 · KILL
# 직전에 다시 한다 — 기다리는 사이에 데모가 끝나고 PID 가 재사용돼도 남을 죽이지 않는다.
#   - 신원이 다르다 → 손대지 않고 낡은 lock 만 지운다.
#   - 신원 줄이 없다(옛 버전 lock · 서버가 ps 를 못 돌림) → 신호 없이 멈추는 방법만 알리고 lock 은 둔다.
# 예전 판정("명령줄이 lock 3번째 줄의 python 으로 시작하는가")은 같은 venv python 으로 띄운 아무
# 스크립트나 데모로 알았고(r86 F10 실측: 남의 프로세스가 TERM · KILL 을 받았다), 3번째 줄이 없을 때의
# 'python … run.py' 모양 판정은 그보다 넓었다 — 둘 다 뺐다.
# 이 파일의 함수는 bash 3.2 · dash 에서 돈다: 배열 없음, if · case · $(...) · sed -n Np 만.

# pid field(command | lstart) → ps 출력 한 칸(앞뒤 공백 제거). 없는 PID · ps 실패면 빈 문자열.
_ps_field() {
  if [ "$2" = "command" ]; then
    LC_ALL=C TZ=UTC ps -ww -p "$1" -o command= 2>/dev/null | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || true
  else
    LC_ALL=C TZ=UTC ps -p "$1" -o "$2=" 2>/dev/null | sed 's/^[[:space:]]*//;s/[[:space:]]*$//' || true
  fi
}

# pid cmd start → 0 이면 그 PID 가 지금도 lock 을 쓴 바로 그 프로세스(명령줄 · 시작 시각이 둘 다 같다).
# 호출은 반드시 if · || 안에서 한다 — 호출한 쪽이 set -e 다.
_demo_is() {
  if [ -z "$2" ] || [ -z "$3" ]; then return 1; fi
  if [ "$(_ps_field "$1" command)" != "$2" ]; then return 1; fi
  if [ "$(_ps_field "$1" lstart)" != "$3" ]; then return 1; fi
  return 0
}

stop_demo() {
  local here lock old_pid want_cmd want_start now_cmd
  here="$1"
  lock="$here/.run.lock"
  [ -f "$lock" ] || return 0
  # `|| true` 들: 호출한 쪽이 set -e 라서, 확인과 읽기 사이에 lock 이 지워지거나 프로세스가
  # 끝나면(경합) 실패한 command substitution 하나가 run.sh 를 통째로 끝낸다.
  # tr -d '\r': Windows 의 python 이 쓴 lock 은 줄 끝이 \r\n 이다.
  old_pid="$(head -1 "$lock" 2>/dev/null | tr -dc '0-9' || true)"
  want_cmd="$(sed -n 4p "$lock" 2>/dev/null | tr -d '\r' || true)"      # 서버가 잰 ps 명령줄
  want_start="$(sed -n 5p "$lock" 2>/dev/null | tr -d '\r' || true)"    # 서버가 잰 ps 시작 시각
  if [ -z "$old_pid" ] || ! kill -0 "$old_pid" 2>/dev/null; then
    rm -f "$lock"                   # 이미 끝난 데모가 남긴 lock — 조용히 치운다
    return 0
  fi
  if [ -z "$want_cmd" ] || [ -z "$want_start" ]; then
    # 확인할 신원이 없다 — 데모인지 모르는 프로세스에는 신호를 보내지 않는다. lock 은 그대로 둔다
    # (그 데모가 정말 돌고 있으면 끝날 때 자기 lock 을 지운다).
    echo "      .run.lock has no process identity (older demo version) - pid $old_pid is left alone"
    echo "      if that demo is still running, stop it in its terminal (Ctrl+C) or with: kill $old_pid"
    return 0
  fi
  if ! _demo_is "$old_pid" "$want_cmd" "$want_start"; then
    now_cmd="$(_ps_field "$old_pid" command)"
    if [ -z "$now_cmd" ]; then
      if kill -0 "$old_pid" 2>/dev/null; then
        # 살아 있는데 ps 가 아무것도 못 읽었다 = 확인 불가. 데모일 수도 있으니 lock 은 둔다.
        echo "      cannot check pid $old_pid with ps - leaving it alone"
        echo "      if the demo is still running, stop it in its terminal (Ctrl+C) or with: kill $old_pid"
        return 0
      fi
      rm -f "$lock"                 # 확인하는 사이에 끝났다
      return 0
    fi
    echo "      .run.lock points at pid $old_pid which is not our demo - leaving it alone"
    if [ "$now_cmd" = "$want_cmd" ]; then
      # 명령줄은 같은데 시작 시각만 다르다. Linux 의 ps 는 시계가 크게 맞춰지면(절전 복귀 · NTP)
      # 시작 시각이 1초 밀려 보일 수 있다 — 신호는 보내지 않고 손으로 멈추는 방법만 알린다.
      echo "      it runs the demo's command line but started at another time - if it is the demo, stop it with: kill $old_pid"
    fi
    rm -f "$lock"
    return 0
  fi
  echo "      stopping the running demo (pid $old_pid)"
  kill "$old_pid" 2>/dev/null || true
  for _ in 1 2 3 4 5; do
    if ! _demo_is "$old_pid" "$want_cmd" "$want_start"; then
      break
    fi
    sleep 1
  done
  if _demo_is "$old_pid" "$want_cmd" "$want_start"; then
    kill -9 "$old_pid" 2>/dev/null || true
  fi
  echo "      stopped - the browser tab reloads itself on reconnect"
  rm -f "$lock"
}

# .ready 의 첫 줄에 적는 키. 이 값이 바뀌면 run.sh 가 setup 을 다시 돌린다.
#   - repo 커밋: git pull 로 엔진 · 예시 생성기 · 화면이 바뀌면 예시 재생성과 검증(doctor ·
#     selftest)을 다시 거친다. click 데모는 따로 받는 엔진 repo 의 커밋도 넣었지만 여기는 엔진이
#     repo 안에 있어 커밋 하나로 충분하다.
#   - requirements.txt checksum: git 없이 복사해 온 폴더에서도 의존성이 바뀌면 다시 설치한다.
# git 은 이 폴더가 **자기 repo 의 맨 위**일 때만 믿는다 — git 이 아닌 복사본이 다른 repo 안에
# 놓이면 `git -C` 가 바깥 repo 의 HEAD 를 읽어 엉뚱한 키가 된다. `--verify -q` 인 이유: 커밋이
# 하나도 없는 repo 에서 그냥 `rev-parse HEAD` 는 "HEAD" 를 찍고 실패해 키가 두 줄이 된다(실측).
ready_key() {
  local here demo top req
  here="$1"
  demo="nogit"
  top="$(git -C "$here" rev-parse --show-toplevel 2>/dev/null || true)"
  if [ -n "$top" ] && [ "$(cd "$top" 2>/dev/null && pwd -P)" = "$(cd "$here" && pwd -P)" ]; then
    demo="$(git -C "$here" rev-parse --verify -q HEAD 2>/dev/null || echo nocommit)"
  fi
  req="none"
  if [ -f "$here/requirements.txt" ]; then
    req="$(cksum < "$here/requirements.txt" | awk '{print $1}' || true)"
  fi
  printf '%s req=%s\n' "$demo" "${req:-none}"
}

# 합성 예시(데모용 · selftest 용)의 manifest 둘과 거기 적힌 파일이 **전부** 있고, 앱이 찾는 id 가 manifest
# 에 다 있으면 0. run.sh 가 setup 필요 여부를 정할 때 쓴다 — 누가 예시 폴더나 그 안의 WAV 하나를 지웠으면
# setup 이 다시 만든다(지운 것이 기본 리허설 예시면 서버가 뜨자마자 끝났다, r86 F22). $1 = repo,
# $2 = venv python. python 이 없으면 manifest 존재만 본다(그때는 어차피 setup 이 돈다). 보는 것은 존재뿐이다 —
# 내용(해독 · rate · 길이) 검사는 doctor.py 가 한다. manifest 해석은 앱(app/session.py _load_examples ·
# _resolve_presets)과 같은 규칙: 목록 그대로이거나 items · examples · files 중 처음 비어 있지 않은 것, id 없는
# 항목은 건너뛰고, file 이 없으면 <id>.wav. 목록이 비었거나 어떤 예외든 '없음'으로 친다(setup 이 다시 만든다).
# 앱이 찾는 id(r86 2차 F22 — '{"items":[{}]}' 나 room_noise 하나뿐인 manifest 도 통과해 기본 리허설이 죽었다):
#   - 기본 예시: 데모 세트는 config DEFAULT_EXAMPLE(--file 없는 --source file), selftest 세트는 SELFTEST_FILE
#   - room_noise(예시 시나리오의 방 소음 · selftest)
#   - 예시 시나리오 s1n · s1f · s2 가 쓰는 id 전부 — manifest 의 presets 가 있으면 그것, 없으면 config PRESETS
#     (앱과 같다). 그 시나리오가 없거나 비었거나 칸이 목록이 아니어도 '없음'(앱은 그 버튼을 빼거나 비운다).
# config 는 app/config.py 를 경로로 읽는다(sys.path 를 건드리지 않는다 — config 는 os · pathlib 만 쓴다).
examples_present() {
  if [ ! -f "$1/$EXAMPLES_MANIFEST" ] || [ ! -f "$1/$SELFTEST_MANIFEST" ]; then
    return 1
  fi
  if [ -z "${2:-}" ] || [ ! -x "$2" ]; then
    return 0
  fi
  "$2" - "$1" "$EXAMPLES_MANIFEST" "$SELFTEST_MANIFEST" >/dev/null 2>&1 <<'PY'
import importlib.util, json, sys
from pathlib import Path
repo = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("_demo_config", repo / "app" / "config.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)


def ids(entries):                 # 시나리오의 칸 하나: id 문자열이든 {"id": ...} 든
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ValueError("preset field is not a list")
    return [str(x.get("id") if isinstance(x, dict) else x) for x in entries
            if (x.get("id") if isinstance(x, dict) else x)]


# selftest 세트는 selftest 가 쓰는 예시가 모두 있어야 한다 — app/main.py SELFTEST_NEED 와 같은 목록(바꾸면 같이)
SELFTEST_NEED = (["room_noise"] + ["normal_%02d" % i for i in range(1, 9)]
                 + ["fault_tick", "fault_tone", "fault_hiss", "fault_stored", "fault_faint"])
for rel, first, extra in ((sys.argv[2], getattr(C, "DEFAULT_EXAMPLE", "normal_07"), []),
                          (sys.argv[3], getattr(C, "SELFTEST_FILE", "normal_07"), SELFTEST_NEED)):
    m = repo / rel
    d = json.loads(m.read_text(encoding="utf-8"))
    items = (d.get("items") or d.get("examples") or d.get("files") or []) if isinstance(d, dict) else d
    if not isinstance(items, list) or not items:
        sys.exit(1)
    have = set()
    for it in items:
        if isinstance(it, dict) and it.get("id"):
            if not (m.parent / str(it.get("file") or f"{it['id']}.wav")).is_file():
                sys.exit(1)
            have.add(str(it["id"]))
    given = d.get("presets") if isinstance(d, dict) else None
    presets = given if isinstance(given, dict) and given else (getattr(C, "PRESETS", None) or {})
    need = {str(first), "room_noise"} | set(extra)
    for name in ("s1n", "s1f", "s2"):
        p = presets.get(name)
        if isinstance(p, dict):
            nz = p.get("noise")
            nz = (nz.get("id") if isinstance(nz, dict) else nz) or None
            got = ([str(nz)] if nz else []) + ids(p.get("normals")) + ids(p.get("faults"))
        elif isinstance(p, list):
            got = ids(p)
        else:
            sys.exit(1)
        if not got:
            sys.exit(1)
        need.update(got)
    if not need <= have:
        sys.exit(1)
PY
}
