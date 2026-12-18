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


def test_groq_daily_limit_falls_back_to_second_model():
    models = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        models.append("llama" if "llama" in body else "oss")
        if "llama" in body:
            return httpx.Response(200, json={"choices": [{"message": {"content": "ок"}}]})
        return httpx.Response(429, text='Rate limit ... on requests per day (RPD): Limit 100. Please try again in 14m24s.')

    llm = groq_llm("openai/gpt-oss-120b", "K", client=httpx.Client(transport=httpx.MockTransport(handler)),
                   sleep=lambda x: None, fallback_model="llama-3.3-70b-versatile")
    assert llm("s", "u") == "ок" and models == ["oss", "llama"]  # без ожиданий и повторов на дневном лимите


def test_groq_daily_limit_message_is_human():
    llm = groq_llm("m", "K", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(429, text="requests per day (RPD) ... try again in 14m24s."))), sleep=lambda x: None)
    try:
        llm("s", "u")
    except RuntimeError as e:
        assert "Дневной лимит" in str(e) and "14m24s" in str(e)
    else:
        raise AssertionError


def test_groq_chain_skips_dead_models():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        b = request.read().decode()
        name = "a" if '"model":"a"' in b.replace(" ", "") else "b" if '"model":"b"' in b.replace(" ", "") else "c"
        seen.append(name)
        if name != "c":
            return httpx.Response(429, text="requests per day (RPD) try again in 1m")
        return httpx.Response(200, json={"choices": [{"message": {"content": "ок"}}]})

    llm = groq_llm("a", "K", client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda x: None, fallback_model=["b", "c"])
    assert llm("s", "u") == "ок" and seen == ["a", "b", "c"]
    seen.clear()
    assert llm("s", "u") == "ок" and seen == ["c"]  # мёртвые модели больше не трогаем
