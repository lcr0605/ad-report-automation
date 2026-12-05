"""대용량 원본 탭(Campaign_Data)을 Google Sheets API로 직접 기록한다.

보고서·분석 탭은 MCP로 기록하고, 수천 행짜리 원본 데이터만 이 스크립트가 맡는다.
Claude가 숫자 수만 개를 MCP 호출에 옮겨 적으면 느리고 틀릴 위험이 있기 때문이다.
`sheets plan`이 만든 step JSON을 그대로 읽어 같은 값을 보내므로 내용은 MCP 경로와 같다.

토큰은 MCP 서버와 같은 파일(TOKEN_PATH, 기본 .secrets/token.json)을 쓰며 내용을 출력하지 않는다.

사용법:
  ad-report sheets-bulk-write --run output/sheets/<run> [--sheet Campaign_Data]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

ROOT = Path(os.environ.get("ADREPORT_HOME") or Path.cwd())  # 작업 폴더
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]


def _service():
    token_path = Path(os.environ.get("TOKEN_PATH", ROOT / ".secrets" / "token.json"))
    if not token_path.exists():
        sys.exit(json.dumps({"ok": False, "error": "토큰 파일이 없습니다. ad-report google-login을 먼저 실행하세요."}, ensure_ascii=False))
    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            sys.exit(json.dumps({"ok": False, "error": "토큰이 만료되었습니다. 다시 로그인하세요."}, ensure_ascii=False))
    return build("sheets", "v4", credentials=creds, cache_discovery=False)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", required=True)
    ap.add_argument("--sheet", default="Campaign_Data")
    a = ap.parse_args()

    run = Path(a.run)
    steps = sorted(run.glob("step_*.json"))
    targets = []
    for p in steps:
        s = json.loads(p.read_text(encoding="utf-8"))
        if s["tool"] == "update_cells" and s["args"]["sheet"] == a.sheet:
            targets.append((p.name, s["args"]))
    if not targets:
        sys.exit(json.dumps({"ok": False, "error": f"{a.sheet} 대상 단계가 없습니다."}, ensure_ascii=False))

    svc = _service()
    done = []
    for name, args in targets:
        rng = f"'{args['sheet']}'!{args['range']}"
        res = svc.spreadsheets().values().update(
            spreadsheetId=args["spreadsheet_id"], range=rng,
            valueInputOption="USER_ENTERED", body={"values": args["data"]},
        ).execute()
        done.append({"step": name, "range": res.get("updatedRange"), "cells": res.get("updatedCells")})

    marker = run / f"bulk_{a.sheet}.json"
    marker.write_text(json.dumps({"sheet": a.sheet, "steps": done}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": True, "sheet": a.sheet, "steps": done}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
