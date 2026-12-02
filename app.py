"""Vercel 진입점: 고객지원 웹 챗봇(brag.app.web_chat)만 서버리스로 띄운다.

답변은 이 함수가 만들지 않는다. 환경변수 BRAG_CHAT_API_URL 의 Agent API(/agent/invoke, 예: ngrok 공개 주소)를
호출해 중계한다. 색인·리랭커·OpenAI 키는 Agent API 서버에만 있고 이 배포에는 들어가지 않는다.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from brag.app.web_chat import app  # noqa: E402

__all__ = ["app"]
