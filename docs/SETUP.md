# 광고 리포트 자동화 설치 및 Google 연동 설정

## 0. 설치 (최초 1회)

Claude Code에서:
```
/plugin marketplace add lcr0605/ad-report-automation
/plugin install ad-report-automation@ad-report-automation
```
분석할 폴더에서 `claude`를 열고 "마케팅 분석 시작하자"라고 하면 `ad-report init`이 실행되어 작업 폴더와 Python 가상환경(`~/.ad-report/venv`, `~/.ad-report/venv-mcp`)을 준비합니다.

- Python 3.10~3.13이 필요합니다. 실행기가 정상 동작하는 인터프리터를 자동으로 고릅니다. 직접 지정하려면 `ADREPORT_PYTHON=python3.12`.
- 가상환경 위치를 바꾸려면 `ADREPORT_STATE`, 작업 폴더를 고정하려면 `ADREPORT_HOME`.
- 설치 후 `/mcp`에서 ad-report 서버(filesystem, sqlite)가 연결됐는지 확인합니다. google-sheets와 discord는 아래 설정을 마쳐야 연결됩니다.

## 1~3. Google OAuth 클라이언트 만들기 (최초 1회, 약 5분)

Google 정책상 이 단계는 자동화할 수 없어 직접 해야 합니다.

1. **프로젝트와 API**
   - https://console.cloud.google.com 에 접속합니다.
   - 상단에서 프로젝트를 선택하거나 새로 만듭니다(예: `ad-report`).
   - 「API 및 서비스 → 라이브러리」에서 **Google Sheets API**와 **Google Drive API**를 각각 「사용」으로 켭니다.

2. **OAuth 동의 화면**
   - 「API 및 서비스 → OAuth 동의 화면」(또는 「Google 인증 플랫폼」)으로 갑니다.
   - 사용자 유형은 **외부**를 고르고, 앱 이름(광고 리포트 자동화)과 이메일을 입력합니다.
   - 「대상 → 테스트 사용자」에 **본인 Google 계정**을 추가합니다. 추가하지 않으면 로그인이 차단됩니다.

3. **OAuth 클라이언트 ID**
   - 「사용자 인증 정보 → 사용자 인증 정보 만들기 → OAuth 클라이언트 ID」로 갑니다.
   - 애플리케이션 유형은 **데스크톱 앱**을 고르고 만듭니다.
   - **JSON 다운로드** 후 파일 이름을 `credentials.json`으로 바꿔 **작업 폴더**의 `.secrets/credentials.json`에 넣습니다.

## 4. 로그인

```sh
ad-report google-login        # Claude Code에서 실행하거나, 터미널에서 <저장소>/bin/ad-report google-login
```
브라우저에 Google 로그인 창이 열립니다. 계정을 고르고 권한을 허용하면 `.secrets/token.json`이 저장됩니다.
「확인되지 않은 앱」 경고가 나오면 「고급 → 광고 리포트 자동화(으)로 이동」을 누르세요. 본인이 만든 테스트 앱이라 나오는 경고입니다.

Claude Code에서 "마케팅 분석 시작하자"라고 하면 토큰이 없을 때 이 명령을 자동으로 실행합니다.

## 5. Claude Code에서 MCP 연결

플러그인이 MCP 서버 4개를 등록합니다. 모두 작업 폴더(Claude Code를 연 폴더)를 기준으로 동작합니다.
- `filesystem`: data/, output/ 파일 읽기·쓰기
- `sqlite`: db/adreport.db 조회
- `google-sheets`: 스프레드시트 생성·기록 (`.secrets/credentials.json` 필요)
- `discord`: 리포트 전송 (`.secrets/discord_token.txt` 필요)

`/mcp`로 연결 상태를 확인할 수 있습니다. 로그인 직후에는 google-sheets를 **Reconnect** 해야 새 토큰을 읽습니다.

## 보안

- `ad-report init`이 `.secrets/`, `data/`, `db/`, `output/`, `mappings/`에 `.gitignore`를 만듭니다. 지우지 마세요.
- 토큰은 본인 Google Drive와 Sheets에 접근할 수 있습니다. 더 이상 쓰지 않으면 https://myaccount.google.com/permissions 에서 광고 리포트 자동화 접근을 해제하세요.
- 광고 리포트 자동화는 직접 만든 스프레드시트에만 기록합니다(`create_spreadsheet`로 만든 ID를 DB 설정에 저장).

## 문제 해결

| 증상 | 해결 |
|---|---|
| google-sheets 서버가 실패 | `ad-report doctor`로 토큰 확인 → `ad-report google-login` → `/mcp` Reconnect |
| `access_denied` | OAuth 동의 화면의 테스트 사용자에 본인 계정 추가 |
| `exceeds grid limits` | `sheets plan`을 `--existing`(get_spreadsheet_info 결과)으로 다시 생성 |
| 한글 CSV가 깨짐 | 자동으로 cp949/euc-kr을 감지함. 계속 깨지면 UTF-8로 다시 저장 |

## 디스코드 연결 (선택)

리포트를 디스코드 채널로 보내려면 봇을 한 번 만들어 둔다. 서버는 `mcp-discord@1.5.4`(버전 고정, 처음 연결할 때 `~/.ad-report/discord-mcp`에 `--ignore-scripts`로 설치)이다.

1. https://discord.com/developers/applications → **New Application** → 이름 입력(예: 광고 리포트 자동화).
2. 왼쪽 **Bot** → **Reset Token** → 토큰 복사.
   - 같은 화면의 **Message Content Intent**를 켠다(메시지 읽기 도구용).
3. 토큰을 작업 폴더의 `.secrets/discord_token.txt`에 저장한다. 채팅에 붙여 넣지 않는다.
   ```bash
   pbpaste > .secrets/discord_token.txt   # 토큰을 복사해 둔 상태에서
   ```
4. 왼쪽 **OAuth2 → URL Generator** → Scopes: `bot` → Bot Permissions: `View Channels`, `Send Messages`, `Attach Files`, `Read Message History` → 생성된 URL로 봇을 내 서버에 초대한다.
5. 디스코드 설정 → 고급 → **개발자 모드**를 켜고, 보낼 채널을 우클릭 → **채널 ID 복사**.
6. Claude Code에서 `/mcp` → `discord` 재연결.

토큰은 실행기(`scripts/mcp_server.sh`)가 읽어 환경변수로만 넘기며 설정 파일에는 적지 않는다.
채널 ID는 Claude에게 알려 주면 `ad-report config discord_channel_id <ID>`로 작업 폴더 DB에 저장된다.
