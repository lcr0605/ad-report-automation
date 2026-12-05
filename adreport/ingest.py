"""CSV 읽기: 인코딩과 구분자 자동 감지."""
from __future__ import annotations

import csv
from collections import Counter
import hashlib
import io
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

ENCODINGS = ["utf-8-sig", "utf-8", "cp949", "euc-kr", "utf-16", "latin-1"]
DELIMITERS = [",", "\t", ";", "|"]


@dataclass
class RawFile:
    path: Path
    df: pd.DataFrame
    encoding: str
    delimiter: str
    sha256: str
    skipped_rows: int = 0
    notes: list[str] = field(default_factory=list)


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_encoding(raw: bytes) -> str:
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        return "utf-16"
    for enc in ENCODINGS:
        try:
            raw.decode(enc)
            return enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return "latin-1"


def detect_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:50])
    try:
        return csv.Sniffer().sniff(sample, delimiters="".join(DELIMITERS)).delimiter
    except csv.Error:
        # 첫 줄에서 가장 많이 등장하는 후보를 사용
        first = text.splitlines()[0] if text else ""
        return max(DELIMITERS, key=first.count)


def _find_header_row(lines: list[str], delimiter: str) -> int:
    """광고 플랫폼 내보내기 파일 상단의 제목/설명 줄을 건너뛴다.
    따옴표를 고려해 줄마다 필드 수를 세고, 가장 흔한 필드 수(데이터 행 기준)를 처음 갖는 줄을 헤더로 본다."""
    sample = [ln for ln in lines[:60]]
    counts = [len(r) if r else 0 for r in csv.reader(sample, delimiter=delimiter)] if sample else []
    if not counts:
        return 0
    multi = [c for c in counts if c > 1]
    if not multi:
        return 0
    modal = Counter(multi).most_common(1)[0][0]
    for i, c in enumerate(counts):
        if c == modal:
            return i
    return 0


def read_csv(path: str | Path) -> RawFile:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"파일이 없습니다: {path}")
    if path.suffix.lower() in (".xlsx", ".xls"):
        df = pd.read_excel(path, dtype=str)
        df, notes = _clean_frame(df)
        return RawFile(path, df, "xlsx", "", file_sha256(path), notes=notes)

    raw = path.read_bytes()
    if not raw.strip():
        raise ValueError("빈 파일입니다.")
    enc = detect_encoding(raw)
    text = raw.decode(enc)
    delim = detect_delimiter(text)
    lines = text.splitlines()
    header_row = _find_header_row(lines, delim)

    df = pd.read_csv(
        io.StringIO(text), sep=delim, dtype=str, skiprows=header_row,
        skipinitialspace=True, keep_default_na=False, na_values=["", "-", "--", "N/A", "n/a", "NA", "null", "NULL", "None"],
        on_bad_lines="warn", engine="python",
    )
    df, notes = _clean_frame(df)
    rf = RawFile(path, df, enc, delim, hashlib.sha256(raw).hexdigest(), skipped_rows=header_row, notes=notes)
    if header_row:
        rf.notes.append(f"상단 {header_row}줄(제목/설명)을 건너뛰고 {header_row + 1}번째 줄을 헤더로 사용했습니다.")
    return rf


def _clean_frame(df: pd.DataFrame) -> tuple[pd.DataFrame, list[str]]:
    notes: list[str] = []
    df.columns = [str(c).strip().strip('"').strip() for c in df.columns]
    # 이름 없는 빈 컬럼 제거
    df = df.loc[:, [not (c.startswith("Unnamed:") and df[c].isna().all()) for c in df.columns]]
    # 완전히 빈 행 제거
    df = df.dropna(how="all")
    # 플랫폼 내보내기 하단의 합계 행 제거 ("Total", "합계" 등으로 시작)
    if len(df.columns):
        first = df.iloc[:, 0].astype(str).str.strip().str.lower()
        is_total = first.str.match(r"^(total|totals|합계|총계|grand total)\b")
        if is_total.any():
            notes.append(f"합계 행 {int(is_total.sum())}개를 제외했습니다(이중 집계 방지).")
            df = df[~is_total]
    return df.reset_index(drop=True), notes
