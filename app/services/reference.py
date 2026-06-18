"""
사용자 본인 과거 글(reference) 로더.

references/{category}/*.md 에서 frontmatter 가 있는 .md 파일을 모두 읽고,
frontmatter `date` 기준 최신순으로 정렬한 뒤 상위 3편을 골라 LLM 프롬프트에
붙일 형태로 직렬화한다. (DESIGN.md Q5, Q9)

frontmatter 포맷:
    ---
    category: 맛집
    title: ...
    place: ...
    location: ...
    date: 2026-04-19
    keywords: [..., ...]
    source_url: ...
    ---

가용한 글이 3편보다 적으면 있는 만큼만 사용한다 (0편이면 빈 문자열).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date as Date
from pathlib import Path
from typing import Optional

import yaml

REFERENCES_ROOT = Path(__file__).resolve().parents[2] / "references"
MAX_REFERENCES = 3


@dataclass
class Reference:
    path: Path
    category: str
    title: str
    place: str
    location: str
    date: Optional[Date]
    body: str

    def to_prompt_block(self, index: int) -> str:
        """LLM 프롬프트에 붙일 한 덩어리 텍스트."""
        meta_line = f"({self.location} · {self.date})" if self.date else f"({self.location})"
        return (
            f"### Reference {index}: {self.place} {meta_line}\n\n"
            f"{self.body.strip()}\n"
        )


def _parse_frontmatter(text: str) -> tuple[dict, str]:
    """frontmatter + 본문 분리. frontmatter 없으면 ({}, text)."""
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    raw = text[3:end].strip()
    body = text[end + 4:].lstrip("\n")
    try:
        meta = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        meta = {}
    return meta, body


def _load_one(path: Path) -> Optional[Reference]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return None
    meta, body = _parse_frontmatter(raw)
    if not meta:
        return None
    date_val = meta.get("date")
    parsed_date: Optional[Date]
    if isinstance(date_val, Date):
        parsed_date = date_val
    elif isinstance(date_val, str):
        try:
            parsed_date = Date.fromisoformat(date_val)
        except ValueError:
            parsed_date = None
    else:
        parsed_date = None
    return Reference(
        path=path,
        category=str(meta.get("category", "")),
        title=str(meta.get("title", "")),
        place=str(meta.get("place", path.stem)),
        location=str(meta.get("location", "")),
        date=parsed_date,
        body=body,
    )


def load_references(category: str, limit: int = MAX_REFERENCES) -> list[Reference]:
    """카테고리 폴더에서 frontmatter 가 있는 .md 들을 읽고 date 최신순 상위 N편."""
    folder = REFERENCES_ROOT / category
    if not folder.is_dir():
        return []
    refs: list[Reference] = []
    for path in folder.glob("*.md"):
        ref = _load_one(path)
        if ref is not None:
            refs.append(ref)
    # date 없는 건 가장 뒤로
    refs.sort(key=lambda r: (r.date is None, r.date or Date.min), reverse=True)
    # date 없는 게 섞이면 위 정렬이 뒤집히므로 다시 한번 안전하게 처리:
    refs.sort(key=lambda r: r.date or Date.min, reverse=True)
    return refs[:limit]


def build_reference_block(refs: list[Reference]) -> str:
    """선택된 reference 들을 하나의 텍스트 블록으로 직렬화."""
    if not refs:
        return ""
    parts = [
        "다음은 너(Dave)의 과거 블로그 글 샘플이다. **톤·문장 호흡·이모지 빈도·",
        "인용 블록 활용 방식**을 그대로 모사하라. 단, 사실관계는 베끼지 마라 — ",
        "이번 글의 사실은 이번 입력(사진+메모)이 절대 우선이다.\n",
    ]
    parts.append("\n---\n")
    for i, ref in enumerate(refs, start=1):
        parts.append(ref.to_prompt_block(i))
        parts.append("\n---\n")
    return "".join(parts)
