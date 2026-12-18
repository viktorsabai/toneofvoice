import httpx

from tov.generate import gemini_llm


def test_gemini_request_and_parse():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["key"] = request.headers["x-goog-api-key"]
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"text": "думаю", "thought": True}, {"text": "Текст.\nПОЧЕМУ ТАК: коротко"}]}}]})

    llm = gemini_llm("gemini-3.6-flash", "K", client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = llm("sys", "user")
    assert out.startswith("Текст.")
    assert "думаю" not in out
    assert seen["key"] == "K" and "gemini-3.6-flash:generateContent" in seen["url"]
    assert "systemInstruction" in seen["body"]


def test_gemini_error():
    llm = gemini_llm("m", "K", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(429, text="quota"))), sleep=lambda x: None)
    try:
        llm("s", "u")
    except RuntimeError as e:
        assert "429" in str(e)
    else:
        raise AssertionError


def test_retry_on_429_then_ok():
    n = {"i": 0}

    def handler(request):
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, text="slow down")
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "ок"}]}}]})

    waits = []
    llm = gemini_llm("m", "K", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=waits.append)
    assert llm("s", "u") == "ок" and n["i"] == 2 and waits and waits[0] >= 2
