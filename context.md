# cokac — Claude Code 봇 컨텍스트

## 프로젝트 개요
Telegram 또는 Discord 메시지를 받아 Claude Code CLI를 서브프로세스로 실행하고 응답을 반환하는 봇. launchd 서비스 (`com.cokac`, `com.cokac-discord`)로 상시 실행. OAuth 전용 운영 (API key 미사용, macOS Keychain을 통한 인증).

## 아키텍처 (2026-08-09 이후: dual-frontend)

- `bot.py`: 엔트리 **라우터**. `COKAC_FRONTEND` 환경변수(`telegram` 기본 / `discord`)로 `frontends.telegram.entry.main()` 또는 `frontends.discord.entry.main()` 을 dispatch.
- `state.py`: 상태 디렉토리 SSOT. `data_dir()` 함수가 `COKAC_STATE_DIR` env를 **call time에 lazy resolve** (import 순서 무관). Telegram=`~/.cokac/`, Discord=`~/.cokac-discord/`.
- `backend_base.py`: `RunConfig` 데이터클래스 + `Backend` Protocol (파라미터 구조화, 프론트엔드 독립)
- `backend_factory.py`: 채팅별 backend 선택 (현재 claude 백엔드만)
- `claude.py`: `_build_cmd()`, `stream_response()`, `SessionNotFoundError` + 자동재시도
- `claude_backend.py`: `RunConfig` → claude CLI 어댑터
- `session.py` · `config_store.py` · `agents_store.py` · `workspace_store.py` · `task_manager.py`: 프론트엔드 독립 상태 스토어. 파일 경로는 모두 `state.data_dir()` 통해 lazy resolve.
- `frontends/telegram/`: Telegram 어댑터 (entry, handlers, msg_store, scheduler)
- `frontends/discord/`: Discord 어댑터 (entry, handlers, msg_store, scheduler)

## 변경 금지 사항

### bare=False (기본값)
`--bare=True`는 OAuth 인증을 파괴한다. `ANTHROPIC_API_KEY`가 없으면 "Not logged in" 에러.
bare 모드로 생성된 세션은 Claude 스토어에 저장 안 됨 → `--resume` 시 "No conversation found" 오류.

### thedotmack hooks 비활성화 상태 유지
`~/.claude/plugins/marketplaces/thedotmack/plugin/hooks/hooks.json.disabled`
smart-install.js의 SessionStart hook이 300초 타임아웃으로 봇을 블록함.

### Docker 배포 금지 (OAuth 유지 시)
macOS Keychain 접근 불가 → OAuth 토큰 읽기 실패. Docker로 옮기려면 `bare=True + ANTHROPIC_API_KEY` 로 아키텍처 전환 필요. 개인 사용 목적이면 launchd 로컬 실행이 정답.

## 프론트엔드별 특유 사항

### Telegram
- 메시지 4096자, edit rate 관대 (1.5s 간격)
- InlineKeyboard 버튼 UX (`/sessions` `/schedule` 등)
- `/clear`가 실제로 봇 발신 메시지를 batch delete (100개씩)
- python-telegram-bot JobQueue (APScheduler 백엔드)

### Discord
- 메시지 2000자 청킹, edit rate 5/sec/channel (1.0s 간격)
- Slash command + Ephemeral 응답 (개인 DM 사생활)
- InlineKeyboard 대신 slash subcommand args로 평탄화 (`/agent action:create name:X prompt:Y`)
- `!cmd` / `!&cmd` 셸 프리픽스 라우팅
- `discord.ext.tasks.loop(30s)` 폴링 + 자체 cron 파서 (5-field, `*`/`*/step`/`a-b`/`a,b,c`)
- Message Content Intent 필요 (Developer Portal에서 활성화)
- Global slash sync 최대 1시간 → 개인 봇은 `bot.tree.copy_global_to(guild); tree.sync(guild=guild)` 로 즉시 반영

## 알려진 제약 및 기술부채
- `_scheduled_job()`이 chat별 model/effort/budget 설정을 반영 안 함 (Telegram) — Discord는 `_run_scheduled_prompt` 에서 반영됨
- `/remote` 커맨드: `claude --remote` 플래그 실제 동작 미검증
- `claude_stderr.log` 디버깅 잔여 파일 제거 필요
- Discord `/clear`는 실제 삭제가 아닌 flag 설정만 (batch delete API 부재 우회)
- Discord 셸 `!cmd` 확인 게이트 부재 (`shell_confirm=true` config 반영 안 됨)

## 디버깅 체크리스트 (응답없음 증상)
1. `tail -50 ~/.cokac/bot.log` (Telegram) 또는 `~/.cokac-discord/bot.log` (Discord) — 편집 타이밍 확인
2. `ps aux | grep ".local/bin/claude"` — 서브프로세스 생성 여부
3. `cat ~/.cokac/claude_stderr.log` — 에러 메시지 (파일 존재 시)
4. `claude --print --resume <session_id> "ping"` — 세션 유효성 직접 테스트
5. `find ~/.claude/plugins -name "hooks.json" | xargs grep -l "SessionStart"` — 블로킹 훅 확인
6. `launchctl list | grep cokac` — 유닛 상태 및 lastExitStatus 확인
