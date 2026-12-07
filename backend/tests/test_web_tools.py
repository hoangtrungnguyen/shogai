"""Internet tools for the local model, and the local tool loop (network and model faked, offline)."""

from __future__ import annotations

import json
from types import SimpleNamespace

import httpx
import openai
import pytest

from shogai import local_llm
from shogai.local_llm import LocalLLMError, ask, chat, web_tools_for
from shogai.web_tools import WEB_SYSTEM_NOTE, WEB_TOOLS, SearchConfig, WebError, WebTools, check_public_url, html_to_text

ADDRESSES = {"example.com": ["93.184.216.34"], "news.example.org": ["2606:4700::6810:84e5"],
             "sneaky.example": ["10.0.0.7"], "mixed.example": ["93.184.216.34", "192.168.1.2"]}


async def fake_resolver(host: str) -> list[str]:
    if host not in ADDRESSES:
        raise OSError("no such host")
    return ADDRESSES[host]


def web(handler, **search) -> WebTools:
    return WebTools(search=SearchConfig(**search), transport=httpx.MockTransport(handler), resolver=fake_resolver)


# ---------------------------------------------------------------- address safety


@pytest.mark.parametrize("url", [
    "file:///etc/passwd", "ftp://example.com/x", "http://localhost:8000/api/people", "http://127.0.0.1:8000/",
    "http://[::1]/", "http://10.1.2.3/", "http://192.168.0.1/", "http://169.254.169.254/latest/meta-data",
    "http://[::ffff:127.0.0.1]/", "http://0.0.0.0/", "http://printer.local/", "http://sneaky.example/",
    "http://mixed.example/", "http://nowhere.example/", "https:///no-host",
])
async def test_refuses_non_public_urls(url):
    with pytest.raises(WebError):
        await check_public_url(url, fake_resolver)


@pytest.mark.parametrize("url", ["https://example.com/a?b=1", "http://news.example.org/", "https://93.184.216.34/"])
async def test_allows_public_urls(url):
    assert await check_public_url(url, fake_resolver) == url


def test_html_to_text_keeps_content_only():
    title, text = html_to_text(
        "<html><head><title>Hội An</title><style>p{color:red}</style></head><body><nav>Menu</nav>"
        "<script>alert(1)</script><h1>Phố cổ</h1><p>Đèn lồng &amp; sông Hoài.</p><p>Second   line</p></body></html>")
    assert title == "Hội An"
    assert text == "Phố cổ\nĐèn lồng & sông Hoài.\nSecond line"


# ---------------------------------------------------------------- open_url


async def test_open_url_reads_page_text():
    def handler(req):
        assert req.url == "https://example.com/page"
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"},
                              text="<title>T</title><p>" + "x" * 7000 + "</p>")

    page = await web(handler).open_url("https://example.com/page")
    assert page["title"] == "T" and page["truncated"] is True and len(page["text"]) == 6000


async def test_open_url_checks_every_redirect():
    def handler(req):
        return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/api/people"})

    with pytest.raises(WebError, match="local network"):
        await web(handler).open_url("https://example.com/go")


async def test_open_url_follows_public_redirect():
    def handler(req):
        if req.url.path == "/old":
            return httpx.Response(301, headers={"location": "/new"})
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="moved here")

    page = await web(handler).open_url("https://example.com/old")
    assert page["url"] == "https://example.com/new" and page["text"] == "moved here"


async def test_open_url_refuses_binary_and_errors():
    tools = web(lambda req: httpx.Response(200, headers={"content-type": "application/pdf"}, content=b"%PDF"))
    with pytest.raises(WebError, match="Not a text page"):
        await tools.open_url("https://example.com/paper.pdf")
    tools = web(lambda req: httpx.Response(404))
    with pytest.raises(WebError, match="404"):
        await tools.open_url("https://example.com/missing")


# ---------------------------------------------------------------- search


