#!/usr/bin/env bash
# day1-motor-demo — environment preparation. Normally you do NOT run this directly:
# `bash run.sh` calls it automatically on first run and after every code change.
#
# git pull 뒤에는 그냥 `bash run.sh` — 커밋이 바뀐 것을 알아채고 이걸 다시 돌린다.
# 이미 갖춰진 것은 건너뛰므로 재실행이 안전하다. 첫 실행만 네트워크(pip)가 필요하다.
#
#   PYTHON=python3.12 bash setup.sh       # base interpreter for the venv (default: python3)
#   SKIP_DOCTOR=1 / SKIP_SELFTEST=1       # skip a verification gate (.ready is then NOT written)
#   SKIP_WARMUP=1                         # skip the last step (the first use of each example preset is then slow)
#   HF_HUB_OFFLINE=1 bash setup.sh        # never download the embedding - use it only if it is already in the local cache
#   MOTOR_LIBRARY=/path bash setup.sh     # doctor also checks the outside recordings folder
#   DAL_PATH=/path/to/DAL bash setup.sh   # where the DAL checkout is (default: ../DAL; remembered afterwards)
#   SETUP_NO_MIC=1 bash setup.sh          # doctor skips the audio input (run.sh sets it for --source file
#                                         # and --selftest); .ready then says audio=skipped and the next
#                                         # microphone 'bash run.sh' runs setup once more with the audio check
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
VENV="$HERE/.venv"
# 예시 seed 는 app/config.py(EXAMPLES_SEED · SELFTEST_SEED) 한 곳에서만 정한다 — 생성기가 그걸 읽는다.
# run.sh 가 이 출력을 `| tee .setup.log` 로 받는다. 파이프면 python 이 출력을 모아 두었다가 끝날 때
# 한꺼번에 내서, 가장 긴 selftest 동안 화면이 멈춘 것처럼 보인다 — 줄마다 바로 내보내게 한다.
export PYTHONUNBUFFERED=1

B=$'\033[1m'; G=$'\033[32m'; Y=$'\033[33m'; R=$'\033[31m'; N=$'\033[0m'
step(){ echo; echo "${B}[$1/8] $2${N}"; }
ok(){ echo "      ${G}OK${N}   $1"; }
warn(){ echo "      ${Y}WARN${N} $1"; }
die(){ echo "      ${R}FAIL${N} $1"; exit 1; }

echo "${B}day1-motor-demo setup${N}"

# 돌고 있던 데모를 먼저 정지한다. 안 그러면 새 코드로 setup 해 놓고도 옛 서버가 포트를
# 쥐고 있어 새 서버가 뜨지 못하고(bind: address already in use), 브라우저는 옛 백엔드에
# 계속 붙어 있게 된다. 로직은 run.sh 와 공유한다(common.sh).
. "$HERE/common.sh"
stop_demo "$HERE"

# 여기서부터 환경을 바꾼다. 표식을 **먼저 지운다** — 중간에 실패했는데 옛 표식이 남아
# 있으면, 다음 실행이 "이미 검증된 환경"으로 오해하고 doctor · selftest 를 건너뛸 수 있다.
rm -f "$HERE/.ready"

step 1 "System tools"
# 비싼 단계(pip) 전에 싸게 알 수 있는 전제부터 막는다 — 설치를 태운 뒤에 실패하면 아깝다.
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null 2>&1 \
  || die "$PY not found - install python >= 3.10 (macOS: brew install python@3.12)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info[:2]>=(3,10) else 1)' \
  || die "python >= 3.10 required (found $("$PY" -V 2>&1)) - macOS: brew install python@3.12, or PYTHON=python3.12 bash run.sh"
ok "$("$PY" -V 2>&1)"
# Ubuntu 의 python3 는 venv 를 따로 깔아야 한다(ensurepip 가 빠져 있다). venv 를 새로 만들
# 때만 필요하므로 그때만 본다.
if [ ! -x "$VENV/bin/python" ] && [ ! -x "$VENV/Scripts/python.exe" ]; then
  "$PY" -c 'import venv, ensurepip' >/dev/null 2>&1 \
    || die "python venv support missing - Ubuntu: sudo apt-get install -y python3-venv"
