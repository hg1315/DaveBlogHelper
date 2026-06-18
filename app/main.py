"""
FastAPI 앱 엔트리.

실행:
    uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload

같은 WiFi LAN의 폰 브라우저에서도 접속 가능 (DESIGN.md Q1).
"""

from __future__ import annotations

from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

# .env 의 ANTHROPIC_API_KEY 등을 로드 (앱 모듈 import 보다 먼저)
load_dotenv()

from .routers.main import router  # noqa: E402

app = FastAPI(
    title="DaveBlogHelper",
    description="사진 + 짧은 메모 → Dave 스타일 네이버 블로그 글 자동 생성",
    version="0.1.0",
)

STATIC_DIR = Path(__file__).parent / "static"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

app.include_router(router)