async def test_search_uses_wikipedia_with_a_contact():
    def handler(req):
        assert req.url.host == "en.wikipedia.org" and req.url.params["srsearch"] == "Hoi An"
        assert req.headers["User-Agent"] == "Shogai-local/0.1 (me@example.com)"
        return httpx.Response(200, json={"query": {"search": [
            {"title": "Hội An", "snippet": "an <span class=\"searchmatch\">ancient</span> town"}]}})

    out = await web(handler, contact="me@example.com").web_search("Hoi An")
    assert out["provider"] == "wikipedia"
    assert out["results"] == [{"title": "Hội An", "url": "https://en.wikipedia.org/wiki/Hội_An",
                               "snippet": "an ancient town"}]


async def test_search_uses_brave_when_keyed():
    def handler(req):
        assert req.headers["X-Subscription-Token"] == "bk"
        return httpx.Response(200, json={"web": {"results": [{"title": "A", "url": "https://a.example",
                                                              "description": "<b>d</b>"}]}})

    out = await web(handler, brave_key="bk", tavily_key="tk").web_search("q")
    assert out["provider"] == "brave" and out["results"][0]["snippet"] == "d"


async def test_search_uses_searxng_and_tavily():
    sx = web(lambda req: httpx.Response(200, json={"results": [{"title": "S", "url": "u", "content": "c"}]}),
             searxng_url="http://127.0.0.1:8888")
    assert (await sx.web_search("q"))["provider"] == "searxng"

    def tavily(req):
        assert req.headers["Authorization"] == "Bearer tk" and json.loads(req.content)["query"] == "q"
        return httpx.Response(200, json={"results": []})

    out = await web(tavily, tavily_key="tk").web_search("q")
    assert out == {"provider": "tavily", "query": "q", "results": "no results"}


async def test_no_search_without_a_provider():
    tools = web(lambda req: httpx.Response(200, text="page"))
    assert [t["function"]["name"] for t in await tools.tools()] == ["open_url"]
    assert tools.search.user_agent == "Shogai-local/0.1"  # nothing about the user unless they set a contact
    with pytest.raises(WebError, match="No search provider"):
        await tools.web_search("x")


async def test_execute_returns_errors_as_json():
    tools = web(lambda req: httpx.Response(503), contact="me@example.com")
    assert "HTTP 503" in json.loads(await tools.execute("web_search", {"query": "x"}))["error"]
    assert "local network" in json.loads(await tools.execute("open_url", {"url": "http://localhost/"}))["error"]
    assert "Unknown tool" in json.loads(await tools.execute("rm_rf", {}))["error"]


# ---------------------------------------------------------------- online check


async def test_tools_only_while_online():
    def down(req):
        raise httpx.ConnectError("no route", request=req)

    assert await web(down).tools() == []
    up = web(lambda req: httpx.Response(200), brave_key="k")
    assert await up.tools() == WEB_TOOLS


async def test_online_check_is_cached():
    calls = []

    def handler(req):
        calls.append(req)
        return httpx.Response(200)

    tools = web(handler)
    assert await tools.online() and await tools.online()
    assert len(calls) == 1


def test_local_web_off(settings):
    assert web_tools_for(settings.with_overrides(local_web="off")) is None
    assert web_tools_for(settings.with_overrides(searxng_url="http://s")).search.provider == "searxng"


# ---------------------------------------------------------------- tool loop


def _call(name, args, id_="c1"):
    return SimpleNamespace(id=id_, function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _reply(content=None, calls=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=calls))])


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        self.calls.append({**kwargs, "messages": [dict(m) for m in kwargs["messages"]]})
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


async def test_chat_runs_tool_calls_then_answers(settings):
    model = FakeModel([_reply(calls=[_call("web_search", {"query": "Hoi An lantern festival"})]),
                       _reply("Every full moon [https://example.com].")])
    ran = []

    async def execute(name, args):
        ran.append((name, args))
        return json.dumps({"results": [{"title": "Lantern night", "url": "https://example.com"}]})

    out = await chat(settings, [{"role": "user", "content": "When?"}], tools=WEB_TOOLS, execute=execute, client=model)
    assert out.text == "Every full moon [https://example.com]."
    assert ran == [("web_search", {"query": "Hoi An lantern festival"})]
    second = model.calls[1]["messages"]
    assert second[1]["tool_calls"][0]["function"]["name"] == "web_search"
    assert second[2]["role"] == "tool" and second[2]["tool_call_id"] == "c1"
    assert json.loads(second[2]["content"])["results"][0]["title"] == "Lantern night"
    assert out.steps[0].name == "web_search"


