"""
Dave 블로그 포스트 생성 — Claude Code 헤드리스(`claude -p`) 백엔드.

DESIGN.md 관련 결정:
- Q3  Vision ON — 사진을 임시 JPEG 로 저장하고 Claude 가 Read 도구로 직접 본다
- Q5/Q9 Reference 카테고리별 최신 3편 동봉
- Q6  풀패키지 한 번에 (본문 + 제목 6 + 해시태그 20 + 총평 10)
- Q14 인증 = Claude 구독 (`claude` 로그인). 별도 API 키/과금 없이 구독 사용량으로 호출.

왜 API 가 아니라 `claude -p` 인가:
- anthropic SDK(API 키/OAuth)는 항상 per-token API 과금이다. Claude Pro/Max 구독을
  쓰는 유일한 지원 경로가 Claude Code 자체(`claude -p`)라서 이 경로로 호출한다.
- 트레이드오프: API 의 structured outputs(`output_config.format`) 같은 강제 스키마가
  없으므로, 프롬프트로 JSON 을 요구하고 응답에서 JSON 을 추출·검증한다.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from .image import PreparedPhoto
from .reference import Reference, build_reference_block

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"
SYSTEM_PROMPT_PATH = PROMPTS_ROOT / "system.md"

# `claude` 실행 파일. PATH 에서 찾되 DAVE_CLAUDE_BIN 으로 덮어쓸 수 있다.
CLAUDE_BIN = os.environ.get("DAVE_CLAUDE_BIN") or shutil.which("claude") or "claude"
# 빈 문자열이면 --model 을 넘기지 않고 Claude Code 의 기본 모델을 쓴다 (예: "sonnet").
DEFAULT_MODEL = os.environ.get("DAVE_MODEL", "").strip()
# 사진 읽기 + 풀패키지 생성은 시간이 걸릴 수 있어 넉넉히 (초).
CLAUDE_TIMEOUT = int(os.environ.get("DAVE_CLAUDE_TIMEOUT", "600"))


class GeneratorError(Exception):
    """생성 실패. 사용자에게 명확한 에러 메시지로 노출."""


@dataclass
class GenerationRequest:
    category: str               # "맛집" | "여행" | "제품"
    memo: str                   # 사용자 메모 (감정/판단)
    photos: list[PreparedPhoto] # 업로드 순서 그대로
    place_name: str = ""        # 선택 — 비우면 AI 가 메모/사진에서 추론
    main_keyword: str = ""      # 선택 — 비우면 AI 가 §5.1 로 자동 도출
    sub_keywords: list[str] = field(default_factory=list)  # 선택 — 서브 키워드


@dataclass
class GenerationResult:
    body: str
    titles: list[str]
    hashtags: list[str]
    oneliners: list[str]
    references_used: list[str]
    # usage (Claude Code envelope 의 usage. 구독이면 비용은 명목치).
    usage_input_tokens: int
    usage_output_tokens: int
    usage_cache_read_tokens: int
    usage_cache_write_tokens: int
    # 사용된 키워드 (사용자 지정 시 그대로, 미지정이면 빈 값 → AI 자동 도출).
    main_keyword: str = ""
    sub_keywords: list[str] = field(default_factory=list)


def _load_system_prompt() -> str:
    return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")


def _write_temp_photos(photos: list[PreparedPhoto]) -> tuple[Path, list[Path]]:
    """전처리된 사진(base64)을 임시 디렉터리에 `{index}.jpg` 로 풀어 쓰고 경로를 돌려준다.

    Claude Code 의 Read 도구가 이 파일들을 열어 Vision 으로 본다.
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="dave_photos_"))
    paths: list[Path] = []
    for ph in photos:
        p = tmpdir / f"{ph.index}.jpg"
        p.write_bytes(base64.b64decode(ph.base64_data))
        paths.append(p)
    return tmpdir, paths


