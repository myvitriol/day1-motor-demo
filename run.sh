#!/usr/bin/env bash
# day1-motor-demo — 이거 하나만 실행하면 된다.
#
#   bash run.sh                       마이크로 데모 (브라우저 자동 열림)
#   bash run.sh --source file         리허설 — 마이크 없이 예시 파일을 실제 경로로 흘린다
#   bash run.sh --selftest            설치 검증만 (headless, 통과하면 exit 0)
#
# 첫 실행이면 가상환경 · 의존성 · 합성 예시까지 알아서 준비하고 검증한다(setup.sh 위임).
# 손으로 받아 올 것은 없다 — 대역 점수와 5축은 repo 안의 신호처리(numpy · scipy)이고, 소리 지문(embedding)의 weight 는 DAL 이 있을 때
# setup 이 한 번 받아 둔다. 없으면 대역 점수만으로 돈다.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"

. "$HERE/common.sh"

VPY="$HERE/.venv/bin/python"
[ -x "$VPY" ] || VPY="$HERE/.venv/Scripts/python.exe"

# 돌고 있던 데모는 **항상** 먼저 정지한다. click 데모에서 예전에는 setup 이 필요할 때만
# 정지해서, 두 번째 `bash run.sh` 는 옛 서버가 포트를 쥔 채 새 서버가 죽고 lock 파일만
# 사라졌다(그 뒤로는 옛 서버를 아무도 못 찾는다). `--selftest` 로 실행해도 정지한다.
stop_demo "$HERE"

# 마이크를 쓰지 않는 실행(파일 리허설 · selftest)인가. 그렇다면 setup 의 진단이 오디오 장치를 열어
# 보지 않는다 — 통화 앱 · 브라우저가 Scarlett 을 쥐고 있어도 리허설은 된다.
# 앱(argparse)과 같은 규칙으로 정한다: --source 는 **마지막 값**이 이긴다('--source X' · '--source=X' 두 꼴,
# 기본 mic). 예전에는 file 이 한 번이라도 보이면 마이크를 안 쓴다고 봐서 '--source=file --source=mic' 이
# 오디오 확인 없이 마이크 데모로 떴다. --selftest 는 어디에 있든 마이크를 쓰지 않는다 —
# main() 이 --source 와 상관없이 selftest 로 간다. argparse 의 줄임말(--sou file)은 보지 않는다(문서에 없는 꼴).
# bash 3.2 그대로 돌게 `for a; do` 와 if · case 만 쓴다(`A && B` 한 줄은 set -e 에 걸린다).
SOURCE_ARG="mic"
SELFTEST_ARG=0
prev=""
for a; do
  if [ "$prev" = "--source" ]; then SOURCE_ARG="$a"; fi
  case "$a" in
    --source=*) SOURCE_ARG="${a#--source=}" ;;
    --selftest) SELFTEST_ARG=1 ;;
  esac
  prev="$a"
done
NEEDS_MIC=1
if [ "$SOURCE_ARG" = "file" ] || [ "$SELFTEST_ARG" = "1" ]; then NEEDS_MIC=0; fi

# .ready 는 setup 이 **검증까지 통과**했을 때만 생긴다. import 만 되는 반쪽 설치를
# 준비 완료로 착각하지 않기 위한 표식이다. 첫 줄에 그때의 키(이 repo 커밋 + requirements
# checksum)를 적어 둔다 — 하나라도 움직이면 준비를 다시 돌린다.
need_setup=0
CUR_REF="$(ready_key "$HERE")"      # repo 커밋 + requirements checksum 둘 + DAL 커밋(common.sh)
[ -f "$HERE/.ready" ] || need_setup=1
[ -x "$VPY" ] || need_setup=1
if [ -x "$VPY" ]; then
  # sounddevice 는 일부러 뺐다 — PortAudio 가 없는 서버에서는 import 가 늘 실패해서
  # 실행할 때마다 setup 이 다시 돈다. 마이크 쪽은 doctor.py 가 따로 본다.
  "$VPY" -c "import fastapi, uvicorn, numpy, scipy, soundfile" >/dev/null 2>&1 || need_setup=1
