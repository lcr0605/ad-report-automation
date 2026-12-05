#!/usr/bin/env bash
# 플러그인 MCP 서버 실행기: ad-report mcp <filesystem|sqlite|google-sheets|discord>
# 작업 폴더는 ADREPORT_HOME (플러그인 설정에서 ${CLAUDE_PROJECT_DIR}로 넘김).
# 서버 프로세스의 표준출력은 MCP 통신에 쓰이므로 안내 메시지는 모두 표준에러로 보낸다.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE="${ADREPORT_STATE:-$HOME/.ad-report}"
HOME_DIR="${ADREPORT_HOME:-${CLAUDE_PROJECT_DIR:-$PWD}}"
SECRETS="$HOME_DIR/.secrets"
name="${1:-}"

need_init() { echo "[ad-report] $1 — 작업 폴더에서 'ad-report init'을 먼저 실행한 뒤 /mcp에서 다시 연결하세요." >&2; exit 1; }

case "$name" in
  filesystem)
    mkdir -p "$HOME_DIR/data/inbox" "$HOME_DIR/output"
    exec npx -y @modelcontextprotocol/server-filesystem@2026.7.10 "$HOME_DIR/data" "$HOME_DIR/output"
    ;;
  sqlite)
    [ -x "$STATE/venv-mcp/bin/mcp-server-sqlite" ] || need_init "MCP 가상환경이 없습니다"
    mkdir -p "$HOME_DIR/db"
    exec "$STATE/venv-mcp/bin/mcp-server-sqlite" --db-path "$HOME_DIR/db/adreport.db"
    ;;
  google-sheets)
    [ -x "$STATE/venv-mcp/bin/mcp-google-sheets" ] || need_init "MCP 가상환경이 없습니다"
    [ -s "$SECRETS/credentials.json" ] || [ -s "$SECRETS/service_account.json" ] || {
      echo "[ad-report] Google 인증 파일이 없습니다(.secrets/credentials.json). docs/SETUP.md의 Google 단계를 진행하세요. 구글 시트 없이도 HTML 리포트는 만들 수 있습니다." >&2; exit 1; }
    export CREDENTIALS_PATH="$SECRETS/credentials.json"
    export TOKEN_PATH="$SECRETS/token.json"
    export SERVICE_ACCOUNT_PATH="$SECRETS/service_account.json"
    export ENABLED_TOOLS="${ENABLED_TOOLS:-create_spreadsheet,get_spreadsheet_info,list_spreadsheets,search_spreadsheets,list_sheets,get_sheet_data,update_cells,batch_update,share_spreadsheet}"
    exec "$STATE/venv-mcp/bin/mcp-google-sheets"
    ;;
  discord)
    TOKEN_FILE="$SECRETS/discord_token.txt"
    [ -s "$TOKEN_FILE" ] || { echo "[ad-report] 디스코드 봇 토큰이 없습니다(.secrets/discord_token.txt). 디스코드 전송은 선택 기능입니다. docs/SETUP.md 참고." >&2; exit 1; }
    DIR="$STATE/discord-mcp"
    if [ ! -f "$DIR/node_modules/mcp-discord/build/index.js" ]; then
      mkdir -p "$DIR"
      (cd "$DIR" && [ -f package.json ] || npm init -y >/dev/null 2>&1
       cd "$DIR" && npm install --ignore-scripts --no-audit --no-fund --save-exact mcp-discord@1.5.4 >&2)
    fi
    export DISCORD_TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
    exec node "$DIR/node_modules/mcp-discord/build/index.js"
    ;;
  *)
    echo "사용법: ad-report mcp <filesystem|sqlite|google-sheets|discord>" >&2; exit 2 ;;
esac
