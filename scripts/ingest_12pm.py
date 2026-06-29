#!/usr/bin/env python3
"""
Ingest a '12시에 만나요' YouTube episode → references/투자/{YYYYMMDD}_{slug}.md

대상 프로그램 (전용):
    '김어준의 겸손은힘들다 뉴스공장'의 코너 **12시에 만나요**
    (이광수 애널리스트 · 박시동 대표 · 권다영 앵커)
    — 이 코너 영상에만 적용한다. 범용 유튜브 ingest 가 아니다.

루트 (Method):
    1. yt-dlp 로 영상 메타데이터(title / upload_date / duration / id)를 읽는다.
    2. yt-dlp 로 한국어 자동자막(json3)을 받아 segment 를 순차 결합하고,
       자동자막 특유의 롤링 중복(직전 줄에 포함/동일)을 제거해 평문 transcript 로 만든다.
       (insane-search 의 미디어 경로와 동일하게 yt-dlp 를 쓴다.)
    3. transcript 는 `{YYYYMMDD}_{slug}.transcript.txt` 로 옆에 저장하고,
       .md 의 frontmatter `transcript:` 로 연결한다. (원본 보존)
    4. .md 는 frontmatter + **투자자 관점** 섹션 골격으로 출력한다:
         # 핵심 요약 / # 시황 스냅샷 /
         # 이광수의 핵심 의견  (★필수) / # 박시동의 핵심 의견 (★필수) /
         # 오늘의 이슈·테마 / # 언급 종목 (watchlist) /
         # 투자 아이디어·전략 / # 리스크·체크포인트(일정) /
         # 투자 용어 메모 / # 부록: 공지·사연
       분석 본문은 자막을 읽고 채우는 자리(placeholder)로 둔다 — 자동자막에는
       화자 라벨이 없어 '누가 한 말인지' 결정론적으로 분리할 수 없기 때문이다.

Usage:
    python scripts/ingest_12pm.py <youtube_url> [--slug 코스피급락] [--date 2026-06-26]

Examples:
    python scripts/ingest_12pm.py \
        https://www.youtube.com/live/Cv-Jy5x_3jk \
        --slug 코스피급락_애플메모리쇼크

Requirements:
    pip install -U yt-dlp        # ~/.local/bin 에 설치돼 PATH 에 없어도 자동 탐색
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse, parse_qs

REPO_ROOT = Path(__file__).resolve().parent.parent

PROGRAM = "12시에 만나요"
CHANNEL = "김어준의 겸손은힘들다 뉴스공장"
HOSTS = ["이광수", "박시동", "권다영"]

# 화자별 핵심 의견 대제목 — 이 두 개는 항상 출력한다(요구사항).
OPINION_HOSTS = ["이광수", "박시동"]


# ---------- yt-dlp 바이너리 탐색 -------------------------------------------


def _yt_dlp_bin() -> str:
    """PATH 또는 ~/.local/bin 에서 yt-dlp 를 찾는다."""
    found = shutil.which("yt-dlp")
    if found:
        return found
    local = Path.home() / ".local/bin/yt-dlp"
    if local.exists():
        return str(local)
    sys.exit("[ingest-12pm] yt-dlp 를 찾을 수 없습니다 → `pip install -U yt-dlp`")


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True)


# ---------- 메타데이터 / 자막 ----------------------------------------------


def fetch_meta(url: str) -> dict:
    yt = _yt_dlp_bin()
    sep = "|||"
    fmt = sep.join("%(" + k + ")s" for k in ("title", "upload_date", "duration_string", "id"))
    p = _run([yt, "--skip-download", "--no-warnings", "-O", fmt, url])
    line = (p.stdout or "").strip().splitlines()[0] if p.stdout.strip() else ""
    if not line:
        sys.exit(f"[ingest-12pm] 메타데이터를 못 읽었습니다:\n{p.stderr}")
    title, upload_date, duration, vid = (line.split(sep) + ["", "", "", ""])[:4]
    return {"title": title, "upload_date": upload_date, "duration": duration, "id": vid}


def fetch_transcript(url: str, lang: str = "ko") -> str:
    """한국어 자동자막을 받아 dedup 된 평문 transcript 로 반환."""
    yt = _yt_dlp_bin()
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "sub.%(ext)s")
        _run([yt, "--skip-download", "--no-warnings", "--write-auto-sub",
              "--sub-lang", lang, "--sub-format", "json3/vtt", "-o", out, url])
        files = sorted(Path(td).glob(f"sub.{lang}.*"))
        if not files:
            files = sorted(Path(td).glob("sub.*"))
        if not files:
            sys.exit("[ingest-12pm] 한국어 자막을 받지 못했습니다.")
        f = next((x for x in files if x.suffix == ".json3"), files[0])
        if f.suffix == ".json3":
            return _parse_json3(f)
        return _parse_vtt(f)


def _dedup(lines: list[str]) -> str:
    """롤링 자막 중복 제거: 직전 줄에 포함/동일하면 더 긴 쪽만 남긴다."""
    clean: list[str] = []
    for t in lines:
        if clean and (t == clean[-1] or t in clean[-1] or clean[-1] in t):
            if len(t) > len(clean[-1]):
                clean[-1] = t
            continue
        clean.append(t)
    return re.sub(r"\s+", " ", " ".join(clean)).strip()


def _parse_json3(path: Path) -> str:
    data = json.loads(path.read_text(encoding="utf-8"))
    lines = []
    for ev in data.get("events", []):
        segs = ev.get("segs")
        if not segs:
            continue
        text = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
        if text:
            lines.append(text)
    return _dedup(lines)


def _parse_vtt(path: Path) -> str:
    lines = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        s = ln.strip()
        if not s or "-->" in s or s.upper().startswith("WEBVTT") or s.isdigit():
            continue
        s = re.sub(r"<[^>]+>", "", s)  # inline timing 태그 제거
        if s:
            lines.append(s)
    return _dedup(lines)


# ---------- 파일명 / slug ---------------------------------------------------


def slugify(s: str) -> str:
    s = re.sub(r"^\[[^\]]*\]\s*", "", s)        # 맨 앞 [12시에 만나요] 제거
    s = re.split(r"[ㅣ|]\s*\d{4}년", s)[0]       # 'ㅣ2026년 …요일' 꼬리 제거
    s = re.sub(r"[\\/:*?\"<>|]", "", s)
    s = re.sub(r"\s+", "", s).strip()
    return s[:30] or "episode"


def _dated_filename(slug: str, date_str: str, ext: str) -> str:
    digits = re.sub(r"\D", "", date_str or "")
    return f"{digits}_{slug}.{ext}" if len(digits) == 8 else f"{slug}.{ext}"


# ---------- 렌더 ------------------------------------------------------------


def _yaml_str(v) -> str:
    s = str(v)
    if any(c in s for c in ":#[]{},&*?|>!%@`\"'"):
        return '"' + s.replace('"', '\\"') + '"'
    return s


def render_md(frontmatter: dict, *, transcript_name: str) -> str:
    out: list[str] = ["---"]
    for k, v in frontmatter.items():
        if isinstance(v, list):
            out.append(f"{k}: [{', '.join(_yaml_str(x) for x in v)}]")
        else:
            out.append(f"{k}: {_yaml_str(v)}")
    out.append("---")
    out.append("")
    out.append("> ⚠️ 출처는 YouTube 자동생성 한국어 자막이라 고유명사가 깨질 수 있어 교정 필요.")
    out.append(f"> 원본 자막 전문: `{transcript_name}`")
    out.append("")

    def section(title: str, hint: str):
        out.append(f"# {title}")
        out.append("")
        out.append(f"<!-- {hint} -->")
        out.append("")

    section("핵심 요약", "오늘 방송의 1~2줄 TL;DR (투자자가 가장 먼저 알아야 할 결론)")
    section("시황 스냅샷",
            "날짜·코스피/코스닥 등락·서킷브레이커/사이드카·수급(외국인·기관·연기금)·환율 등 팩트")

    # ★ 화자별 핵심 의견 — 항상 출력
    out.append("# 이광수의 핵심 의견")
    out.append("")
    out.append("<!-- 이광수(애널리스트)의 시황 해석·핵심 논리·강조 포인트 -->")
    out.append("")
    out.append("# 박시동의 핵심 의견")
    out.append("")
    out.append("<!-- 박시동(대표)의 관점·동의/반론·강조 포인트 -->")
    out.append("")

    section("오늘의 이슈 · 테마", "반도체/정책/클러스터 등 시장을 움직인 주요 이슈")
    section("언급 종목 (watchlist)",
            "| 종목 | 등락 | 코멘트 | 형식의 표 — 방송에서 거론된 종목과 이유")
    section("투자 아이디어 · 전략", "실행 관점: 매수/관망/방어주/대응법 — 투자자가 뭘 할지")
    section("리스크 · 체크포인트(일정)", "앞으로 봐야 할 일정/이벤트(실적·발표일)와 리스크 요인")
    section("투자 용어 메모", "방송에 나온 개념 쉬운 설명 (예: 서킷브레이커·사이드카·ROE·PBR)")
    section("부록: 공지 · 사연", "강연/이벤트 공지, 시청자 사연 등")

    return "\n".join(out).rstrip() + "\n"


# ---------- main ------------------------------------------------------------


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("url", help="'12시에 만나요' 유튜브 영상 URL")
    ap.add_argument("--slug", help="파일명 슬러그 (기본: 제목에서 추출)")
    ap.add_argument("--date", default="", help="frontmatter date (기본: 영상 업로드일)")
    ap.add_argument("--keywords", default="", help="쉼표 구분 키워드")
    ap.add_argument("--out-dir", default=None, help="저장 폴더 (기본: references/투자)")
    ap.add_argument("--print-only", action="store_true", help="파일 안 쓰고 .md 만 stdout 출력")
    args = ap.parse_args()

    print(f"[ingest-12pm] meta 읽는 중: {args.url}", file=sys.stderr)
    meta = fetch_meta(args.url)
    print(f"[ingest-12pm] 자막 받는 중 (ko)…", file=sys.stderr)
    transcript = fetch_transcript(args.url)
    print(f"[ingest-12pm] transcript {len(transcript)}자", file=sys.stderr)

    date = args.date or "-".join(
        (meta["upload_date"][:4], meta["upload_date"][4:6], meta["upload_date"][6:8])
    ) if meta["upload_date"] else ""
    slug = args.slug or slugify(meta["title"])
    transcript_name = _dated_filename(slug, date, "txt")

    frontmatter = {
        "category": "투자",
        "program": PROGRAM,
        "channel": CHANNEL,
        "hosts": HOSTS,
        "title": meta["title"],
        "date": date,
        "duration": meta["duration"],
        "video_id": meta["id"],
        "source_url": args.url,
        "transcript": transcript_name,
        "keywords": [k.strip() for k in args.keywords.split(",") if k.strip()],
    }

    md = render_md(frontmatter, transcript_name=transcript_name)

    if args.print_only:
        print(md)
        return

    out_dir = Path(args.out_dir) if args.out_dir else REPO_ROOT / "references" / "투자"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / transcript_name).write_text(transcript, encoding="utf-8")
    md_path = out_dir / _dated_filename(slug, date, "md")
    md_path.write_text(md, encoding="utf-8")
    print(f"[ingest-12pm] wrote {md_path}", file=sys.stderr)
    print(f"[ingest-12pm] wrote {out_dir / transcript_name}", file=sys.stderr)
    print("[ingest-12pm] 분석 섹션(<!-- -->)은 자막을 읽고 채우세요.", file=sys.stderr)


if __name__ == "__main__":
    main()
