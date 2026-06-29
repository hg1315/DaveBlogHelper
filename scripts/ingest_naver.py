#!/usr/bin/env python3
"""
Ingest a Naver blog post → references/{category}/{YYYYMMDD}_{slug}.md

루트 (Method):
    1. URL을 모바일 도메인(m.blog.naver.com)으로 변환. 데스크탑 페이지는
       본문이 iframe + JS로 로드되어 정적 HTML에 본문이 없지만,
       모바일 페이지는 정적 HTML에 본문 component가 모두 들어있음.
    2. fetch: insane-search 엔진(curl_cffi TLS 위장 + Playwright 폴백)을 1순위로
       시도해 차단을 우회하고, 미설치/실패 시 requests + 모바일 UA 로 폴백.
       인증/쿠키 불필요.
    3. BeautifulSoup으로 div.se-main-container 안의 Smart Editor component
       (se-text / se-quotation / se-image / se-imageGroup / se-imageStrip /
       se-horizontalLine / se-placesMap / se-sticker / se-video 등) 을 순차 추출.
    4. Dave 글 구조의 marker 텍스트로 섹션 자동 분할:
         - "안녕하세요! Dave입니다" → 인트로 시작
         - "바로 ... 입니다" → 인트로 끝
         - "N가지로 후기를 설명해 드리겠습니다" → 후기 시작
         - 마지막 single-line quote → 한 줄 총평
         - 그 직전 text component → 정리
    5. .md 파일은 frontmatter + 4섹션(# 인트로 / # 후기 / # 정리 / # 한 줄 총평)
       + 해시태그 라인으로 출력. 사진/지도/스티커는 placeholder로 표시.

Usage:
    python scripts/ingest_naver.py <url> --category 맛집 [--slug 다람강동본점]

Examples:
    python scripts/ingest_naver.py \
        https://blog.naver.com/idave0609/224257703959 \
        --category 맛집 --slug 다람강동본점 --date 2026-04-19

Requirements:
    pip install requests beautifulsoup4 lxml
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import requests
from bs4 import BeautifulSoup, Tag

MOBILE_UA = (
    "Mozilla/5.0 (Linux; Android 13; SM-G998N) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/130.0.0.0 Mobile Safari/537.36"
)

REPO_ROOT = Path(__file__).resolve().parent.parent


# ---------- URL handling ----------------------------------------------------


def to_mobile_url(url: str) -> str:
    """Normalize any Naver blog URL form to m.blog.naver.com/{blogId}/{logNo}."""
    p = urlparse(url)
    if "PostView.naver" in p.path:
        q = parse_qs(p.query)
        blog_id = q.get("blogId", [None])[0]
        log_no = q.get("logNo", [None])[0]
        if blog_id and log_no:
            return f"https://m.blog.naver.com/{blog_id}/{log_no}"
    if p.netloc == "blog.naver.com":
        return url.replace("://blog.naver.com", "://m.blog.naver.com", 1)
    return url


# ---------- Fetch -----------------------------------------------------------
#
# 1순위는 insane-search 엔진(curl_cffi TLS 위장 + Playwright 폴백)으로 WAF/봇 차단을
# 우회한다. 엔진이 설치돼 있지 않거나(플러그인 미설치) 빈/실패 응답이면 기존 requests
# 경로로 자동 폴백한다 — 모바일 네이버는 보통 정적 HTML이라 requests 만으로도 동작한다.


def _find_insane_search_dir() -> Path | None:
    """플러그인 캐시에서 insane-search 엔진의 import 경로를 동적으로 찾는다.

    버전 디렉터리(0.9.0 등)를 하드코딩하지 않기 위해 glob 으로 탐색하고,
    여러 버전이 있으면 최신(정렬상 마지막)을 고른다. `engine` 패키지의 부모
    디렉터리(= skills/insane-search)를 반환해 sys.path 에 넣을 수 있게 한다.
    """
    home = Path.home()
    roots = [home / ".claude/plugins/cache", home / ".claude/plugins"]
    engines: list[Path] = []
    for root in roots:
        if root.is_dir():
            engines += root.glob("*/insane-search/*/skills/insane-search/engine")
    skill_dirs = sorted({e.parent for e in engines if e.is_dir()})
    return skill_dirs[-1] if skill_dirs else None


def _fetch_via_insane_search(url: str) -> str | None:
    skill_dir = _find_insane_search_dir()
    if skill_dir is None:
        return None
    if str(skill_dir) not in sys.path:
        sys.path.insert(0, str(skill_dir))
    try:
        from engine import fetch as _engine_fetch  # type: ignore
        res = _engine_fetch(url)
    except Exception as e:  # 엔진 미동작 시 폴백 (의존성 누락 등)
        print(f"[ingest] insane-search 엔진 사용 불가 → requests 폴백 ({e})", file=sys.stderr)
        return None
    if getattr(res, "ok", False) and getattr(res, "content", ""):
        print(f"[ingest] fetch 경로: insane-search ({res.verdict})", file=sys.stderr)
        return res.content
    return None


def _fetch_via_requests(url: str) -> str:
    r = requests.get(url, headers={"User-Agent": MOBILE_UA}, timeout=20)
    r.raise_for_status()
    r.encoding = "utf-8"
    print("[ingest] fetch 경로: requests", file=sys.stderr)
    return r.text


def fetch_html(url: str) -> str:
    return _fetch_via_insane_search(url) or _fetch_via_requests(url)


# ---------- Component extraction --------------------------------------------


@dataclass
class Node:
    kind: str        # text | quote | image | image_group | hr | sticker | map | video | unknown
    text: str = ""   # full text (newlines preserved for quote/text)
    caption: str = ""


def extract_nodes(html: str) -> tuple[list[Node], dict]:
    soup = BeautifulSoup(html, "lxml")
    main = soup.find("div", class_=re.compile(r"\bse-main-container\b"))
    if not main:
        raise RuntimeError("se-main-container not found — Naver layout changed?")

    # Metadata from <meta>
    meta = {
        "title": _meta(soup, "og:title"),
        "description": _meta(soup, "og:description"),
    }

    nodes: list[Node] = []
    for comp in _top_components(main):
        node = _component_to_node(comp)
        if node is not None:
            nodes.append(node)
    return nodes, meta


def _meta(soup: BeautifulSoup, prop: str) -> str:
    tag = soup.find("meta", property=prop)
    return tag["content"].strip() if tag and tag.has_attr("content") else ""


def _top_components(main: Tag):
    """Yield top-level se-component divs (not nested inside another component)."""
    for c in main.find_all("div", class_=re.compile(r"\bse-component\b"), recursive=True):
        parent = c.parent
        nested = False
        while parent is not None and parent is not main:
            if isinstance(parent, Tag):
                cls = parent.get("class") or []
                if any("se-component" in x for x in cls):
                    nested = True
                    break
            parent = parent.parent
        if not nested:
            yield c


def _kind_of(comp: Tag) -> str:
    for cls in comp.get("class", []):
        if cls.startswith("se-") and cls != "se-component" and cls != "se-l":
            return cls
    return "unknown"


def _component_to_node(comp: Tag) -> Node | None:
    kind = _kind_of(comp)
    if kind == "se-text":
        # Join paragraphs; empty paragraphs become blank lines (preserves rhythm)
        lines = []
        for p in comp.find_all("p", class_=re.compile(r"se-text-paragraph")):
            t = p.get_text("").replace("​", "").rstrip()
            lines.append(t)
        text = "\n".join(lines).strip("\n")
        if not text:
            return None
        return Node("text", text=text)

    if kind == "se-quotation":
        # 주의: `<blockquote>` + 내부 `<p>` 를 둘 다 가져오면 외부가 전체 텍스트를
        # 한 줄로 합쳐 반환해 중복이 생긴다. paragraph 만 잡아야 한다.
        lines = []
        for p in comp.find_all("p", class_=re.compile(r"se-text-paragraph")):
            t = p.get_text("").replace("​", "").rstrip()
            if t.strip():
                lines.append(t)
        text = "\n".join(lines).strip("\n")
        if not text:
            return None
        return Node("quote", text=text)

    if kind in ("se-image", "se-image2"):
        cap = _caption(comp)
        return Node("image", caption=cap)

    if kind in ("se-imageGroup", "se-imageStrip"):
        cap = _caption(comp)
        count = len(comp.find_all("img"))
        return Node("image_group", caption=cap or f"{count}장 묶음")

    if kind == "se-horizontalLine":
        return Node("hr")

    if kind == "se-sticker":
        return Node("sticker")

    if kind in ("se-placesMap", "se-map"):
        return Node("map")

    if kind == "se-video":
        return Node("video")

    return None  # se-oglink etc. silently dropped


def _caption(comp: Tag) -> str:
    cap = comp.find(class_=re.compile(r"se-caption|se-imageStrip-caption|se-image-caption"))
    if cap:
        return cap.get_text(" ", strip=True).replace("​", "").strip()
    return ""


# ---------- Section detection -----------------------------------------------


@dataclass
class Sections:
    intro: list[Node]
    middle: list[Node]      # 가게 정보 등 인트로~후기 사이
    review: list[Node]
    summary: list[Node]     # 정리
    oneline: str            # 한 줄 총평 (quote text)
    hashtags: str
    raw_trailing: list[Node]


INTRO_START_RE = re.compile(r"안녕하세요!\s*Dave입니다")
INTRO_END_RE = re.compile(r"바로\s+.+입니다\.?\s*$", re.MULTILINE)
REVIEW_START_RE = re.compile(r"\d+가지로 후기를 설명해 드리겠습니다")


def split_sections(nodes: list[Node]) -> Sections:
    n = len(nodes)

    # Intro range
    intro_start = next(
        (i for i, x in enumerate(nodes) if x.kind == "text" and INTRO_START_RE.search(x.text)),
        None,
    )
    intro_end = next(
        (i for i, x in enumerate(nodes)
         if i >= (intro_start or 0)
         and x.kind == "text"
         and INTRO_END_RE.search(x.text)),
        intro_start,
    )

    # Review start
    review_start = next(
        (i for i, x in enumerate(nodes) if x.kind == "text" and REVIEW_START_RE.search(x.text)),
        None,
    )

    # One-line summary: last single-line quote
    oneline_idx = None
    for i in range(n - 1, -1, -1):
        if nodes[i].kind == "quote" and "\n" not in nodes[i].text and nodes[i].text.strip():
            oneline_idx = i
            break

    # Hashtag line: last text starting with #
    hashtag_idx = None
    for i in range(n - 1, -1, -1):
        if nodes[i].kind == "text" and nodes[i].text.lstrip().startswith("#"):
            hashtag_idx = i
            break

    # Summary: text component immediately preceding the one-line quote (skipping HR/sticker/image)
    summary_idx = None
    if oneline_idx is not None:
        for i in range(oneline_idx - 1, -1, -1):
            if nodes[i].kind == "text":
                summary_idx = i
                break

    intro = nodes[intro_start: intro_end + 1] if intro_start is not None else []
    middle = nodes[intro_end + 1: review_start] if (intro_end is not None and review_start is not None) else []
    review = nodes[review_start: summary_idx] if (review_start is not None and summary_idx is not None) else []
    summary = [nodes[summary_idx]] if summary_idx is not None else []
    oneline = nodes[oneline_idx].text.strip() if oneline_idx is not None else ""
    hashtags = nodes[hashtag_idx].text.strip() if hashtag_idx is not None else ""

    trailing = []
    if oneline_idx is not None:
        for i in range(oneline_idx + 1, n):
            if i == hashtag_idx:
                continue
            trailing.append(nodes[i])

    return Sections(intro, middle, review, summary, oneline, hashtags, trailing)


# ---------- Render ----------------------------------------------------------


def render_md(sections: Sections, *, frontmatter: dict) -> str:
    out: list[str] = []

    # Frontmatter
    out.append("---")
    for k, v in frontmatter.items():
        if isinstance(v, list):
            inner = ", ".join(_yaml_str(x) for x in v)
            out.append(f"{k}: [{inner}]")
        else:
            out.append(f"{k}: {_yaml_str(v)}")
    out.append("---")
    out.append("")

    out.append("# 인트로")
    out.append("")
    out.extend(_render_nodes(sections.intro))
    out.append("")

    if sections.middle:
        out.append("# 가게 정보")
        out.append("")
        out.extend(_render_nodes(sections.middle))
        out.append("")

    out.append("# 후기")
    out.append("")
    out.extend(_render_nodes(sections.review))
    out.append("")

    if sections.summary:
        out.append("# 정리")
        out.append("")
        out.extend(_render_nodes(sections.summary))
        out.append("")

    if sections.oneline:
        out.append("# 한 줄 총평")
        out.append("")
        out.append(f"> {sections.oneline}")
        out.append("")

    if sections.hashtags:
        out.append("# 해시태그")
        out.append("")
        out.append(sections.hashtags)
        out.append("")

    return "\n".join(out).rstrip() + "\n"


def _render_nodes(nodes: list[Node]) -> list[str]:
    out: list[str] = []
    for n in nodes:
        if n.kind == "text":
            out.append(n.text)
            out.append("")
        elif n.kind == "quote":
            for line in n.text.splitlines():
                out.append(f"> {line}".rstrip())
            out.append("")
        elif n.kind == "image":
            out.append(f"[사진]{' — ' + n.caption if n.caption else ''}")
            out.append("")
        elif n.kind == "image_group":
            out.append(f"[사진 묶음]{' — ' + n.caption if n.caption else ''}")
            out.append("")
        elif n.kind == "hr":
            out.append("---")
            out.append("")
        elif n.kind == "sticker":
            out.append("[스티커]")
            out.append("")
        elif n.kind == "map":
            out.append("[지도]")
            out.append("")
        elif n.kind == "video":
            out.append("[동영상]")
            out.append("")
    return out


def _yaml_str(v) -> str:
    s = str(v)
    if any(c in s for c in ":#[]{},&*?|>!%@`\"'"):
        return '"' + s.replace('"', '\\"') + '"'
    return s


# ---------- Main ------------------------------------------------------------


def slugify(s: str) -> str:
    s = re.sub(r"[\\/:*?\"<>|]", "", s)
    s = re.sub(r"\s+", "", s)
    return s.strip()


def _dated_filename(slug: str, date_str: str) -> str:
    """파일명 규칙 `YYYYMMDD_슬러그.md` (DESIGN §6.2).

    date 가 비었거나 YYYY-MM-DD 형식이 아니면 날짜 prefix 없이 저장하고 경고한다.
    """
    digits = re.sub(r"\D", "", date_str or "")
    if len(digits) == 8:
        return f"{digits}_{slug}.md"
    print(
        f"[ingest] 경고: --date 가 YYYY-MM-DD 형식이 아니라 날짜 prefix 없이 저장합니다: {slug}.md",
        file=sys.stderr,
    )
    return f"{slug}.md"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("url", help="네이버 블로그 글 URL (데스크탑/모바일 어느 쪽이든)")
    ap.add_argument("--category", required=True, choices=["맛집", "여행", "제품"])
    ap.add_argument("--slug", help="파일명 (기본: 글 제목에서 추출)")
    ap.add_argument("--place", help="frontmatter의 place 값")
    ap.add_argument("--location", default="", help="frontmatter의 location 값")
    ap.add_argument("--date", default="", help="frontmatter의 date (YYYY-MM-DD)")
    ap.add_argument("--keywords", default="", help="쉼표 구분 키워드")
    ap.add_argument("--out-dir", default=None, help="저장 디렉터리 (기본: references/{category})")
    ap.add_argument("--print-only", action="store_true", help="파일에 쓰지 않고 stdout 출력")
    args = ap.parse_args()

    url = to_mobile_url(args.url)
    print(f"[ingest] fetching {url}", file=sys.stderr)
    html = fetch_html(url)
    nodes, meta = extract_nodes(html)
    print(f"[ingest] {len(nodes)} components extracted", file=sys.stderr)

    sections = split_sections(nodes)

    title = meta.get("title", "").strip()
    slug = args.slug or slugify(args.place or title.split()[-1])

    frontmatter = {
        "category": args.category,
        "title": title,
        "place": args.place or slug,
        "location": args.location,
        "date": args.date,
        "keywords": [k.strip() for k in args.keywords.split(",") if k.strip()],
        "source_url": url,
    }

    md = render_md(sections, frontmatter=frontmatter)

    if args.print_only:
        print(md)
        return

    out_dir = Path(args.out_dir) if args.out_dir else REPO_ROOT / "references" / args.category
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / _dated_filename(slug, args.date)
    out_path.write_text(md, encoding="utf-8")
    print(f"[ingest] wrote {out_path}", file=sys.stderr)


if __name__ == "__main__":
    main()
