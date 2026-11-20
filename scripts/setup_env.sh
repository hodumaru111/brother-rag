#!/usr/bin/env bash
# 개발 환경 한 번에 설정 (macOS / Linux / Windows Git Bash)
#   bash scripts/setup_env.sh            # 전체 설치 (권장: 재실행 검증을 위해 모두 같은 환경)
#   TORCH_CPU=1 bash scripts/setup_env.sh  # Linux에서 GPU 없을 때 CPU용 torch 먼저 설치 (용량 절약)
set -euo pipefail
cd "$(dirname "$0")/.."

PY="${PY:-}"
if [ -z "$PY" ]; then
  for c in python3.12 python3.14 python3.13 python3.11 python3 python; do
    if command -v "$c" >/dev/null 2>&1; then PY="$c"; break; fi
  done
fi
echo "▶ Python: $($PY --version)"

if [ ! -d .venv ]; then "$PY" -m venv .venv; fi
# shellcheck disable=SC1091
if [ -f .venv/bin/activate ]; then source .venv/bin/activate; else source .venv/Scripts/activate; fi

python -m pip install --upgrade pip -q
if [ "${TORCH_CPU:-0}" = "1" ]; then
  echo "▶ CPU 전용 torch 설치"
  pip install -q torch --index-url https://download.pytorch.org/whl/cpu
fi
echo "▶ 패키지 설치 (pyproject.toml 고정 버전)"
pip install -q -e ".[all]"

if [ -d .git ]; then pre-commit install; else echo "⚠ git 저장소가 아니라 pre-commit 훅은 나중에 설치 (pre-commit install)"; fi
[ -f .env ] || { cp .env.example .env; echo "▶ .env 생성 — API 키를 채우세요"; }
mkdir -p data/raw data/processed data/index

echo "▶ 환경 점검"
python scripts/doctor.py --fix-names || true
echo
echo "다음: source .venv/bin/activate (Windows Git Bash: source .venv/Scripts/activate) → make smoke"
