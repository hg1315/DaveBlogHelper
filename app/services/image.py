"""
사진 전처리.

DESIGN.md Q11: 긴 변 1568px 리사이즈, 최대 10장, JPEG/PNG/WebP/HEIC 입력,
HEIC→JPEG 변환, EXIF orientation 정규화.

Vision API에 던질 형태로 base64 인코딩한 결과를 돌려준다.
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Iterable

from PIL import Image, ImageOps

# HEIC 지원
try:
    from pillow_heif import register_heif_opener
    register_heif_opener()
except ImportError:
    # pillow-heif 가 없으면 HEIC 만 못 읽고 다른 포맷은 정상 동작
    pass

MAX_LONG_EDGE = 1568
MAX_PHOTOS = 10
JPEG_QUALITY = 88


@dataclass
class PreparedPhoto:
    """Vision API content block에 그대로 넣을 수 있는 형태."""
    index: int       # 1-based, 사용자 업로드 순서 그대로
    media_type: str  # "image/jpeg"
    base64_data: str
    width: int
    height: int

    def to_anthropic_content(self) -> dict:
        """anthropic SDK 의 image content block 포맷."""
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": self.media_type,
                "data": self.base64_data,
            },
        }


def prepare_photos(raw_blobs: Iterable[bytes]) -> list[PreparedPhoto]:
    """업로드 순서 그대로 전처리. 최대 MAX_PHOTOS 장만 처리하고 나머지는 버린다."""
    prepared: list[PreparedPhoto] = []
    for i, blob in enumerate(raw_blobs, start=1):
        if i > MAX_PHOTOS:
            break
        prepared.append(_prepare_one(blob, index=i))
    return prepared


def _prepare_one(blob: bytes, *, index: int) -> PreparedPhoto:
    with Image.open(io.BytesIO(blob)) as img:
        # EXIF orientation 정규화 (세로로 찍은 폰 사진이 옆으로 누워있는 문제 방지)
        img = ImageOps.exif_transpose(img)

        # 투명도 있는 PNG/WebP → JPEG 변환 시 흰 배경
        if img.mode in ("RGBA", "LA", "P"):
            background = Image.new("RGB", img.size, (255, 255, 255))
            if img.mode == "P":
                img = img.convert("RGBA")
            background.paste(img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None)
            img = background
        elif img.mode != "RGB":
            img = img.convert("RGB")

        # 긴 변 기준 리사이즈 (Claude Vision 입력 최적)
        w, h = img.size
        long_edge = max(w, h)
        if long_edge > MAX_LONG_EDGE:
            scale = MAX_LONG_EDGE / long_edge
            new_size = (int(w * scale), int(h * scale))
            img = img.resize(new_size, Image.Resampling.LANCZOS)

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        data = base64.standard_b64encode(out.getvalue()).decode("ascii")
        return PreparedPhoto(
            index=index,
            media_type="image/jpeg",
            base64_data=data,
            width=img.size[0],
            height=img.size[1],
        )
