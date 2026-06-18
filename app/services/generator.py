"""
Claude API 호출 + Dave 블로그 포스트 생성.

DESIGN.md 관련 결정:
- Q3  Vision ON
- Q5/Q9 Reference 카테고리별 최신 3편 동봉
- Q6  풀패키지 한 번에 (본문 + 제목 6 + 해시태그 20 + 총평 10)
- Q10 model = claude-sonnet-4-6
- Q15 max_retries = 1
- Q17 prompt caching = 시스템 프롬프트 + reference 블록에 cache_control

캐시 전략:
- breakpoint 1: 시스템 프롬프트 끝 (모든 호출에서 공유)
- breakpoint 2: reference 블록 끝 (같은 카테고리 호출에서 공유)
- 그 뒤의 photos + memo는 호출마다 달라지는 tail
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import anthropic

from .image import PreparedPhoto
from .reference import Reference, build_reference_block

PROMPTS_ROOT = Path(__file__).resolve().parents[2] / "prompts"
SYSTEM_PROMPT_PATH = PROMPTS_ROOT / "system.md"

DEFAULT_MODEL = os.environ.get("DAVE_MODEL", "claude-sonnet-4-6")
# 풀패키지(본문 + 제목 6 + 해시태그 20 + 총평 10) + adaptive thinking 은 출력이
# 길어 16K 로는 잘릴 수 있다. 스트리밍으로 호출해 넉넉히 잡는다 (Sonnet 4.6 최대 64K).
MAX_TOKENS = 32000

# OAuth(Claude 구독) 인증으로 /v1/messages 를 호출할 때 필요한 베타 헤더.
# SDK 는 이 헤더를 토큰 갱신(/v1/oauth/token) 호출에만 쓰고 일반 요청엔 자동으로
# 붙이지 않으므로, 클라이언트 default_headers 로 직접 넣어야 OAuth 호출이 동작한다.
OAUTH_BETA_HEADER = "oauth-2025-04-20"

# output_config.format 으로 강제할 JSON 스키마
# (numerical constraints 는 structured outputs 에서 지원 안 함 - len 검증은 코드에서)
OUTPUT_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "schema": {
        "type": "object",
        "properties": {
            "body": {
                "type": "string",
                "description": (
                    "본문 전체. 인트로 + (가게정보?) + 후기 + 정리 + 한 줄 총평 + "
                    "마지막 줄에 해시태그 20개. 사진 마커 [PHOTO:N] 포함. 줄바꿈은 \\n."
                ),
            },
            "titles": {
                "type": "array",
                "items": {"type": "string"},
                "description": "제목 후보 정확히 6개",
            },
            "hashtags": {
                "type": "array",
                "items": {"type": "string"},
                "description": "해시태그 정확히 20개. 각 항목은 # 으로 시작",
            },
            "oneliners": {
                "type": "array",
                "items": {"type": "string"},
                "description": "한 줄 총평 후보 정확히 10개",
            },
        },
        "required": ["body", "titles", "hashtags", "oneliners"],
        "additionalProperties": False,
    },
}


class GeneratorError(Exception):
    """생성 실패. 사용자에게 명확한 에러 메시지로 노출."""


@dataclass
class GenerationRequest:
    category: str               # "맛집" | "여행" | "제품"
    memo: str                   # 사용자 메모 (감정/판단)
    photos: list[PreparedPhoto] # 업로드 순서 그대로
    place_name: str = ""        # 선택 — 비우면 AI 가 메모/사진에서 추론


@dataclass
class GenerationResult:
    body: str
    titles: list[str]
    hashtags: list[str]
    oneliners: list[str]
    references_used: list[str]
    # usage (캐시 동작 확인 + 비용 추정용)
    usage_input_tokens: int
    usage_output_tokens: int
    usage_cache_read_tokens: int
    usage_cache_write_tokens: int


def _load_system_prompt() -> str:
    return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")


def _build_client() -> anthropic.Anthropic:
    """인증 클라이언트 생성 (DESIGN Q14 — API 키 대신 Claude 구독 OAuth 우선).

    - ANTHROPIC_API_KEY 가 설정돼 있으면 그걸로 인증 (베타 헤더 없이).
    - 없으면 OAuth 로 인증: `ant auth login` 으로 만든 디스크 프로필(또는
      ANTHROPIC_AUTH_TOKEN)을 SDK 가 자동 인식하고 만료 시 토큰을 자동 갱신한다.
      /v1/messages 는 oauth 베타 헤더가 필요한데 SDK 가 일반 요청에 자동으로 붙이지
      않으므로 여기서 default_headers 로 직접 추가한다.
    """
    if os.environ.get("ANTHROPIC_API_KEY"):
        return anthropic.Anthropic(max_retries=1)
    return anthropic.Anthropic(
        max_retries=1,
        default_headers={"anthropic-beta": OAUTH_BETA_HEADER},
    )


def _ensure_authenticated(client: anthropic.Anthropic) -> None:
    """자격증명이 전혀 없으면 SDK 가 요청 시점에 TypeError 를 던지므로 미리 친절히 막는다."""
    if (
        client.api_key is None
        and client.auth_token is None
        and getattr(client, "credentials", None) is None
    ):
        raise GeneratorError(
            "Claude 인증이 설정되지 않았습니다.\n"
            "  · Claude 구독으로 쓰려면 터미널에서 `ant auth login` 으로 1회 로그인하세요.\n"
            "  · API 키를 쓰려면 .env 에 ANTHROPIC_API_KEY 를 설정하세요."
        )


def _build_user_content(
    *,
    reference_block: str,
    photos: list[PreparedPhoto],
    memo: str,
    category: str,
    place_name: str,
) -> list[dict]:
    """
    user message 의 content 블록 배열.

    순서:
        1) reference 블록 (cache_control)
        2) 각 사진 앞에 라벨 텍스트 + 이미지 블록
        3) 최종 instruction (메모 + 카테고리 + 상호명 + JSON 출력 명령)

    캐시 관점: 1) 까지는 같은 카테고리 호출에서 동일하므로 cache_control 부착.
    2) 부터는 호출마다 달라지므로 캐시 끝.
    """
    blocks: list[dict] = []

    if reference_block:
        blocks.append({
            "type": "text",
            "text": reference_block,
            "cache_control": {"type": "ephemeral"},
        })

    for ph in photos:
        blocks.append({"type": "text", "text": f"--- 사진 {ph.index} ---"})
        blocks.append(ph.to_anthropic_content())

    n = len(photos)
    instruction_parts: list[str] = [
        f"카테고리: {category}",
        (
            f"입력 사진 수: {n} (본문에 [PHOTO:1] ~ [PHOTO:{n}] 마커가 "
            "각 번호별로 최소 1번씩, 모두 등장해야 한다. 연속 사진 그룹핑은 허용.)"
        ),
    ]
    if place_name.strip():
        instruction_parts.append(f"상호명/제품명: {place_name.strip()}")
    else:
        instruction_parts.append("상호명/제품명: (메모와 사진에서 추론)")

    instruction_parts += [
        "",
        "[사용자 메모]",
        memo.strip() or "(메모 없음 — 사진만 보고 작성)",
        "",
        (
            "위 사진들과 메모를 토대로, system 프롬프트가 정의한 정확한 JSON "
            "한 덩어리만 출력하라. 필드: body, titles(6), hashtags(20), oneliners(10). "
            "JSON 외 텍스트/코드펜스 금지. 곧바로 { 로 시작하고 } 로 끝나야 한다."
        ),
    ]
    blocks.append({"type": "text", "text": "\n".join(instruction_parts)})
    return blocks


def generate(req: GenerationRequest, refs: list[Reference]) -> GenerationResult:
    """
    Claude API 호출 → 응답 파싱 → 검증 → GenerationResult.

    실패 시 GeneratorError 발생 (FastAPI 핸들러가 사용자에게 노출).
    """
    if not req.photos:
        raise GeneratorError("사진이 최소 1장 필요합니다.")
    if not req.memo.strip() and not req.place_name.strip():
        raise GeneratorError("메모 또는 상호명 중 최소 하나는 입력해야 합니다.")

    client = _build_client()
    _ensure_authenticated(client)

    system_blocks = [{
        "type": "text",
        "text": _load_system_prompt(),
        "cache_control": {"type": "ephemeral"},
    }]
    reference_block = build_reference_block(refs)

    user_content = _build_user_content(
        reference_block=reference_block,
        photos=req.photos,
        memo=req.memo,
        category=req.category,
        place_name=req.place_name,
    )

    # 긴 출력 + adaptive thinking 이라 스트리밍으로 호출 (비스트리밍은 큰 max_tokens
    # 에서 SDK HTTP 타임아웃 위험). get_final_message() 로 전체 응답을 받는다.
    try:
        with client.messages.stream(
            model=DEFAULT_MODEL,
            max_tokens=MAX_TOKENS,
            thinking={"type": "adaptive"},
            system=system_blocks,
            messages=[{"role": "user", "content": user_content}],
            output_config={"format": OUTPUT_FORMAT},
        ) as stream:
            response = stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise GeneratorError(
            "Claude 인증 실패 (토큰 만료/무효). `ant auth login` 으로 다시 로그인하거나 "
            f"ANTHROPIC_API_KEY 를 확인하세요. (원인: {e.message})"
        ) from e
    except anthropic.APIStatusError as e:
        if e.status_code in (401, 403):
            raise GeneratorError(
                "Claude 인증/권한 오류. `ant auth login` 로그인 상태 또는 API 키 권한을 "
                f"확인하세요. ({e.status_code}: {e.message})"
            ) from e
        raise GeneratorError(
            f"Claude API 오류 ({e.status_code}): {e.message}"
        ) from e
    except anthropic.APIConnectionError as e:
        raise GeneratorError(f"Claude API 연결 실패: {e}") from e

    # json.loads 전에 비정상 종료를 명확한 에러로 변환 (잘린 JSON 파싱 실패 방지).
    if response.stop_reason == "refusal":
        raise GeneratorError(
            "Claude가 생성을 거부했습니다 (안전상 이유). 메모나 사진을 조정해 다시 시도하세요."
        )
    if response.stop_reason == "max_tokens":
        raise GeneratorError(
            "출력이 너무 길어 잘렸습니다 (max_tokens 도달). 사진 수를 줄이거나 다시 시도하세요."
        )

    # adaptive thinking 에선 thinking 블록 → text 블록 순. text 블록만 골라낸다.
    text_block = next((b for b in response.content if b.type == "text"), None)
    if text_block is None:
        raise GeneratorError("응답에 텍스트 블록이 없습니다.")

    try:
        data = json.loads(text_block.text)
    except json.JSONDecodeError as e:
        raise GeneratorError(
            f"JSON 파싱 실패: {e}. 원문 일부: {text_block.text[:200]!r}"
        ) from e

    _validate_output(data, expected_photo_count=len(req.photos))

    return GenerationResult(
        body=data["body"],
        titles=data["titles"],
        hashtags=data["hashtags"],
        oneliners=data["oneliners"],
        references_used=[r.path.name for r in refs],
        usage_input_tokens=response.usage.input_tokens,
        usage_output_tokens=response.usage.output_tokens,
        usage_cache_read_tokens=getattr(response.usage, "cache_read_input_tokens", 0) or 0,
        usage_cache_write_tokens=getattr(response.usage, "cache_creation_input_tokens", 0) or 0,
    )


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