fi
# git 은 선택이다. 쓰는 곳은 '코드가 바뀌면 setup 다시' 판정(common.sh ready_key)과 화면의
# build id 뿐이다. 없으면 requirements.txt 가 바뀔 때만 다시 돈다.
if command -v git >/dev/null 2>&1; then
  ok "git $(git --version 2>/dev/null | awk '{print $3}')"
else
  warn "git not found - a code update will not re-run setup by itself (run 'bash setup.sh' after updating)"
fi

step 2 "Virtual environment"
VPY="$VENV/bin/python"
if [ ! -e "$VPY" ] && [ ! -L "$VPY" ]; then VPY="$VENV/Scripts/python.exe"; fi
if [ -d "$VENV" ] && "$VPY" -c 'import sys' >/dev/null 2>&1; then
  ok "reusing $VENV"
elif [ -L "$VENV" ]; then
  # .venv 가 다른 곳을 가리키는 링크면 손대지 않는다 — --clear 는 링크가 가리키는 쪽을 비운다.
  die "$VENV is a link to an environment whose python does not start - fix or remove the link by hand"
elif [ -d "$VENV" ]; then
  # 바탕 python 이 지워졌거나 올라간 경우(예: brew upgrade) venv 의 python 이 죽은 링크가 된다.
  # 그냥 `python -m venv` 는 이미 있는 링크를 건너뛰어 고쳐지지 않으므로 --clear 로 새로 만든다.
  warn "existing $VENV cannot start python - rebuilding it"
  "$PY" -m venv --clear "$VENV" || die "could not rebuild $VENV"
  ok "rebuilt $VENV"
else
  "$PY" -m venv "$VENV" || die "could not create $VENV (Ubuntu: sudo apt-get install -y python3-venv)"
  ok "created $VENV"
fi
VPY="$VENV/bin/python"; [ -x "$VPY" ] || VPY="$VENV/Scripts/python.exe"
# 오프라인이면 pip 자기 갱신은 경고만 내고 0 으로 끝난다(click 데모 실측, pip 22) — 그래도 막지 않는다.
"$VPY" -m pip install --quiet --upgrade pip || warn "pip self-upgrade failed - continuing with the current pip"

step 3 "Dependencies"
# 여기까지는 torch 가 없다 — 대개 1분 안쪽이다. 이미 다 깔려 있으면 pip 는 네트워크 없이도 0 으로 끝난다.
"$VPY" -m pip install --quiet -r "$HERE/requirements.txt" \
  || die "pip install failed - the first run needs network access (later runs work offline)"
ok "installed"