def _build_prompt(
    *,
    system_prompt: str,
    reference_block: str,
    req: GenerationRequest,
    photo_paths: list[Path],
) -> str:
    """`claude -p` 에 넘길 단일 프롬프트.

    Claude Code 의 기본 시스템 프롬프트(코딩 에이전트)를 행동으로 덮어쓰기 위해
    역할/지침/레퍼런스/입력/출력형식을 모두 명시한다.
    """
    n = len(photo_paths)
    parts: list[str] = [
        "너는 네이버 블로그 글 작성기다. 아래 [작성 지침]과 [내 과거 글]을 그대로 따르고, "
        "[이번 입력]의 사진과 메모로 글을 써서 [출력] 형식의 JSON 한 덩어리만 출력하라. "
        "이건 코딩·파일수정 작업이 아니다. 도구는 사진을 보기 위한 Read 만 사용한다.",
        "",
        "==== [작성 지침] ====",
        system_prompt.strip(),
    ]
    if reference_block.strip():
        parts += ["", "==== [내 과거 글 — 톤 모사 대상] ====", reference_block.strip()]

    parts += [
        "",
        "==== [이번 입력] ====",
        f"카테고리: {req.category}",
        (
            f"상호명/제품명: {req.place_name.strip()}"
            if req.place_name.strip()
            else "상호명/제품명: (메모와 사진에서 추론)"
        ),
        "",
        "[메모]",
        req.memo.strip() or "(메모 없음 — 사진만 보고 작성)",
        "",
        f"[사진 {n}장] — 반드시 각 파일을 Read 도구로 열어 실제로 보고 묘사하라. "
        "본문의 [PHOTO:N] 마커 번호는 아래 업로드 순서와 정확히 일치해야 한다:",
    ]
    for i, p in enumerate(photo_paths, 1):
        parts.append(f"  - 사진 {i}: {p}")

    if req.main_keyword.strip():
        subs = ", ".join(s.strip() for s in req.sub_keywords if s.strip()) or "(없음)"
        parts += [
            "",
            "==== [키워드 지정 — 자동 도출하지 말고 이걸 그대로 사용] ====",
            f"주요 키워드: {req.main_keyword.strip()}",
            f"서브 키워드: {subs}",
            "규칙(작성 지침 §5.2): 주요 키워드는 본문에 최소 5회 자연스럽게 넣어라 "
            "(제목 6개 중 다수 + 인트로 1회 + 후기 본문 중심 + 정리 1회). "
            "서브 키워드는 각각 2~3회. 해시태그 20개에도 이 키워드들을 반영하라. "
            "억지 반복은 피하되 밀도는 반드시 지켜라.",
        ]

    parts += [
        "",
        "==== [출력] ====",
        "오직 JSON 객체 하나만 출력하라. 마크다운/코드펜스/설명/사고과정 텍스트 금지. "
        "곧바로 { 로 시작해 } 로 끝나야 한다. 필드:",
        '  - "body": 문자열. 인트로 + (가게정보?) + 후기 + 정리 + 한 줄 총평 + '
        "마지막 줄 해시태그 20개. [PHOTO:N] 마커 포함, 줄바꿈은 \\n.",
        '  - "titles": 정확히 6개 문자열 배열',
        '  - "hashtags": 정확히 20개 문자열 배열 (각 항목 # 로 시작)',
        '  - "oneliners": 정확히 10개 문자열 배열',
    ]
    return "\n".join(parts)


def _run_claude(prompt: str, *, cwd: Path) -> dict:
    """`claude -p --output-format json` 을 실행하고 envelope(dict)를 돌려준다."""
    cmd = [CLAUDE_BIN, "-p", prompt, "--output-format", "json", "--allowedTools", "Read"]
    if DEFAULT_MODEL:
        cmd += ["--model", DEFAULT_MODEL]

    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT,
            cwd=str(cwd),
        )
    except FileNotFoundError as e:
        raise GeneratorError(
            f"`{CLAUDE_BIN}` 실행 파일을 찾을 수 없습니다. Claude Code 가 설치돼 있고 "
            "PATH 에 있는지(또는 DAVE_CLAUDE_BIN 으로 경로 지정) 확인하세요."
        ) from e
    except subprocess.TimeoutExpired as e:
        raise GeneratorError(
            f"claude 호출이 {CLAUDE_TIMEOUT}초 안에 끝나지 않았습니다 "
            "(DAVE_CLAUDE_TIMEOUT 으로 조정 가능)."
        ) from e

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-600:]
        raise GeneratorError(
            f"claude 실행 실패 (exit {proc.returncode}). "
            f"Claude Code 로그인 상태를 확인하세요. {tail}"
        )

    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as e:
        raise GeneratorError(
            f"claude 출력(JSON envelope) 파싱 실패: {e}. 원문 일부: {proc.stdout[:300]!r}"
        ) from e


