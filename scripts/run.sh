#!/usr/bin/env bash
# DaveBlogHelper 실행기 — 사진 + 메모 → Dave 스타일 블로그 초안.
#
#   bash scripts/run.sh            # 기본 포트 8000
#   PORT=9000 bash scripts/run.sh  # 포트 변경
#
# 띄운 뒤 브라우저에서 접속:
#   - 이 PC:  http://localhost:8000
#   - 같은 WiFi 폰: http://<아래 출력된 LAN IP>:8000
#
# 종료: Ctrl+C
set -euo pipefail

cd "$(dirname "$0")/.."
export PATH="$HOME/.local/bin:$PATH"
PORT="${PORT:-8000}"

# 의존성 가드 (없으면 설치)
python3 -c "import fastapi, uvicorn, multipart, pillow_heif" 2>/dev/null \
  || { echo "[run] 의존성 설치 중…"; pip install -r requirements.txt -q; }

# claude CLI 가드 (생성 백엔드)
command -v claude >/dev/null 2>&1 \
  || { echo "[run] ⚠️ 'claude' CLI 가 PATH 에 없습니다. Claude Code 설치 + 로그인(/login) 필요."; }

echo "[run] 폰에서 접속할 주소 (같은 WiFi):"
hostname -I 2>/dev/null | tr ' ' '\n' | grep -E '^(192|10|172)\.' | sed "s#^#  http://#; s#\$#:${PORT}#"
echo "[run] 이 PC: http://localhost:${PORT}"
echo

exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --reload
