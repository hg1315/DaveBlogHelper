"""
입력 폼 + 생성 처리 + 결과 렌더.

DESIGN.md §2 워크플로 그대로:
    GET  /         → 입력 폼
    POST /generate → 사진 전처리 → reference 로딩 → Claude 호출 → 결과 화면 + output/ 저장 (Q12)
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
from markupsafe import escape

from ..services.generator import (
    GenerationRequest,
    GenerationResult,
    GeneratorError,
    generate,
)
from ..services.image import prepare_photos
from ..services.reference import load_references

router = APIRouter()

TEMPLATES_DIR = Path(__file__).resolve().parents[1] / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

OUTPUT_DIR = Path(__file__).resolve().parents[2] / "output"

CATEGORIES = ("맛집", "여행", "제품")


@router.get("/", response_class=HTMLResponse)
def index(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        {"categories": CATEGORIES},
    )


@router.get("/healthz", response_class=HTMLResponse)
def healthz() -> HTMLResponse:
    return HTMLResponse("ok")


@router.post("/generate", response_class=HTMLResponse)
async def generate_handler(
    request: Request,
    category: str = Form(...),
    memo: str = Form(""),
    place_name: str = Form(""),
    main_keyword: str = Form(""),
    sub_keywords: str = Form(""),
    photos: list[UploadFile] = File(...),
) -> HTMLResponse:
    # 서브 키워드는 쉼표 구분 문자열 → 리스트
    sub_list = [s.strip() for s in sub_keywords.split(",") if s.strip()]

    def err(msg: str) -> HTMLResponse:
        return _render_error(
            request, msg, category, memo, place_name, main_keyword, sub_keywords,
        )

    raw_blobs = [await p.read() for p in photos if p.filename]
    if not raw_blobs:
        return err("사진을 최소 1장 업로드하세요.")

    if category not in CATEGORIES:
        return err("카테고리를 선택하세요.")

    try:
        prepared = prepare_photos(raw_blobs)
    except Exception as e:
        return err(f"사진 전처리 실패: {e}")

    refs = load_references(category)

    try:
        result = generate(
            GenerationRequest(
                category=category,
                memo=memo,
                place_name=place_name,
                main_keyword=main_keyword,
                sub_keywords=sub_list,
                photos=prepared,
            ),
            refs=refs,
        )
    except GeneratorError as e:
        return err(str(e))

    saved_path = _save_output(result, place_name or "untitled", category)

    return templates.TemplateResponse(
        request,
        "result.html",
        {
            "result": result,
            "photos": prepared,
            "category": category,
            "place_name": place_name,
            "saved_path": str(saved_path),
            "saved_relative": _try_relative(saved_path),
            "hashtag_line": " ".join(result.hashtags),
            "rendered_body": _render_body_html(result.body),
        },
    )


def _render_error(
    request: Request,
    message: str,
    category: str,
    memo: str,
    place_name: str,
    main_keyword: str = "",
    sub_keywords: str = "",
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            "categories": CATEGORIES,
            "error": message,
            "form_category": category,
            "form_memo": memo,
            "form_place_name": place_name,
            "form_main_keyword": main_keyword,
            "form_sub_keywords": sub_keywords,
        },
        status_code=400,
    )


_SLUG_UNSAFE = re.compile(r'[/\\:*?"<>|\x00-\x1f]')


def _slugify(text: str) -> str:
    text = text.strip().replace(" ", "_")
    text = _SLUG_UNSAFE.sub("", text)
    return text or "untitled"


def _save_output(result: GenerationResult, place: str, category: str) -> Path:
    """output/[YYYY-MM-DD]_[장소].md (DESIGN.md Q12)."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    slug = _slugify(place)
    path = OUTPUT_DIR / f"{today}_{slug}.md"
    counter = 2
    while path.exists():
        path = OUTPUT_DIR / f"{today}_{slug}_{counter}.md"
        counter += 1
    path.write_text(_format_output_md(result, category=category, place=place), encoding="utf-8")
    return path


def _format_output_md(result: GenerationResult, *, category: str, place: str) -> str:
    """저장 파일의 내용 구조. frontmatter + 4 섹션 + 사용 reference 메타."""
    lines: list[str] = []
    lines.append("---")
    lines.append(f"category: {category}")
    lines.append(f"place: {place or '(미지정)'}")
    lines.append(f"date: {date.today().isoformat()}")
    if result.main_keyword:
        lines.append(f"main_keyword: {result.main_keyword}")
        lines.append(f"sub_keywords: [{', '.join(result.sub_keywords)}]")
    lines.append(f"references_used: [{', '.join(result.references_used) or '(없음)'}]")
    lines.append(
        f"usage: input={result.usage_input_tokens}, "
        f"cache_read={result.usage_cache_read_tokens}, "
        f"cache_write={result.usage_cache_write_tokens}, "
        f"output={result.usage_output_tokens}"
    )
    lines.append("---\n")
    lines.append("# 본문\n")
    lines.append(result.body.rstrip())
    lines.append("\n\n# 제목 후보 (6)\n")
    for i, t in enumerate(result.titles, 1):
        lines.append(f"{i}. {t}")
    lines.append("\n# 해시태그 (20)\n")
    lines.append(" ".join(result.hashtags))
    lines.append("\n\n# 한 줄 총평 후보 (10)\n")
    for i, o in enumerate(result.oneliners, 1):
        lines.append(f"{i}. {o}")
    lines.append("")
    return "\n".join(lines)


def _try_relative(path: Path) -> str:
    """프로젝트 루트 기준 상대 경로 (UI 표시용)."""
    project_root = Path(__file__).resolve().parents[2]
    try:
        return str(path.relative_to(project_root))
    except ValueError:
        return str(path)


_PHOTO_MARKER_RE = re.compile(r"\[PHOTO:\d+\]")


def _render_body_html(body: str) -> str:
    """본문을 HTML 이스케이프한 뒤 [PHOTO:N] 마커만 하이라이트 <span> 으로 감싼다.

    먼저 이스케이프하므로 LLM 출력의 < > & " 는 안전하게 엔티티화되고, 마커 텍스트
    ([ ] : 숫자)는 그대로 남아 정규식으로 감쌀 수 있다. 결과는 템플릿에서 |safe 로 렌더하며,
    클립보드 복사는 별도의 data-raw(원문)를 쓰므로 하이라이트는 화면 표시에만 영향.
    """
    escaped = str(escape(body))
    return _PHOTO_MARKER_RE.sub(
        lambda m: f'<span class="marker">{m.group(0)}</span>', escaped
    )