def _extract_json_object(text: str) -> dict:
    """모델 응답 텍스트에서 JSON 객체 하나를 뽑아 파싱한다 (코드펜스/주변 텍스트 허용)."""
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\n?", "", s)
        s = re.sub(r"\n?```\s*$", "", s).strip()
    start = s.find("{")
    end = s.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise GeneratorError(f"응답에서 JSON 객체를 찾지 못했습니다. 원문 일부: {text[:300]!r}")
    candidate = s[start : end + 1]
    try:
        return json.loads(candidate)
    except json.JSONDecodeError as e:
        raise GeneratorError(
            f"JSON 파싱 실패: {e}. 원문 일부: {candidate[:300]!r}"
        ) from e


def generate(req: GenerationRequest, refs: list[Reference]) -> GenerationResult:
    """`claude -p` 호출 → envelope 파싱 → 블로그 JSON 추출 → 검증 → GenerationResult.

    실패 시 GeneratorError 발생 (FastAPI 핸들러가 사용자에게 노출).
    """
    if not req.photos:
        raise GeneratorError("사진이 최소 1장 필요합니다.")
    if not req.memo.strip() and not req.place_name.strip():
        raise GeneratorError("메모 또는 상호명 중 최소 하나는 입력해야 합니다.")

    system_prompt = _load_system_prompt()
    reference_block = build_reference_block(refs)

    tmpdir, photo_paths = _write_temp_photos(req.photos)
    try:
        prompt = _build_prompt(
            system_prompt=system_prompt,
            reference_block=reference_block,
            req=req,
            photo_paths=photo_paths,
        )
        envelope = _run_claude(prompt, cwd=tmpdir)

        if envelope.get("is_error") or envelope.get("subtype") != "success":
            detail = str(envelope.get("result") or envelope.get("subtype") or "")[:300]
            raise GeneratorError(f"claude 응답 오류: {detail}")

        result_text = envelope.get("result") or ""
        if not result_text.strip():
            raise GeneratorError("claude 응답이 비어 있습니다.")

        data = _extract_json_object(result_text)
        _validate_output(data, expected_photo_count=len(req.photos))

        usage = envelope.get("usage") or {}
        return GenerationResult(
            body=data["body"],
            titles=data["titles"],
            hashtags=data["hashtags"],
            oneliners=data["oneliners"],
            references_used=[r.path.name for r in refs],
            usage_input_tokens=int(usage.get("input_tokens") or 0),
            usage_output_tokens=int(usage.get("output_tokens") or 0),
            usage_cache_read_tokens=int(usage.get("cache_read_input_tokens") or 0),
            usage_cache_write_tokens=int(usage.get("cache_creation_input_tokens") or 0),
            main_keyword=req.main_keyword.strip(),
            sub_keywords=[s.strip() for s in req.sub_keywords if s.strip()],
        )
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


_PHOTO_MARKER_RE = re.compile(r"\[PHOTO:(\d+)\]")


def _validate_output(data: dict, *, expected_photo_count: int) -> None:
    """모델이 약속한 개수 + 사진 마커 일관성을 지켰는지 검사."""
    if not isinstance(data.get("body"), str) or not data["body"].strip():
        raise GeneratorError("body 가 비어있거나 문자열이 아님")

    for key, expected_len in (("titles", 6), ("hashtags", 20), ("oneliners", 10)):
        val = data.get(key)
        if not isinstance(val, list):
            raise GeneratorError(f"{key} 가 배열이 아님")
        if len(val) != expected_len:
            raise GeneratorError(
                f"{key} 개수 불일치: {expected_len}개 필요, 실제 {len(val)}개"
            )
        if not all(isinstance(x, str) and x.strip() for x in val):
            raise GeneratorError(f"{key} 안에 빈 항목 또는 비-문자열이 있음")

    markers = _PHOTO_MARKER_RE.findall(data["body"])
    marker_nums = sorted({int(m) for m in markers})
    expected_nums = list(range(1, expected_photo_count + 1))
    if marker_nums != expected_nums:
        raise GeneratorError(
            f"사진 마커 불일치: 본문 {marker_nums}, 입력 1~{expected_photo_count}. "
            "모든 사진이 [PHOTO:N] 마커로 본문에 한 번 이상 등장해야 합니다."
        )