step 4 "Embedding (ECHO through DAL) - optional"
# 판정은 대역 점수와 embedding 점수를 하나로 합쳐 쓴다. embedding 은 사내 라이브러리 DAL 의 ECHO wrapper 를 **그대로**
# 불러 쓴다: DAL 폴더는 읽기만 한다(checkout · install · 쓰기 없음) — venv 에 그 경로 한 줄(.pth)만 건다.
# DAL 이 없거나 torch 를 못 깔아도 데모는 뜬다(대역 점수만으로 판정, 화면에 표시). 그래서 이 단계는 실패해도 막지 않는다.
SITE="$("$VPY" -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
EMB_STATE="off"
if DAL_DIR="$(dal_dir "$HERE")"; then
  DAL_AT=""
  if [ -e "$DAL_DIR/.git" ]; then DAL_AT=" @ $(git -C "$DAL_DIR" rev-parse --short HEAD 2>/dev/null || echo '?')"; fi
  ok "DAL found: $DAL_DIR$DAL_AT (used as it is - nothing is written there)"
  mkdir -p "$HERE/.lock" && printf '%s\n' "$DAL_DIR" > "$HERE/.lock/dal_path"
  printf '%s\n' "$DAL_DIR" > "$SITE/day1_dal.pth"
  if ! "$VPY" -c 'import torch, torchaudio, einops, safetensors, huggingface_hub' >/dev/null 2>&1; then
    echo "      installing torch (the slow part, a few hundred MB) ..."
    TORCH_PKGS="$(grep -E '^(torch|torchaudio)[=<>~!]' "$HERE/requirements-embedding.txt" | tr '\n' ' ')"
    if [ "$(uname -s)" = "Linux" ]; then
      # Linux 의 PyPI 기본 wheel 은 CUDA 판이다(수 GB) — 데모는 CPU 로 돈다
      # shellcheck disable=SC2086
      "$VPY" -m pip install --quiet $TORCH_PKGS --index-url https://download.pytorch.org/whl/cpu \
        || warn "could not install the CPU build of torch"
    fi
    "$VPY" -m pip install --quiet -r "$HERE/requirements-embedding.txt" \
      || warn "could not install the embedding packages (requirements-embedding.txt)"
  fi
  # ECHO 의 원본 코드 · weight 는 DAL wrapper 가 HuggingFace cache 에서 읽는다. 여기서 한 번 받아 두고(첫 실행만
  # 네트워크), 네트워크 없이도 읽히는지 확인한다 — 현장에는 네트워크가 없을 수 있다.
  if "$VPY" "$HERE/tools/warm_embedding.py"; then
    EMB_STATE="on"
  else
    warn "the embedding is not available - the demo runs with the band score only (the page says so)"
  fi
else
  rm -f "$SITE/day1_dal.pth"
  warn "DAL not found (looked at DAL_PATH, the place used last time, and ../DAL) - the demo runs with the band score only."
  echo "           To use the embedding: put the DAL checkout next to this folder, or run  DAL_PATH=/path/to/DAL bash run.sh"
fi
mkdir -p "$HERE/.lock" && "$VPY" -m pip freeze > "$HERE/.lock/requirements.lock.txt"
printf '%s\n' "$EMB_STATE" > "$HERE/.lock/embedding"
# 네트워크는 위의 warm-up 에서만 쓴다 — 이 뒤의 진단 · selftest · 예시 준비는 cache 만 본다(run.sh 도 같다)
export HF_HUB_OFFLINE="${HF_HUB_OFFLINE-1}"
ok "embedding: $EMB_STATE (lock: .lock/requirements.lock.txt)"

step 5 "Built-in examples (synthetic, fixed seeds)"
# 예시 오디오는 git 에 넣지 않고 여기서 만든다 — repo 에 오디오 파일이 하나도 없어야
# '고객 녹음이 섞이지 않았다'를 기계적으로 확인할 수 있다(.gitignore 가 오디오를 전부 막는다).
# 매번 새로 만든다: setup 은 커밋이 바뀔 때만 돌고, 그 커밋이 생성기를 바꿨을 수 있다.
[ -f "$HERE/tools/make_examples.py" ] || die "tools/make_examples.py missing - incomplete checkout?"
"$VPY" "$HERE/tools/make_examples.py" \
  || die "example generation failed (tools/make_examples.py)"
"$VPY" "$HERE/tools/make_examples.py" --selftest-set \
  || die "selftest example generation failed (tools/make_examples.py --selftest-set)"
# run.sh 와 같은 확인(manifest 둘 + 거기 적힌 파일 전부 + 앱이 찾는 id: 기본 예시 · room_noise · 예시 시나리오)
# — 여기서 통과해야 run.sh 도 다음에 통과한다.
examples_present "$HERE" "$VPY" \
  || die "the generator finished but a manifest, a file it lists, or an example the app needs (default example, room_noise, preset ids) is missing ($EXAMPLES_MANIFEST, $SELFTEST_MANIFEST)"
ok "examples: web/assets/examples (demo set) + .selftest_examples (selftest set, another seed)"

SKIPPED=""
AUDIO_SKIPPED=0
step 6 "Diagnosis"
if [ "${SKIP_DOCTOR:-0}" = "1" ]; then
  warn "skipped (SKIP_DOCTOR=1)"
  SKIPPED="$SKIPPED doctor"
