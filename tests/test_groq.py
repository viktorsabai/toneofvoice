import httpx

from tov.generate import groq_llm


def test_groq_request_and_parse():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = request.read().decode()
        return httpx.Response(200, json={"choices": [{"message": {"content": "Текст.\nПОЧЕМУ ТАК: хук"}}]})

    llm = groq_llm("openai/gpt-oss-120b", "K", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert llm("sys", "user").startswith("Текст.")
    assert seen["url"].endswith("/openai/v1/chat/completions")
    assert seen["auth"] == "Bearer K"
    assert "openai/gpt-oss-120b" in seen["body"] and '"role":"system"' in seen["body"].replace(" ", "")


def test_groq_error():
    llm = groq_llm("m", "K", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(400, text="bad"))), sleep=lambda x: None)
    try:
        llm("s", "u")
    except RuntimeError as e:
        assert "400" in str(e)
    else:
        raise AssertionError
