#!/usr/bin/env bash
# cokac 설치 스크립트
set -e
COKAC_DIR="$HOME/.cokac"
cd "$COKAC_DIR"

echo "=== cokac 설치 ==="

# 1. 가상환경
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
  echo "✅ 가상환경 생성됨"
fi
source .venv/bin/activate

# 2. 의존성 설치
pip install -q -r requirements.txt
echo "✅ 패키지 설치됨"

# 3. 비밀 값: 평문 .env는 쓰지 않는다. sops로 암호화한 cokac.enc.env만 쓴다 (2026-12-03, 악성코드 사고 뒤)
SOPS_BIN="$(command -v sops || true)"
export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-$HOME/.config/sops/age/keys.txt}"
if [ -z "$SOPS_BIN" ] || [ ! -f "$SOPS_AGE_KEY_FILE" ]; then
  echo "❌ sops 또는 age 키($SOPS_AGE_KEY_FILE)가 없습니다. brew install sops age 후 키를 준비하세요"
  exit 1
fi
if [ -f ".env" ]; then
  echo "❌ 평문 ~/.cokac/.env가 있습니다. 값을 cokac.enc.env로 옮기고 .env를 지운 뒤 다시 실행하세요"
  exit 1
fi
if [ ! -f "cokac.enc.env" ]; then
  echo "⚠️  cokac.enc.env가 없습니다. 아래 명령으로 만들고(편집기에 .env.example 항목을 채움) 다시 실행하세요"
  echo "   cd ~/.cokac && sops --age \"\$(age-keygen -y $SOPS_AGE_KEY_FILE)\" cokac.enc.env"
  exit 1
fi
echo "✅ cokac.enc.env 존재 (sops)"

# 4. 데이터 디렉토리
mkdir -p data uploads
echo "✅ 디렉토리 준비됨"

# 5. launchd 등록 (인자: discord | telegram, 기본 discord)
FRONTEND="${1:-discord}"
case "$FRONTEND" in
  discord) LABEL="com.cokac-discord"; mkdir -p "$HOME/.cokac-discord" ;;
  telegram) LABEL="com.cokac" ;;
  *) echo "❌ 프런트엔드는 discord 또는 telegram"; exit 1 ;;
esac
PLIST_TMPL="$COKAC_DIR/$LABEL.plist.template"
PLIST_SRC="$COKAC_DIR/$LABEL.plist"
PLIST_DST="$HOME/Library/LaunchAgents/$LABEL.plist"
sed -e "s|{HOME}|$HOME|g" -e "s|{SOPS}|$SOPS_BIN|g" "$PLIST_TMPL" > "$PLIST_SRC"
plutil -lint "$PLIST_SRC" >/dev/null
# plist를 바꾼 뒤에는 kickstart가 아니라 bootout → bootstrap이어야 새 정의가 읽힌다 (KI-699)
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
sleep 2
cp "$PLIST_SRC" "$PLIST_DST"
launchctl bootstrap "gui/$(id -u)" "$PLIST_DST"
echo "✅ launchd 등록됨: $LABEL (자동 시작 설정)"

echo ""
echo "=== 완료 ==="
echo "봇 재시작: launchctl kickstart -k gui/\$(id -u)/$LABEL"
echo "봇 중지: launchctl bootout gui/\$(id -u)/$LABEL"
echo "로그 확인: tail -f ~/.cokac/bot.log"
echo "수동 실행: cd ~/.cokac && source .venv/bin/activate && python bot.py"