async def test_chat_stops_offering_tools_after_max_rounds(settings):
    loop = [_reply(calls=[_call("web_search", {"query": "same"}, f"c{i}")]) for i in range(2)]
    model = FakeModel([*loop, _reply("Best answer I have.")])
    hits = []

    async def execute(name, args):
        hits.append(args)
        return "{}"

    out = await chat(settings, [{"role": "user", "content": "?"}], tools=WEB_TOOLS, execute=execute, client=model,
                     max_rounds=2)
    assert out.text == "Best answer I have." and len(out.steps) == 2
    assert len(hits) == 1  # the repeated identical call was served from the first result
    assert "tools" in model.calls[0] and "tools" not in model.calls[2]


async def test_chat_shrinks_tool_results_when_context_overflows(settings):
    req = httpx.Request("POST", "http://local/v1/chat/completions")
    message = "request (9715 tokens) exceeds the available context size (8192 tokens), try increasing it"
    overflow = openai.BadRequestError(  # as llama-server sends it: the type is only in the body
        f"Error code: 400 - {message}", response=httpx.Response(400, request=req),
        body={"code": 400, "message": message, "type": "exceed_context_size_error"})
    model = FakeModel([_reply(calls=[_call("open_url", {"url": "https://example.com"})]), overflow, _reply("ok")])

    async def execute(name, args):
        return "x" * 5000

    out = await chat(settings, [{"role": "user", "content": "?"}], tools=WEB_TOOLS, execute=execute, client=model)
    assert out.text == "ok"
    assert len(model.calls[2]["messages"][-1]["content"]) < 1600


async def test_chat_explains_missing_server(settings):
    req = httpx.Request("POST", "http://local/v1/chat/completions")
    model = FakeModel([openai.APIConnectionError(request=req)])
    with pytest.raises(LocalLLMError, match="local-llm.sh"):
        await chat(settings, [{"role": "user", "content": "hi"}], client=model)


async def test_ask_offers_web_tools_only_online(settings):
    online = web(lambda req: httpx.Response(200), brave_key="k")
    model = FakeModel([_reply("hi")])
    await ask(settings, "hello", web=online, client=model)
    assert model.calls[0]["tools"] == WEB_TOOLS and WEB_SYSTEM_NOTE in model.calls[0]["messages"][0]["content"]

    def down(req):
        raise httpx.ConnectError("offline", request=req)

    model = FakeModel([_reply("hi")])
    await ask(settings, "hello", web=web(down), client=model)
    assert "tools" not in model.calls[0] and WEB_SYSTEM_NOTE not in model.calls[0]["messages"][0]["content"]


def test_question_links():
    assert local_llm.question_links("Read https://a.example/x?y=1, then (http://b.example/). Again https://a.example/x?y=1!") \
        == ["https://a.example/x?y=1", "http://b.example/"]


async def test_ask_reads_links_in_the_question_first(settings):
    def handler(req):
        return httpx.Response(200, headers={"content-type": "text/plain"}, text="Python 3.15 is out")

    model = FakeModel([_reply("Python 3.15 is out [https://example.com/news].")])
    out = await ask(settings, "Summarise https://example.com/news.", web=web(handler), client=model)
    sent = model.calls[0]["messages"]
    assert sent[2]["tool_calls"][0]["function"]["arguments"] == json.dumps({"url": "https://example.com/news"})
    assert sent[3]["role"] == "tool" and "Python 3.15 is out" in sent[3]["content"]
    assert [s.name for s in out.steps] == ["open_url"]


async def test_ask_reads_no_links_while_offline(settings):
    def down(req):
        raise httpx.ConnectError("offline", request=req)

    model = FakeModel([_reply("I can't open links offline.")])
    out = await ask(settings, "Summarise https://example.com/news", web=web(down), client=model)
    assert len(model.calls[0]["messages"]) == 2 and out.steps == []


def test_cli_module_imports():
    assert callable(local_llm._main)