fi
# 합성 예시는 git 에 없다(setup 이 만든다). 누가 예시 폴더나 그 안의 파일 하나를 지웠거나, manifest 에서
# 앱이 찾는 예시(기본 예시 · room_noise · 예시 시나리오의 id)가 빠졌으면 setup 이 다시 만든다 — venv python
# 으로 manifest 를 하나하나 확인한다(common.sh examples_present).
if ! examples_present "$HERE" "$VPY"; then
  need_setup=1
fi

# git pull 로 코드가 바뀌었으면 다시 돌린다 — 새 버전의 엔진 · 예시 생성기 · 의존성이
# 검증을 다시 거쳐야 한다. 이미 갖춰진 것은 setup 이 건너뛰므로 대개 1–2분이면 끝난다.
if [ "$need_setup" = "0" ] && [ "$(head -1 "$HERE/.ready" 2>/dev/null || true)" != "$CUR_REF" ]; then
  echo "Code changed since the last setup - re-running setup for this version."
  need_setup=1
fi

# 직전 setup 이 마이크 없는 실행(파일 리허설 · selftest)에서 돌아 오디오 장치를 열어 보지 않았으면
# (.ready 의 'audio=skipped' 줄), 마이크 데모 전에 한 번 더 돌려 장치까지 확인한다.
if [ "$need_setup" = "0" ] && [ "$NEEDS_MIC" = "1" ] && grep -qx 'audio=skipped' "$HERE/.ready" 2>/dev/null; then
  echo "The last setup did not check the audio input (file rehearsal / selftest) - running setup once with it."
  need_setup=1
fi

if [ "$need_setup" = "1" ]; then
  echo "=================================================="
  if [ -d "$HERE/.venv" ]; then
    echo " Updating the environment for the current version"
  else
    echo " First run - preparing the environment (about 3-8 min with the embedding packages, needs network)"
  fi
  echo "=================================================="
  LOG="$HERE/.setup.log"
  # .ready 는 setup.sh 가 **검증을 다 마친 자리에서** 쓴다(그 뒤에는 예시를 미리 계산해 두는 일만 남는다). 여기서 또 쓰면
  # 안 된다 — 쓰는 곳이 둘이면, setup 이 검증을 건너뛰었거나(SKIP_*) 도중에 바뀐 상태를 위에서 미리 잰 키로
  # "검증됨"이라고 덮어쓰게 된다. 표식을 쓰는 곳은 setup.sh 의 그 한 곳뿐이다.
  # SETUP_NO_MIC=1 이면 setup 의 진단이 오디오 장치를 건너뛰고 .ready 에 'audio=skipped' 를 남긴다.
  NOMIC=0
  if [ "$NEEDS_MIC" = "0" ]; then NOMIC=1; fi
  if SETUP_NO_MIC="$NOMIC" bash "$HERE/setup.sh" 2>&1 | tee "$LOG"; then
    :
  else
    echo
    echo "Setup failed. Full log: $LOG"
    echo "Fix the reported problem and run 'bash run.sh' again."
    exit 1
  fi
  VPY="$HERE/.venv/bin/python"; [ -x "$VPY" ] || VPY="$HERE/.venv/Scripts/python.exe"
  echo
fi

# 앱은 네트워크를 쓰지 않는다 — embedding(ECHO)을 받는 곳은 setup 의 warm-up 하나뿐이고, 여기서는 HuggingFace 가 cache 만 보게
# 한다(사람이 그 변수를 직접 정했으면 그대로 둔다). warm-up 에 실패한 설치에서도 그렇다 — 예전에는 그때만 이 줄을 건너뛰어, 현장에서
# 데모가 뜰 때마다 인터넷을 찾았다. setup.sh 를 부르기 전에 정하면 안 된다: setup 은 이 변수를 '받지 말라는 지시'로 읽는다.
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE-1}"

exec "$VPY" "$HERE/run.py" "$@"
