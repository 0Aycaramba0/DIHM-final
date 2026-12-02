#!/bin/bash
# DIHM GUI 실행 (맥, 더블클릭). software 폴더를 어느 맥에 복사해도 된다.
# 처음 한 번은 이 폴더에 .venv를 만들고 패키지를 받는다 (인터넷 필요).
# 이 프로젝트 맥처럼 두 단계 위(02_응용광학실험/.venv)에 쓸 수 있는 환경이 있으면 그것을 쓴다.
cd "$(dirname "$0")" || exit 1
CHECK='import sys, tkinter; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
DEPS='import sys, tkinter, numpy, matplotlib, PIL; sys.exit(0 if sys.version_info >= (3, 10) else 1)'
if [ ! -d .venv ] && [ -x ../../.venv/bin/python ] && ../../.venv/bin/python -c "$DEPS" 2>/dev/null; then
  [ -n "$DIHM_SETUP_ONLY" ] && { echo "설치 확인 끝 (../../.venv 사용)"; exit 0; }
  echo "GUI를 엽니다 (../../.venv). 이 창은 GUI를 닫을 때까지 열어 두세요."
  ../../.venv/bin/python dihm_gui.py || read -r -p "오류로 끝났습니다. 위 내용을 확인하고 Enter를 누르세요." _
  exit 0
fi

if [ ! -x .venv/bin/python ] || ! .venv/bin/python -c "$CHECK" 2>/dev/null; then
  PY=""
  for c in python3.14 python3.13 python3.12 python3.11 python3.10 python3 \
           /Library/Frameworks/Python.framework/Versions/Current/bin/python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && "$c" -c "$CHECK" 2>/dev/null; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    echo "tkinter가 들어 있는 Python 3.10 이상을 찾지 못했습니다."
    echo "  - python.org에서 macOS용 Python을 설치하거나 (tkinter 포함)"
    echo "  - Homebrew를 쓰면: brew install python python-tk"
    read -r -p "Enter를 누르면 닫힙니다." _
    exit 1
  fi
  echo "Python: $PY ($("$PY" --version))"
  rm -rf .venv
  echo "가상환경을 만듭니다 (.venv)..."
  "$PY" -m venv .venv || { read -r -p "가상환경 생성 실패. Enter를 누르면 닫힙니다." _; exit 1; }
fi

if [ ! -f .venv/installed.txt ] || ! cmp -s requirements.txt .venv/installed.txt; then
  echo "패키지를 설치합니다 (처음 한 번, 수 분 걸릴 수 있음)..."
  .venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt \
    || { read -r -p "패키지 설치 실패 (인터넷 연결 확인). Enter를 누르면 닫힙니다." _; exit 1; }
  cp requirements.txt .venv/installed.txt
fi

[ -n "$DIHM_SETUP_ONLY" ] && { echo "설치 확인 끝"; exit 0; }
echo "GUI를 엽니다. 이 창은 GUI를 닫을 때까지 열어 두세요."
.venv/bin/python dihm_gui.py || read -r -p "오류로 끝났습니다. 위 내용을 확인하고 Enter를 누르세요." _
