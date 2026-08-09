# cokac — Claude Code on Telegram & Discord

[Claude Code](https://claude.ai/code) CLI를 Telegram 또는 Discord에서 제어하는 봇입니다. 하나의 코드베이스, 두 개의 프론트엔드 — `COKAC_FRONTEND` 환경변수로 어느 것을 실행할지 결정합니다.

## 기능

- **세션 관리** — 여러 Claude Code 세션을 이름으로 생성·전환·분기(fork)
- **실시간 스트리밍** — Claude 응답을 실시간 편집으로 스트리밍 (Telegram 4096자 · Discord 2000자 청킹)
- **스케줄** — cron 표현식으로 프롬프트 자동 실행 (일일 요약, 리마인더 등)
- **파일 업/다운로드** — 첨부를 Claude 컨텍스트에 자동 주입, `/download` 로 파일 회수
- **셸 실행** — `!<명령>` 동기, `!&<명령>` 백그라운드 (확인 모드 지원)
- **작업 위임** — `/delegate <세션> <작업>`으로 특정 세션에 태스크 할당
- **워크스페이스 프리셋** — 프로젝트별 작업 디렉토리 + 시스템 프롬프트 세트
- **에이전트** — 이름 있는 페르소나 (`@research 이 논문 요약`)
- **접근 제어** — Telegram `ALLOWED_CHAT_IDS` · Discord `DISCORD_ALLOWED_USERS` 화이트리스트
- **macOS launchd** — 시스템 시작 시 자동 실행, 크래시 자동 재시작

## 요구 사항

- macOS (launchd 사용). OAuth 로그인 상태의 Claude Code CLI는 macOS Keychain에서 토큰을 읽기 때문에 Docker/Linux 서버 배포는 API-key 모드 전환 필요.
- Python 3.11+
- [Claude Code CLI](https://claude.ai/code) 설치 및 인증 완료
- (Telegram) Bot Token — [BotFather](https://t.me/BotFather)에서 발급
- (Discord) Bot Token — [Developer Portal](https://discord.com/developers/applications), Message Content Intent 활성, 개인 Guild 초대

## 설치

```bash
# 1. 저장소 클론
git clone https://github.com/<your-username>/cokac.git ~/.cokac

# 2. 토큰 설정
cp ~/.cokac/.env.example ~/.cokac/.env
nano ~/.cokac/.env   # TELEGRAM_BOT_TOKEN 또는 DISCORD_BOT_TOKEN 입력

# 3. venv + 패키지 설치
bash ~/.cokac/install.sh   # Telegram 유닛 등록
# Discord도 원하면:
sed "s|{HOME}|$HOME|g" ~/.cokac/com.cokac-discord.plist.template > ~/.cokac/com.cokac-discord.plist
cp ~/.cokac/com.cokac-discord.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.cokac-discord.plist
```

## 환경 변수 (.env)

| 변수 | 필수 | 설명 |
|------|------|------|
| `TELEGRAM_BOT_TOKEN` | Telegram | BotFather에서 발급 |
| `ALLOWED_CHAT_IDS` | Telegram 권장 | 허용할 Telegram chat_id 목록 (쉼표 구분) |
| `DISCORD_BOT_TOKEN` | Discord | Developer Portal에서 발급 |
| `DISCORD_ALLOWED_USERS` | Discord 권장 | 허용할 Discord user_id 목록 (쉼표 구분) |
| `COKAC_FRONTEND` | — | `telegram`(기본) 또는 `discord`. 각 launchd 유닛의 plist에서 설정됨 |
| `COKAC_STATE_DIR` | — | 상태 저장 디렉토리 (기본: `~/.cokac`). Discord 유닛은 `~/.cokac-discord`로 지정 |
| `CLAUDE_BIN` | — | claude 바이너리 경로 (기본: `~/.local/bin/claude`) |
| `WORK_DIR` | — | Claude 작업 디렉토리 기본값 (기본: 홈 디렉토리) |

## 커맨드

프론트엔드마다 UX가 다릅니다 — Telegram은 InlineKeyboard 버튼 흐름, Discord는 slash + typed args + ephemeral 응답.

| 커맨드 | Telegram | Discord | 설명 |
|--------|----------|---------|------|
| `/start` / `/help` | `/start` | `/help` | 봇 소개 |
| `/new [이름]` | ✓ | ✓ | 새 세션 시작 |
| `/sessions` | 버튼 목록 | `action:list` | 세션 목록 |
| `/resume <id>` | ✓ | ✓ | 세션 활성화 |
| `/fork [이름]` | ✓ | ✓ | 현재 세션 분기 |
| `/clear` | 봇 발신 메시지 일괄 삭제 | 다음 메시지 fresh (Discord 삭제 API 제약) |
| `/agent create\|list\|del\|show\|tools\|session` | ✓ | `action:` arg | 에이전트 CRUD |
| `/delegate <세션> <작업>` | ✓ | ✓ | 작업 위임 |
| `/model \| /effort \| /budget \| /remote` | ✓ | ✓ | Claude CLI 파라미터 |
| `/instruction \| /allowedtools \| /wd` | ✓ | ✓ | 채팅 컨텍스트 |
| `/ws create\|switch\|list\|del` | ✓ | `action:` arg | 워크스페이스 |
| `/config list\|set` | ✓ | ✓ | 모든 설정 |
| `/silent \| /debug \| /envvars` | ✓ | ✓ | 표시/디버깅 |
| `/schedule add\|list\|del` · `/schedules` | ✓ | ✓ | cron 스케줄 |
| `/download <경로>` | ✓ | ✓ | 파일 회수 |
| `/status \| /procs \| /usage \| /version \| /reload` | ✓ | ✓ | 관리 |
| `!<명령>` / `!&<명령>` | ✓ | ✓ | 셸 실행 (동기 / 백그라운드) |

### /config 키

| 키 | 기본값 | 설명 |
|----|--------|------|
| `agent_hint` | `""` | 모든 요청에 붙는 시스템 프롬프트 |
| `shell_confirm` | `false` | `!` 명령 실행 전 확인 요청 |
| `auto_resume` | `true` | 마지막 세션 자동 이어받기 |
| `work_dir` | `""` | 이 채팅의 Claude 작업 디렉토리 |
| `claude_model` · `effort` · `max_budget_usd` · `max_turns` · `bare` | | Claude CLI 파라미터 |

## 봇 관리

```bash
# Telegram
launchctl kickstart -k gui/$UID/com.cokac      # 재시작
launchctl bootout   gui/$UID/com.cokac         # 중지
tail -f ~/.cokac/bot.log

# Discord
launchctl kickstart -k gui/$UID/com.cokac-discord
tail -f ~/.cokac-discord/bot.log

# 한쪽 유닛을 재부팅 후에도 자동 로드 안 되게 (예: Telegram 유휴)
mv ~/Library/LaunchAgents/com.cokac.plist ~/Library/LaunchAgents/com.cokac.plist.disabled
# 부활:
mv ~/Library/LaunchAgents/com.cokac.plist{.disabled,} && launchctl load ~/Library/LaunchAgents/com.cokac.plist

# 수동 실행 (디버그용)
cd ~/.cokac && COKAC_FRONTEND=discord .venv/bin/python bot.py
```

## 파일 구조

```
~/.cokac/
├── bot.py                        # 엔트리 라우터 (COKAC_FRONTEND env → frontends/*/entry)
├── state.py                      # COKAC_STATE_DIR lazy resolve
├── backend_base.py               # RunConfig + Backend Protocol
├── backend_factory.py            # Backend 선택
├── claude.py                     # Claude Code CLI 서브프로세스 (스트리밍)
├── claude_backend.py             # Backend 어댑터
├── session.py                    # 세션 영속성 (chat_id 키잉)
├── config_store.py               # 채팅별 설정
├── agents_store.py               # 이름 있는 에이전트
├── workspace_store.py            # 워크스페이스 프리셋
├── task_manager.py               # 인메모리 실행 태스크
├── frontends/
│   ├── telegram/
│   │   ├── entry.py              # Telegram Application 초기화
│   │   ├── msg_store.py          # 메시지 ID 추적 (/clear)
│   │   ├── scheduler.py          # cron 파서 + JobQueue 등록
│   │   └── handlers/{commands,message,file,shell}.py
│   └── discord/
│       ├── entry.py              # discord.py 2.x commands.Bot
│       ├── msg_store.py          # 채널별 msg id (/clear 아날로그)
│       ├── scheduler.py          # tasks.loop 폴링 + 자체 cron 파서
│       └── handlers/{commands,message,file,shell}.py
├── com.cokac.plist.template          # Telegram launchd
├── com.cokac-discord.plist.template  # Discord launchd
├── install.sh
├── requirements.txt
└── .env.example
```

**상태 격리**: 각 프론트엔드는 자신의 상태 디렉토리를 사용합니다.
- Telegram → `~/.cokac/data/*.json`
- Discord → `~/.cokac-discord/data/*.json`

## 라이선스

MIT
