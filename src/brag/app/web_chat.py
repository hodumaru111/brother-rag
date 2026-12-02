"""Standalone support website backed by the existing Agent API."""

from __future__ import annotations

import os
from http.client import HTTPException
from pathlib import Path
from time import perf_counter
from urllib.request import Request, urlopen
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from brag.app.contract import HealthResponse, InvokeRequest, InvokeResponse
from brag.models import INKJET, TARGET_MODELS, extract_models

ASSETS = Path(__file__).with_name("web")
API_URL = os.environ.get("BRAG_CHAT_API_URL", "http://127.0.0.1:8006").rstrip("/")
CATEGORIES = {
    "setup": ("설치·연결", ["Wi-Fi 연결", "드라이버 설치", "초기 설정"]),
    "print": ("인쇄·복사", ["양면 인쇄", "복사 설정", "용지 설정"]),
    "scan": ("스캔·팩스", ["PC로 스캔", "스캔 파일 저장", "팩스 설정"]),
    "care": ("소모품·관리", ["잉크 보충", "토너 교체", "제품 청소"]),
    "error": ("오류·문제 해결", ["용지 걸림", "오류 메시지", "인쇄 불량"]),
    "spec": ("제품 사양", ["지원 기능", "용지 크기", "제품 비교"]),
}
GENERIC_QUESTIONS = {
    "도와주세요",
    "도와줘",
    "안돼요",
    "안됩니다",
    "작동안돼요",
    "작동이안돼요",
    "프린터가안돼요",
    "프린터가안됩니다",
    "문제가있어요",
    "무엇을할수있나요",
}


class ChatRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    model: str = ""
    category: str = ""
    topic: str = ""
    refined: bool = False


def ask_agent(question: str) -> InvokeResponse:
    payload = InvokeRequest(question=question, request_id=f"chat-{uuid4().hex}")
    request = Request(
        f"{API_URL}/agent/invoke",
        data=payload.model_dump_json().encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(request, timeout=65) as response:
        return InvokeResponse.model_validate_json(response.read())


def clarify(category: str = "") -> dict:
    return {
        "kind": "clarify",
        "reason": "topic" if category else "category",
        "options": CATEGORIES[category][1] if category else [],
    }


app = FastAPI(title="Brother 기술지원 웹 챗봇")
app.mount("/assets", StaticFiles(directory=ASSETS), name="assets")


@app.get("/", include_in_schema=False)
def home() -> FileResponse:
    return FileResponse(ASSETS / "index.html")


@app.get("/chat/catalog")
def catalog() -> dict:
    return {
        "models": [
            {"code": code, "family": "잉크젯" if family == INKJET else "흑백 레이저"}
            for code, family in TARGET_MODELS.items()
        ],
        "categories": [
            {"id": key, "label": label, "topics": topics}
            for key, (label, topics) in CATEGORIES.items()
        ],
    }


@app.get("/chat/status")
def status() -> dict:
    try:
        with urlopen(f"{API_URL}/health", timeout=3) as response:
            health = HealthResponse.model_validate_json(response.read())
        return {"online": health.status == "ok"}
    except (OSError, HTTPException, ValidationError):
        return {"online": False}


@app.post("/chat/ask")
def ask(request: ChatRequest) -> dict:
    question = request.question.strip()
    if not question:
        return {"kind": "error", "message": "질문을 입력해 주세요."}
    if request.model and request.model not in TARGET_MODELS:
        return {"kind": "error", "message": "지원 모델 목록에서 제품을 선택해 주세요."}
    if request.category and request.category not in CATEGORIES:
        return {"kind": "error", "message": "지원 카테고리를 다시 선택해 주세요."}
    if request.topic and (
        not request.category or request.topic not in CATEGORIES[request.category][1]
    ):
        return {"kind": "error", "message": "해당 카테고리의 세부 항목을 선택해 주세요."}

    mentions = extract_models(question)
    if not mentions and not request.model:
        return {"kind": "clarify", "reason": "model"}

    plain = "".join(
        char for char in question.translate(str.maketrans("", "", "?!.…")) if not char.isspace()
    )
    for mention in mentions:
        plain = plain.replace(mention.raw.replace(" ", ""), "")
    if not request.refined and not request.topic and plain in GENERIC_QUESTIONS | {""}:
        return clarify(request.category)

    parts = [question]
    if request.model and not mentions:
        parts.append(f"제품 모델 {request.model}")
    if request.category and (request.refined or request.topic):
        label = CATEGORIES[request.category][0]
        parts.append(f"사용자가 선택한 문의 범위는 {label}이다.")
        if request.topic:
            parts.append(f"사용자가 선택한 세부 항목은 {request.topic}이다.")

    start = perf_counter()
    try:
        result = ask_agent("\n".join(parts))
    except (OSError, HTTPException, ValidationError):
        return {
            "kind": "error",
            "message": "지원 서버에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.",
        }
    return {
        "kind": "answer",
        "response": result,
        "elapsed": round(perf_counter() - start, 1),
        "offer_clarification": (result.abstained or not result.evidence) and not request.refined,
    }
