# 광고 리포트 자동화 (개발용 안내)

광고 성과 분석 자동화 Claude Code 플러그인. 사용자 흐름은 `skills/ad-report/SKILL.md`에 정의되어 있다.
"마케팅 분석 시작하자" 같은 광고 분석 요청은 그 스킬을 따른다.

- 실행: `bin/ad-report <command>` (가상환경은 `~/.ad-report/`에 자동 생성). 작업 폴더는 현재 폴더 또는 `ADREPORT_HOME`.
- 개발 venv: `python3.11 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`
- MCP용 의존성은 `requirements-mcp.txt` (mcp<2 고정. mcp-google-sheets가 FastMCP v1 API를 사용).
- 수치는 반드시 CLI 결과를 인용한다. 직접 계산하지 않는다.
- 테스트: `.venv/bin/python -m pytest`. 계산 로직을 바꾸면 테스트도 함께 고친다.
- `.secrets/`(Google OAuth, 디스코드 토큰)는 읽거나 출력하지 않는다.
