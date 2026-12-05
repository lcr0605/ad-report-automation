"""로컬 파일(HTML 리포트 등)을 디스코드 채널에 첨부해 보낸다.

디스코드 MCP의 첨부는 파일을 base64 텍스트로 받아야 해서, 모델이 수만 글자를 옮겨 적다
파일이 깨질 위험이 있다. 그래서 파일 첨부만 이 스크립트가 원본 바이트를 그대로 올린다.
토큰은 MCP 서버와 같은 .secrets/discord_token.txt를 쓰며 내용을 출력하지 않는다.

사용법:
  ad-report discord-send --file <경로> [--channel <ID>] [--message "본문"]
  --channel을 생략하면 `ad-report config discord_channel_id` 값을 쓴다.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # 코드 위치
ROOT = Path(os.environ.get("ADREPORT_HOME") or Path.cwd())  # 작업 폴더


def _fail(msg: str) -> None:
    sys.exit(json.dumps({"ok": False, "error": msg}, ensure_ascii=False))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", required=True)
    ap.add_argument("--channel")
    ap.add_argument("--message", default="")
    a = ap.parse_args()

    path = Path(a.file)
    if not path.is_file():
        _fail(f"파일이 없습니다: {path}")

    channel = a.channel
    if not channel:
        from adreport import store
        channel = store.get_setting(store.connect(), "discord_channel_id")
    if not channel:
        _fail("채널 ID가 없습니다. `ad-report config discord_channel_id <ID>`로 저장하세요.")

    token_file = ROOT / ".secrets" / "discord_token.txt"
    token = token_file.read_text().strip() if token_file.exists() else ""
    if not token:
        _fail("토큰 파일이 없습니다: .secrets/discord_token.txt")

    data = path.read_bytes()
    boundary = uuid.uuid4().hex
    payload = json.dumps({"content": a.message, "attachments": [{"id": 0, "filename": path.name}]})
    body = b"".join([
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"payload_json\"\r\n"
        f"Content-Type: application/json\r\n\r\n{payload}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"files[0]\"; filename=\"{path.name}\"\r\n"
        f"Content-Type: application/octet-stream\r\n\r\n".encode(),
        data, f"\r\n--{boundary}--\r\n".encode(),
    ])
    req = urllib.request.Request(
        f"https://discord.com/api/v10/channels/{channel}/messages", data=body, method="POST",
        headers={"Authorization": f"Bot {token}", "Content-Type": f"multipart/form-data; boundary={boundary}",
                 "User-Agent": "ad-report-automation (local, 1.0)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = json.load(r)
    except urllib.error.HTTPError as e:
        _fail(f"디스코드 오류 {e.code}: {e.read().decode(errors='replace')[:300]}")

    att = (res.get("attachments") or [{}])[0]
    print(json.dumps({"ok": True, "message_id": res.get("id"), "channel_id": channel,
                      "file": path.name, "local_bytes": len(data), "uploaded_bytes": att.get("size")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
