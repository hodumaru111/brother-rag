from fastapi.testclient import TestClient

from brag.app import web_chat
from brag.app.contract import Evidence, InvokeResponse

client = TestClient(web_chat.app)


def test_chat_clarification_waits_for_model_and_topic(monkeypatch):
    questions = []

    def ask(question):
        questions.append(question)
        return InvokeResponse(
            answer="안내입니다.",
            evidence=[Evidence(document_id="manual", pdf_page=3)],
        )

    monkeypatch.setattr(web_chat, "ask_agent", ask)
    base = {"question": "프린터가 안 돼요"}
    model = {"model": "MFC-L2805DW"}
    assert client.post("/chat/ask", json=base).json()["reason"] == "model"
    assert client.post("/chat/ask", json=base | model).json()["reason"] == "category"

    category = {"category": "error"}
    topic_response = client.post("/chat/ask", json=base | model | category).json()
    assert topic_response["reason"] == "topic"
    assert "용지 걸림" in topic_response["options"]
    assert not questions

    result = client.post(
        "/chat/ask",
        json=base | model | category | {"topic": "용지 걸림", "refined": True},
    ).json()
    assert result["kind"] == "answer"
    assert result["response"]["evidence"][0]["pdf_page"] == 3
    assert len(questions) == 1
    assert all(text in questions[0] for text in (base["question"], model["model"], "용지 걸림"))


def test_chat_abstention_offers_one_guided_retry(monkeypatch):
    def abstain(question):
        assert "MFC-L2805DW" in question
        assert "DCP-T530DW" not in question
        return InvokeResponse(answer="공식 근거를 찾지 못했습니다.", abstained=True)

    monkeypatch.setattr(web_chat, "ask_agent", abstain)
    base = {"model": "DCP-T530DW", "question": "MFC-L2805DW의 가격은 얼마인가요?"}
    first = client.post("/chat/ask", json=base).json()
    assert first["response"]["abstained"]
    assert first["offer_clarification"]
    second = client.post(
        "/chat/ask", json=base | {"category": "spec", "topic": "제품 비교", "refined": True}
    ).json()
    assert not second["offer_clarification"]


def test_vercel_entrypoint_exports_web_chat_app():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    spec = importlib.util.spec_from_file_location("vercel_app", root / "app.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    from brag.app.web_chat import app

    assert mod.app is app
    assert 'entrypoint = "app:app"' in (root / "pyproject.toml").read_text(encoding="utf-8")