elif [ "${SETUP_NO_MIC:-0}" = "1" ]; then
  # run.sh --source file · --selftest 가 불렀다 — 쓰지 않을 오디오 장치를 열어 보지 않는다. 다른 앱이
  # Scarlett 을 쥐고 있으면 doctor 가 막아서 파일 리허설까지 못 하던 문제. 대신 .ready 에
  # 'audio=skipped' 를 남겨, 다음 마이크 실행이 setup 을 한 번 더 돌려 장치를 확인하게 한다(run.sh).
  if ! "$VPY" "$HERE/doctor.py" --skip-audio; then
    echo
    die "doctor reported blocking problems - setup is NOT demo-ready (SKIP_DOCTOR=1 to bypass)"
  fi
  AUDIO_SKIPPED=1
elif ! "$VPY" "$HERE/doctor.py"; then
  echo
  die "doctor reported blocking problems - setup is NOT demo-ready (SKIP_DOCTOR=1 to bypass)"
fi

step 7 "Selftest (synthetic set, end-to-end)"
if [ "${SKIP_SELFTEST:-0}" = "1" ]; then
  warn "skipped (SKIP_SELFTEST=1)"
  SKIPPED="$SKIPPED selftest"
else
  "$VPY" "$HERE/run.py" --selftest \
    || die "selftest failed - engine/examples mismatch, NOT demo-ready (SKIP_SELFTEST=1 to bypass)"
  ok "selftest passed - demo-ready"
fi

# run.sh 와 같은 표식을 남긴다 — setup.sh 를 손으로 돌린 뒤 run.sh 가 또 돌지 않게.
# 단 검증을 하나라도 건너뛰었으면 **쓰지 않는다**: click 데모는 건너뛰어도 .ready 를 써서,
# 검증 안 된 환경과 검증된 환경을 나중에 구별할 수 없었다. 여기서는 setup 이 싸서(1–2분)
# 다음 `bash run.sh` 가 검증까지 다시 돌게 두는 쪽이 안전하다.
# 3번째 줄 'audio=skipped' = 오디오 장치는 확인하지 않은 준비(마이크 없는 실행용). run.sh 는 키로
# 첫 줄만 읽으므로 이 줄이 있어도 없어도 호환된다. `A && B` 가 아니라 if 로 쓴다 — { } 묶음의 마지막
# 명령이 실패하면 set -e 가 setup 을 끝낸다.
if [ -z "$SKIPPED" ]; then
  {
    ready_key "$HERE"
    date -u +"%Y-%m-%dT%H:%M:%SZ"
    if [ "$AUDIO_SKIPPED" = "1" ]; then echo "audio=skipped"; fi
  } > "$HERE/.ready"
fi

step 8 "Warm-up (example presets)"
# 예시 묶음 · 예시 녹음의 계산(10초 단위의 특징과 embedding)을 미리 해서 .cache 에 둔다 — 첫 시연에서 묶음을 고르고 수십 초를 기다리지
# 않게. 검증이 아니라 준비라서 .ready 를 쓴 뒤에 하고, 실패하거나 도중에 멈춰도 데모는 돈다(처음 한 번 느릴 뿐이다).
if [ "${SKIP_WARMUP:-0}" = "1" ]; then
  warn "skipped (SKIP_WARMUP=1) - the first use of each example preset will be slow"
elif ! "$VPY" "$HERE/run.py" --warm-cache; then
  warn "the warm-up did not finish - the first use of an example preset may be slow"
fi

echo
if [ -n "$SKIPPED" ]; then
  warn "verification skipped:$SKIPPED - .ready NOT written, so the next 'bash run.sh' runs setup again"
  echo "${B}Environment prepared (not verified).${N}"
else
  echo "${B}Environment ready.${N}"
  if [ "$AUDIO_SKIPPED" = "1" ]; then
    echo "      The audio input was not checked (file rehearsal / selftest) - the next microphone run checks it first."
  fi
fi
echo "      Rehearsal (no microphone needed):  bash run.sh --source file"
echo "      Built-in examples:                 pick them in the page's source menu"
