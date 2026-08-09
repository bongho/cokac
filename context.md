# cokac — Telegram → Claude Code 봇 컨텍스트

## 프로젝트 개요
Telegram 메시지를 받아 Claude Code CLI를 서브프로세스로 실행하고 응답을 반환하는 봇.
launchd 서비스(`com.cokac`)로 상시 실행. OAuth 전용 운영 (API key 미사용).

## 핵심 아키텍처
- `backend_base.py`: `RunConfig` 데이터클래스 (파라미터 구조화)
- `claude.py`: `_build_cmd()`, `stream_response()`, `SessionNotFoundError` + 자동재시도
- `claude_backend.py`: `RunConfig` 어댑터
- `config_store.py`: 사용자별 설정 저장
- `handlers/message.py`: `_build_run_cfg()` 헬퍼, 스트리밍 처리
- `handlers/commands.py`: 모든 `/커맨드` 구현
- `bot.py`: Telegram Application 진입점

## 변경 금지 사항

### bare=False (기본값)
`--bare=True`는 OAuth 인증을 파괴한다. `ANTHROPIC_API_KEY`가 없으면 "Not logged in" 에러.
bare 모드로 생성된 세션은 Claude 스토어에 저장 안 됨 → `--resume` 시 "No conversation found" 오류.

### thedotmack hooks 비활성화 상태 유지
`~/.claude/plugins/marketplaces/thedotmack/plugin/hooks/hooks.json.disabled`
smart-install.js의 SessionStart hook이 300초 타임아웃으로 봇을 블록함.

## 알려진 제약 및 기술부채
- `run()` 함수에 타임아웃 없음 (`proc.communicate()` 무한 대기 가능)
- `_scheduled_job()`이 chat별 model/effort/budget 설정을 반영 안 함
- `/remote` 커맨드: `claude --remote` 플래그 실제 동작 미검증
- `claude_stderr.log` 디버깅 잔여 파일 제거 필요

## 디버깅 체크리스트 (응답없음 증상)
1. `tail -50 ~/.cokac/bot.log` — sendMessage 후 editMessageText 타이밍 확인
2. `ps aux | grep ".local/bin/claude"` — 서브프로세스 생성 여부
3. `cat ~/.cokac/claude_stderr.log` — 에러 메시지 (파일 존재 시)
4. `claude --print --resume <session_id> "ping"` — 세션 유효성 직접 테스트
5. `find ~/.claude/plugins -name "hooks.json" | xargs grep -l "SessionStart"` — 블로킹 훅 확인
