"""Google 로그인 (OAuth). 브라우저 창이 열리고, 로그인하면 .secrets/token.json이 저장된다.
Google Sheets MCP는 이 토큰을 그대로 사용한다.

실행: ad-report google-login  (작업 폴더의 .secrets/를 사용)
"""
import json
import os
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

# mcp-google-sheets와 같은 권한 범위
SCOPES = ["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive"]
ROOT = Path(os.environ.get("ADREPORT_HOME") or Path.cwd())  # 작업 폴더
CRED = ROOT / ".secrets" / "credentials.json"
TOKEN = ROOT / ".secrets" / "token.json"


def main() -> int:
    force = "--force" in sys.argv
    if not CRED.exists():
        print(json.dumps({"ok": False, "reason": f"{CRED} 가 없습니다. docs/SETUP.md의 Google 단계를 먼저 진행하세요."},
                         ensure_ascii=False))
        return 2
    creds = None
    if TOKEN.exists() and not force:
        creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
        if creds.valid:
            print(json.dumps({"ok": True, "status": "이미 로그인되어 있습니다."}, ensure_ascii=False))
            return 0
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
                TOKEN.write_text(creds.to_json())
                print(json.dumps({"ok": True, "status": "토큰을 갱신했습니다."}, ensure_ascii=False))
                return 0
            except Exception:
                creds = None
    print("브라우저에서 Google 로그인 창이 열립니다. 로그인 후 권한을 허용하세요...", file=sys.stderr)
    flow = InstalledAppFlow.from_client_secrets_file(str(CRED), SCOPES)
    creds = flow.run_local_server(port=0, open_browser=True,
                                  success_message="광고 리포트 자동화 로그인 완료! 이 창을 닫고 Claude Code로 돌아가세요.")
    TOKEN.write_text(creds.to_json())
    TOKEN.chmod(0o600)
    print(json.dumps({"ok": True, "status": "로그인 완료. Claude Code에서 /mcp 로 google-sheets를 재연결하세요."},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
