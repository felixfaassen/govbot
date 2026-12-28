import json
import re
from datetime import date, timedelta
from html import unescape as html_unescape
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from govbot.agent import cited_counts, cited_votes, default_servers, pack_of
from govbot.core.config import ConfigError
from govbot.web import fake_agent
from govbot.web.app import (
    MAX_HISTORY_BYTES,
    MAX_HISTORY_MESSAGES,
    SERVES,
    Limit,
    chart,
    clean_votes,
    client_ip,
    extended,
    footnoted,
    fresh_news,
    load_agent,
    load_news,
    make_app,
    mcp_servers,
    new_turn,
    parse_history,
    plain,
)
from govbot.web.counts import clean_counts, figure, period_words
from govbot.web.text import TEXT

QUESTION = "Wat zegt de Grondwet over mijn geheime vraag?"


@pytest.fixture
def client():
    return TestClient(make_app(agent=fake_agent.answer, limit_per_hour=3))


def events_of(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.strip().split("\n\n"):
        kind = block.split("\n")[0].removeprefix("event: ")
        out.append((kind, json.loads(block.split("\n")[1].removeprefix("data: "))))
    return out


@pytest.mark.parametrize("lang", ["nl", "en"])
@pytest.mark.parametrize(
    "path", ["", "chat", "facts", "sources", "developers", "about", "sponsors"]
)
def test_pages(client, lang, path):
    response = client.get(f"/{lang}/{path}")
    assert response.status_code == 200
    assert f'<html lang="{lang}">' in response.text


def test_asset_urls_carry_a_content_version(client):
    # a deploy with a changed stylesheet or script gets a new URL, so no browser keeps a stale copy
    page = client.get("/nl/").text
    urls = re.findall(r'"(/(?:static|assets)/[\w.]+\.(?:css|js)\?v=\w+)"', page)
    assert {u.split("?")[0] for u in urls} == {
        "/static/style.css",
        "/assets/web.css",
        "/assets/chat.js",
        "/assets/news.js",
    }
    assert len({u.split("?v=")[1] for u in urls}) == 1
    for url in urls:
        assert client.get(url).status_code == 200


@pytest.mark.parametrize(("lang", "words"), [("nl", "tien weken"), ("en", "ten weeks")])
def test_sources_page_says_how_recent_the_debate_text_is(client, lang, words):
    page = client.get(f"/{lang}/sources").text
    assert "Handelingen" in page and words in page


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_developers_page_lists_every_server(client, lang):
    page = html_unescape(client.get(f"/{lang}/developers").text)
    for name in default_servers():
        program = "govbot-" + name.rpartition("-")[2]
        country = pack_of(name) or "nl"
        assert f"<code>{program} --country {country}</code>" in page, name
        assert (
            f'"govbot-{name}": {{ "command": "{program}", '
            f'"args": ["--country", "{country}"] }}'
        ) in page, name
        assert (f"<code>/mcp/{name}</code>" in page) == (not pack_of(name)), name
        assert f"{SERVES[name][lang][1:]}." in page, name
        # its table lists every tool make_server registers, each with a line
        tools = page.split(f'id="server-{name}"')[1].split("</table>")[0]
        for tool, line in mcp_servers()[list(default_servers()).index(name)]["tools"]:
            assert f"<code>{tool}</code>" in tools and line in tools, (name, tool)
    for schema in (Path(__file__).parents[1] / "schemas").glob("*.input.json"):
        if schema.name.startswith("council."):  # listed only with GOVBOT_COUNCIL_URL
            continue
        assert f"<code>{schema.name.split('.')[1]}</code>" in page, schema.name
    assert "<code>govbot-parliament-index --country nl build</code>" in page
    assert "govbot-parliament-index --country eu" not in page
    assert 'id="language-model"' in page
    # no PyPI package yet, and a wheel lacks countries/ and schemas/: install a clone, editable
    assert (
        "git clone https://github.com/felixfaassen/govbot\npip install -e ./govbot"
        in page
    )
    assert "pip install govbot" not in page


def test_developers_page_lists_council_only_when_its_url_is_set(client, monkeypatch):
    assert "govbot-council" not in client.get("/en/developers").text
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council/mcp")
    mcp_servers.cache_clear()
    page = html_unescape(client.get("/en/developers").text)
    mcp_servers.cache_clear()
    assert "<code>govbot-council --country nl --http --port 8005</code>" in page
    assert f"{SERVES['council']['en'][1:]}." in page
    assert "<code>search_council_motions</code>" in page
    assert "<code>/mcp/council</code>" in page


def test_developers_page_shows_default_ports_not_the_deployments(client, monkeypatch):
    monkeypatch.setenv("GOVBOT_LAWS_URL", "http://laws/mcp")
    mcp_servers.cache_clear()
    page = client.get("/en/developers").text
    mcp_servers.cache_clear()
    assert "<code>govbot-laws --country nl --http --port 8001</code>" in page
    assert "--port None" not in page


@pytest.mark.parametrize(
    ("public_url", "trusted", "origin"),
    [
        ("https://gov-bot.org/", "", "https://gov-bot.org"),
        (None, "10.0.0.0/8", "https://testserver"),
        (None, "", "http://testserver"),
    ],
)
def test_developers_page_shows_the_public_origin(
    monkeypatch, public_url, trusted, origin
):
    # TLS ends at the proxy: only a trusted one's X-Forwarded-Proto counts
    if public_url:
        monkeypatch.setenv("GOVBOT_PUBLIC_URL", public_url)
    monkeypatch.setenv("GOVBOT_TRUSTED_PROXIES", trusted)
    app = make_app(agent=fake_agent.answer)
    page = TestClient(app, client=("10.0.0.1", 50000)).get(
        "/en/developers", headers={"x-forwarded-proto": "https"}
    )
    assert f'"url": "{origin}/mcp/laws"' in page.text


def test_redirects_and_404(client):
    assert client.get("/", follow_redirects=False).headers["location"] == "/nl/"
    english = client.get(
        "/developers/self-hosting",
        headers={"accept-language": "en-GB"},
        follow_redirects=False,
    )
    assert english.headers["location"] == "/en/developers#self-hosting"
    assert client.get("/de/").status_code == 404
    assert client.get("/nl/nothing").status_code == 404
    assert client.get("/static/style.css").status_code == 200


def test_form_post_renders_answer_with_footnotes(client):
    response = client.post("/nl/chat", data={"q": QUESTION, "history": "[]"})
    assert response.status_code == 200
    text = response.text
    assert QUESTION in text
    assert '<sup><a href="#s1-1" aria-label="bron 1">1</a></sup>' in text
    assert 'id="s1-2"' in text
    assert "wetten.overheid.nl · 22-02-2023" in text
    assert 'href="https://wetten.overheid.nl/BWBR0040940"' in text


def test_form_post_continues_the_conversation(client):
    first = client.post("/en/chat", data={"try": "First question"})
    history = first.text.split('name="history" value="')[1].split('"')[0]
    history = history.replace("&#34;", '"').replace("&quot;", '"')
    second = client.post("/en/chat", data={"q": "Second", "history": history})
    assert "First question" in second.text
    assert 'id="s2-1"' in second.text


def test_sse_stream(client):
    response = client.post(
        "/en/chat", data={"q": QUESTION}, headers={"accept": "text/event-stream"}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    events = events_of(response.text)
    kinds = [kind for kind, _ in events]
    assert kinds[:4] == ["step", "step_done", "step", "step_done"]
    assert kinds[-1] == "html" and "text" in kinds
    assert events[0][1]["label"] == "Searches the laws for “privacy”"
    assert events[1][1] == {"type": "step_done", "id": 1, "outcome": "2 found"}
    final = events[-1][1]
    assert re.search(r'id="s\w+-1"', final["html"])
    assert "[1]" not in final["plain"]
    history = json.loads(final["history"])
    assert [m["role"] for m in history] == ["user", "assistant"]
    assert history[1]["sources"][0]["n"] == 1


def test_limit_answers_in_plain_language(client):
    for _ in range(3):
        client.post("/nl/chat", data={"q": "vraag"})
    response = client.post("/nl/chat", data={"q": "vraag"})
    assert "Je hebt het afgelopen uur veel vragen gesteld" in response.text
    assert "Referentie:" in response.text


def test_agent_failure_shows_reference_and_logs_no_question(capsys):
    async def broken(messages, language):
        yield {"type": "status", "text": "..."}
        raise RuntimeError("boom")

    client = TestClient(make_app(agent=broken))
    response = client.post("/en/chat", data={"q": QUESTION})
    assert "Something went wrong" in response.text
    out = capsys.readouterr().out
    reference = response.text.split("Reference: ")[1].split("<")[0]
    assert reference in out
    assert QUESTION not in out
    assert "geheime" not in out


def test_agent_error_event_is_shown():
    async def failing(messages, language):
        yield {
            "type": "error",
            "code": "source_unavailable",
            "message": "De bron is nu niet bereikbaar.",
            "request_id": "abc123",
        }

    client = TestClient(make_app(agent=failing))
    response = client.post("/nl/chat", data={"q": "vraag"})
    assert "De bron is nu niet bereikbaar." in response.text
    assert "Referentie: abc123" in response.text


def test_question_too_long(client):
    response = client.post("/nl/chat", data={"q": "x" * 1001})
    assert "Je vraag is te lang" in response.text


def test_answer_text_is_escaped_and_unknown_markers_dropped():
    async def agent(messages, language):
        yield {"type": "text", "text": "<script>x</script> fact [1] and [7]"}
        yield {"type": "sources", "sources": fake_agent.SOURCES[:1]}
        yield {"type": "done", "request_id": "r"}

    client = TestClient(make_app(agent=agent))
    text = client.post("/en/chat", data={"q": "q"}).text
    assert "<script>x</script>" not in text
    assert "&lt;script&gt;" in text
    assert 'href="#s1-7"' not in text


def test_history_rejects_bad_input():
    assert parse_history("not json") == []
    assert parse_history(json.dumps([{"role": "assistant", "content": "x"}])) == []
    evil = [
        {"role": "user", "content": "q"},
        {
            "role": "assistant",
            "content": "a",
            "sources": [{"n": 1, "url": "javascript:alert(1)"}],
        },
    ]
    assert parse_history(json.dumps(evil))[1]["sources"][0]["url"] == ""


def test_limit_window():
    limit = Limit(2)
    assert limit.allow("1.2.3.4", now=0)
    assert limit.allow("1.2.3.4", now=1)
    assert not limit.allow("1.2.3.4", now=2)
    assert limit.allow("5.6.7.8", now=2)
    assert limit.allow("1.2.3.4", now=3601)
    assert all("1.2.3.4" not in key for key in limit.seen)


class FakeRequest:
    def __init__(self, peer, forwarded=None):
        self.client = type("C", (), {"host": peer})
        self.headers = {"x-forwarded-for": forwarded} if forwarded else {}


def test_client_ip_rule():
    import ipaddress

    trusted = [ipaddress.ip_network("10.0.0.0/8")]
    via_proxy = FakeRequest("10.0.0.2", "6.6.6.6, 1.2.3.4")
    assert client_ip(via_proxy, trusted) == "1.2.3.4"
    direct = FakeRequest("9.9.9.9", "1.2.3.4")
    assert client_ip(direct, trusted) == "9.9.9.9"
    assert client_ip(via_proxy, []) == "10.0.0.2"


def test_client_ip_behind_scaleway_edge():
    import ipaddress

    trusted = [ipaddress.ip_network("100.64.0.0/10")]
    peer = "100.96.3.3"
    plain = "185.31.231.137, 100.96.28.194, 100.96.49.229"
    assert client_ip(FakeRequest(peer, plain), trusted) == "185.31.231.137"
    spoofed = "203.0.113.7,185.31.231.137, 100.96.30.15, 100.96.32.126"
    assert client_ip(FakeRequest(peer, spoofed), trusted) == "185.31.231.137"
    assert client_ip(FakeRequest("9.9.9.9", plain), trusted) == "9.9.9.9"
    assert (
        client_ip(FakeRequest(peer, "100.96.1.1, 100.96.2.2"), trusted) == "100.96.1.1"
    )
    ipv6 = "2001:db8::1, 100.96.1.1, 100.96.2.2"
    assert client_ip(FakeRequest(peer, ipv6), trusted) == "2001:db8::1"
    assert client_ip(FakeRequest(peer, "junk, 100.96.1.1"), trusted) == "junk"


def test_untrusted_proxy_warns_once(monkeypatch, capsys):
    import ipaddress

    from govbot.web import app as web_app

    monkeypatch.setattr(web_app, "_warned_untrusted", False)
    trusted = [ipaddress.ip_network("100.64.0.0/10")]
    for _ in range(3):
        assert client_ip(FakeRequest("9.9.9.9", "1.2.3.4"), trusted) == "9.9.9.9"
    out = capsys.readouterr().out
    assert out.count("untrusted_proxy") == 1 and "9.9.9.9" in out


def stream_turn(client, question, history="[]"):
    response = client.post(
        "/nl/chat",
        data={"q": question, "history": history},
        headers={"accept": "text/event-stream"},
    )
    return events_of(response.text)[-1][1]


def test_streamed_turns_get_ids_that_never_repeat():
    calls = []

    async def flaky(messages, language):
        calls.append(1)
        if len(calls) == 1:
            yield {
                "type": "error",
                "code": "internal",
                "message": "m",
                "request_id": "r",
            }
            return
        async for event in fake_agent.answer(messages, language):
            yield event

    client = TestClient(make_app(agent=flaky))
    failed = stream_turn(client, "first")
    answered = stream_turn(client, "second", failed["history"])
    ids = [re.search(r'id="(q[^"]+)"', turn["html"])[1] for turn in (failed, answered)]
    assert ids[0] != ids[1]
    assert re.search(r'href="#s(\w+)-1"', answered["html"])[1] == ids[1][1:]


def test_long_chat_keeps_its_newest_turns():
    history = []
    for i in range(MAX_HISTORY_MESSAGES // 2):
        history += [
            {"role": "user", "content": f"q{i}"},
            {"role": "assistant", "content": f"a{i}", "sources": []},
        ]
    big = make_app(agent=fake_agent.answer, limit_per_hour=100)
    final = stream_turn(TestClient(big), "newest", json.dumps(history))
    kept = json.loads(final["history"])
    assert len(kept) == MAX_HISTORY_MESSAGES
    assert kept[0]["content"] == "q1" and kept[-2]["content"] == "newest"
    assert parse_history(final["history"]) != []


def test_unknown_agent_stops_with_one_clear_line(monkeypatch):
    monkeypatch.setenv("GOVBOT_AGENT", "govbot.web.text:answer")
    with pytest.raises(SystemExit) as stop:
        load_agent()
    assert "GOVBOT_AGENT=govbot.web.text:answer" in str(stop.value)
    assert "govbot.web.fake_agent:answer" in str(stop.value)
    assert "has no attribute 'answer'" in str(stop.value)


def test_agent_with_a_failing_import_shows_its_cause(monkeypatch, tmp_path):
    (tmp_path / "broken_agent.py").write_text("import no_such_module_xyz\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setenv("GOVBOT_AGENT", "broken_agent:answer")
    with pytest.raises(SystemExit) as stop:
        load_agent()
    assert str(stop.value).endswith("No module named 'no_such_module_xyz'")


def test_language_without_slash_redirects_relatively(client):
    response = client.get("/en", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "/en/"


SRC = [{"n": 1, "title": "t", "publisher": "p", "url": "", "date": ""}]


@pytest.mark.parametrize(
    ("markdown", "html"),
    [
        ("een\n\ntwee", "<p>een</p>\n<p>twee</p>"),
        ("**vet**", "<strong>vet</strong>"),
        ("*schuin*", "<em>schuin</em>"),
        ("- a\n- b", "<ul>\n<li>a</li>\n<li>b</li>\n</ul>"),
        ("1. a\n2. b", "<ol>\n<li>a</li>\n<li>b</li>\n</ol>"),
        ("## Kop", "<p><strong>Kop</strong></p>"),
        ("feit [1]", '<p>feit<sup><a href="#s4-1" aria-label="bron 1">1</a></sup></p>'),
    ],
)
def test_markdown_elements(markdown, html):
    assert html in footnoted(markdown, SRC, 4, "nl")


def test_markdown_table_has_a_header_row():
    html = footnoted("| A | B |\n|---|---|\n| 1 [1] | 2 |", SRC, 4, "en")
    assert '<div class="table" role="region" tabindex="0" aria-label="table">' in html
    assert '<th scope="col">A</th>' in html
    assert '<td>1<sup><a href="#s4-1"' in html


@pytest.mark.parametrize(
    "evil",
    [
        "<script>alert(1)</script>",
        '<img src=x onerror="alert(1)">',
        "[klik](javascript:alert(1))",
        "![x](https://example.org/x.png)",
        "<https://example.org>",
        "[klik][r]\n\n[r]: https://example.org",
        "| <b>x</b> |\n|---|\n| <i>y</i> |",
    ],
)
def test_markdown_lets_no_html_or_links_through(evil):
    html = footnoted(evil, SRC, 4, "nl")
    assert "<script" not in html and "<img" not in html and "<b>" not in html
    assert "href" not in html


def test_stream_shows_only_complete_blocks():
    async def agent(messages, language):
        for part in ["Intro.\n\n| A | B |\n", "|---|---|\n| 1 | 2 |", "\n\nEinde."]:
            yield {"type": "text", "text": part}
        yield {"type": "done", "request_id": "r"}

    client = TestClient(make_app(agent=agent))
    body = client.post(
        "/nl/chat", data={"q": "q"}, headers={"accept": "text/event-stream"}
    ).text
    partial = [data["html"] for kind, data in events_of(body) if kind == "text"]
    assert partial[0] == "<p>Intro.</p>\n" and len(partial) == 2
    assert partial[1].endswith(
        "<td>1</td>\n<td>2</td>\n</tr>\n</tbody>\n</table></div>\n"
    )
    assert "Einde." in events_of(body)[-1][1]["html"]


def test_spoken_answer_has_no_markdown():
    assert plain("**Vet** en *schuin* [1]\n\n- a") == "Vet en schuin a"
    assert plain("a\nb") == "a b"
    assert plain("a  \nb") == "a b"


@pytest.mark.parametrize(
    ("lang", "words"),
    [
        (
            "nl",
            [
                "Het taalmodel",
                "open-weight-model van OpenAI",
                "in een datacenter in Parijs, Frankrijk.",
                "3 oktober 2025",
                "opzoeken draaien bij Scaleway, in Parijs.",
            ],
        ),
        (
            "en",
            [
                "The language model",
                "open-weight model by OpenAI",
                "in a data centre in Paris, France.",
                "3 October 2025",
                "votes run at Scaleway, in Paris.",
            ],
        ),
    ],
)
def test_about_names_the_model_and_where_it_runs(client, lang, words):
    text = client.get(f"/{lang}/about").text
    for word in words + [
        "gpt-oss-120b",
        "Scaleway",
        "prompts/agent.md",
    ]:
        assert word in text
    assert "GPT-NL" not in text


def test_about_follows_the_model_settings(monkeypatch):
    monkeypatch.setenv("GOVBOT_LLM_MODEL", "mistral-small")
    monkeypatch.setenv("GOVBOT_LLM_PROVIDER_NAME", "Elders")
    monkeypatch.setenv("GOVBOT_LLM_PROVIDER_REGION_NL", "Amsterdam, Nederland")
    monkeypatch.setenv("GOVBOT_LLM_PROVIDER_REGION_EN", "Amsterdam, the Netherlands")
    client = TestClient(make_app(agent=fake_agent.answer))
    assert "in een datacenter in Amsterdam, Nederland." in client.get("/nl/about").text
    text = client.get("/en/about").text
    assert (
        "<strong>mistral-small</strong> to search the official sources and to put the "
        "answer together from what they say. The facts in every answer come from those "
        "sources, with a source number. The model runs at Elders, "
        "in a data centre in Amsterdam, the Netherlands."
    ) in text
    assert "OpenAI" not in text and "privacy policy" not in text
    assert "a model by Mistral AI" in text
    assert '<a href="https://gpt-nl.nl" hreflang="nl">GPT-NL</a>' in text


@pytest.mark.parametrize(
    "lang, maker, stays, gpt_nl",
    [
        (
            "nl",
            "Qwen-team van Alibaba Cloud",
            "Je vraag blijft in de EU",
            "Liever gebruiken we",
        ),
        (
            "en",
            "Qwen team of Alibaba Cloud",
            "Your question stays in the EU",
            "We would rather use",
        ),
    ],
)
def test_about_tells_about_qwen(monkeypatch, lang, maker, stays, gpt_nl):
    monkeypatch.setenv("GOVBOT_LLM_MODEL", "mistral-small")
    monkeypatch.setenv("GOVBOT_AGENT_LLM_MODEL", "qwen3.5-397b-a17b")
    text = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/about").text
    assert maker in text and stays in text and gpt_nl in text
    assert "Mistral" not in text
    # where the question goes is known for Scaleway only
    monkeypatch.setenv("GOVBOT_LLM_PROVIDER_NAME", "Elders")
    text = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/about").text
    assert maker in text and stays not in text


@pytest.mark.parametrize(
    "lang, weights, praise",
    [
        ("nl", "gewichten zijn openbaar", "een van de beste open modellen"),
        ("en", "weights are public", "one of the best open models"),
    ],
)
def test_about_praises_only_the_qwen_model_we_tested(
    monkeypatch, lang, weights, praise
):
    monkeypatch.setenv("GOVBOT_AGENT_LLM_MODEL", "qwen3.5-397b-a17b")
    text = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/about").text
    assert weights in text and praise in text
    monkeypatch.setenv("GOVBOT_AGENT_LLM_MODEL", "qwen3-8b")
    text = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/about").text
    assert "<strong>qwen3-8b</strong>" in text
    assert weights not in text and praise not in text


def test_about_links_the_plausible_dashboard_only_when_set(monkeypatch):
    dashboard = "https://plausible.io/example.org"
    monkeypatch.setenv("GOVBOT_PLAUSIBLE_SCRIPT", "https://plausible.io/js/pa-test.js")
    unset = TestClient(make_app(agent=fake_agent.answer)).get("/nl/about").text
    assert "Plausible" in unset and "openbare dashboard" not in unset
    monkeypatch.setenv("GOVBOT_PLAUSIBLE_DASHBOARD", dashboard)
    client = TestClient(make_app(agent=fake_agent.answer))
    assert (
        f'<a href="{dashboard}" hreflang="en">openbare dashboard</a>'
        in client.get("/nl/about").text
    )
    assert f'<a href="{dashboard}">public dashboard</a>' in client.get("/en/about").text


def test_plausible_counts_visits_only_when_set(client, monkeypatch):
    script = "https://plausible.io/js/pa-test.js"
    assert "plausible" not in client.get("/en/").text.split("</head>")[0]
    assert "Plausible" not in client.get("/nl/about").text
    monkeypatch.setenv("GOVBOT_PLAUSIBLE_SCRIPT", script)
    counted = TestClient(make_app(agent=fake_agent.answer))
    head = counted.get("/nl/facts").text
    assert f'<script async src="{script}"></script>' in head.split("</head>")[0]
    assert "Govbot counts visits with" in counted.get("/en/about").text


@pytest.mark.parametrize(
    "lang, notice",
    [
        ("nl", "Govbot is AI en kan fouten maken. Lees de bron na"),
        ("en", "Govbot is AI and can make mistakes. Check the source"),
    ],
)
def test_chat_says_it_is_ai_and_names_the_model(monkeypatch, lang, notice):
    monkeypatch.setenv("GOVBOT_LLM_MODEL", "mistral-small")
    text = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/chat").text
    assert notice in text
    assert f'<a href="/{lang}/about#model">mistral-small</a>' in text


def test_chat_names_the_model_the_agent_uses(monkeypatch):
    monkeypatch.setenv("GOVBOT_LLM_MODEL", "mistral-small")
    monkeypatch.setenv("GOVBOT_AGENT_LLM_MODEL", "agent-model")
    text = TestClient(make_app(agent=fake_agent.answer)).get("/en/chat").text
    assert '<a href="/en/about#model">agent-model</a>' in text


def test_chat_holds_the_avatar_that_blinks_while_busy(client):
    text = client.get("/nl/chat").text
    template = text.split('<template id="avatar-busy">')[1].split("</template>")[0]
    assert template.lstrip().startswith("<svg") and "<title>" not in template


@pytest.mark.parametrize(
    ("lang", "heading", "made", "bio"),
    [
        (
            "nl",
            "Wie maakt Govbot",
            "Govbot is bedacht door Felix Faassen. Felix is CTO bij",
            "Govbot begon met een ergernis.",
        ),
        (
            "en",
            "Who makes Govbot",
            "Govbot was conceived by Felix Faassen. Felix is CTO at",
            "Govbot started with an annoyance.",
        ),
    ],
)
def test_about_says_who_makes_govbot(client, lang, heading, made, bio):
    text = client.get(f"/{lang}/about").text
    maker = text.split(f'<h2 id="maker">{heading}</h2>')[1].split("</section>")[0]
    assert made in maker and 'href="https://rebrave.nl"' in maker
    assert bio in maker and 'href="https://www.thequestionmark.org/"' in maker
    assert 'src="/assets/felix-faassen.jpg" alt="Felix Faassen"' in maker
    assert client.get("/assets/felix-faassen.jpg").status_code == 200
    assert (
        'href="https://github.com/felixfaassen/govbot/blob/main/prompts/agent.md"'
        in text
    )


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_rebrave_link_on_sponsors_and_in_the_footer(client, lang):
    sponsors = client.get(f"/{lang}/sponsors").text
    assert ">rebrave.nl</a>" in sponsors.split('<footer class="site-footer">')[0]
    footer = client.get(f"/{lang}/about").text.split('<footer class="site-footer">')[1]
    assert ">rebrave.nl</a>" in footer.split("</footer>")[0]


def test_news_file_has_both_languages_and_a_date_per_entry():
    news = load_news()
    assert news and all(e["nl"] and e["en"] for e in news)
    assert [e["date"] for e in news] == sorted((e["date"] for e in news), reverse=True)


@pytest.mark.parametrize(
    "entry, problem",
    [
        ("- date: 2026-12-10\n  nl: Nieuw.\n", "no en text"),
        ("- date: 10-12-2026\n  nl: Nieuw.\n  en: New.\n", "no valid date"),
        ("- nl: Nieuw.\n  en: New.\n", "no valid date"),
        ("- date: 2026-12-10\n  nl: Nieuw.\n  en: New.\n", "kind is not one of"),
        ("- date: 2026-12-10\n  kind: added\n  nl: N.\n  en: N.\n", "kind is not"),
        ("- date: 2026-12-10\n  kind: new\n  pr: 0\n  nl: N.\n  en: N.\n", "pr is no"),
        (
            "- date: 2026-12-10\n  kind: new\n  pr: '88'\n  nl: N.\n  en: N.\n",
            "pr is no",
        ),
    ],
)
def test_news_file_fails_without_a_language_or_a_valid_date(tmp_path, entry, problem):
    path = tmp_path / "news.yaml"
    path.write_text(entry)
    with pytest.raises(ConfigError, match=problem):
        load_news(path)


def test_home_shows_the_newest_entry_for_fourteen_days():
    news = [{"date": date(2026, 12, 10), "nl": "a", "en": "a"}]
    assert fresh_news(news, date(2026, 12, 24)) == news[0]
    assert fresh_news(news, date(2026, 12, 25)) is None
    assert fresh_news([], date(2026, 12, 10)) is None


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_whats_new_page_footer_link_and_home_line(monkeypatch, lang):
    today = date.today()
    news = [
        {
            "date": today,
            "kind": "fixed",
            "pr": 88,
            "nl": "Nieuwste wijziging.",
            "en": "Newest change.",
        },
        {
            "date": today - timedelta(days=30),
            "kind": "new",
            "nl": "Oude wijziging.",
            "en": "Old change.",
        },
    ]
    monkeypatch.setattr("govbot.web.app.load_news", lambda: news)
    client = TestClient(make_app(agent=fake_agent.answer))
    page = client.get(f"/{lang}/new")
    assert page.status_code == 200
    body = page.text
    assert f"<h1>{TEXT[lang]['new']}</h1>" in html_unescape(body)
    assert body.index(news[0][lang]) < body.index(news[1][lang])
    # each entry carries its kind as text, and a link to its pull request when it has one
    entry = html_unescape(body.split(news[0][lang])[0].rsplit("<li>", 1)[1])
    assert f'<span class="label">{TEXT[lang]["change_fixed"]}</span>' in entry
    link = body.split(news[0][lang])[1].split("</li>")[0]
    assert 'href="https://github.com/felixfaassen/govbot/pull/88"' in link
    assert f'aria-label="{TEXT[lang]["change_pr"].format(n=88)}"' in link
    assert "/pull/" not in body.split(news[1][lang])[1].split("</li>")[0]
    footer = client.get(f"/{lang}/about").text.split('<footer class="site-footer">')[1]
    assert f'href="/{lang}/new"' in footer
    home = client.get(f"/{lang}/").text
    assert "news-line" in home and news[0][lang] in home
    line = home.split('class="news-line"')[1].split("</p>")[0]
    assert "megaphone" in line and html_unescape(
        TEXT[lang]["new_label"]
    ) in html_unescape(line)
    # the header's megaphone carries every entry date, newest first, for news.js to count
    header = home.split('class="news-link"')[1].split(">")[0]
    dates = " ".join(e["date"].isoformat() for e in news)
    assert f'data-news="{dates}"' in header and 'data-days="14"' in header
    assert f'aria-label="{TEXT[lang]["new"]}"' in html_unescape(header)
    assert (
        'aria-current="page"' in page.text.split('class="news-link"')[1].split(">")[0]
    )

    monkeypatch.setattr("govbot.web.app.load_news", lambda: news[1:])
    home = TestClient(make_app(agent=fake_agent.answer)).get(f"/{lang}/").text
    assert "news-line" not in home


FILES = Path(__file__).resolve().parent / "files"


def vote_page(name: str, lang: str = "nl") -> tuple[dict, str]:
    """A recorded get_vote result as the agent hands it on, and the chat page that shows it."""
    result = json.loads((FILES / f"vote-{name}.json").read_text())
    calls = [{"tool": "get_vote", "args": {}, "result": json.dumps(result)}]
    record = result["sources"][result["source"]]
    votes = cited_votes(calls, {result["source"]: record}, [{"n": 1, **record}])

    async def agent(messages, language):
        yield {"type": "text", "text": "Verworpen.[1]"}
        yield {"type": "sources", "sources": fake_agent.VOTE_SOURCES, "votes": votes}
        yield {"type": "done", "request_id": "r"}

    page = TestClient(make_app(agent=agent)).post(f"/{lang}/chat", data={"q": "?"})
    return result, page.text


def table_rows(html: str) -> dict[str, list[int]]:
    rows = re.findall(
        r'<tr><th scope="row">([^<]+)</th>((?:<td class="num">\d+</td>)+)', html
    )
    return {party: [int(n) for n in re.findall(r"\d+", cells)] for party, cells in rows}


@pytest.mark.parametrize("name", ["by-party", "by-member"])
def test_vote_chart_shows_the_recorded_totals_and_groups(name):
    result, html = vote_page(name)
    rows = table_rows(html)
    totals = result["totals"]
    assert rows.pop("Totaal") == [totals["for"], totals["against"]]
    expected: dict[str, list[int]] = {}
    if result["method"] == "by_member":
        for m in result["members"]:
            row = expected.setdefault(m["party"], [0, 0])
            row[0 if m["position"] == "for" else 1] += 1
    else:
        for p in result["parties"]:
            expected[p["party"]] = [p["seats"] * (p["position"] == "for"),
                                    p["seats"] * (p["position"] == "against")]  # fmt: skip
    assert rows == expected
    assert f"{totals['for']} voor, {totals['against']} tegen." in html
    # every group is in the bars too, with its count, beside the hatched or solid colour
    for party, (n_for, n_against) in expected.items():
        for side, n in (("for", n_for), ("against", n_against)):
            if n:
                assert re.search(
                    rf'<span>{re.escape(party)}</span><div class="bar"><span class="{side}" '
                    rf'style="width:[\d.]+%"></span></div><span class="count">{n}</span>',
                    html,
                )


@pytest.mark.parametrize(
    ("votes", "at", "text"),
    [((54, 96, 0), 50.0, "75"), ((76, 74, 0), 50.0, "75"), ((76, 73, 1), 49.7, "74")],
)
def test_the_majority_line_stands_at_half_of_the_votes_cast(votes, at, text):
    vote = dict(zip(("for", "against", "not_participating"), votes))
    vote |= {"title": "Motie", "date": "", "outcome": "rejected", "seats": True}
    vote["parties"] = [{"party": "A", **vote}]
    c = chart(vote)
    assert (c["majority_at"], str(c["majority"])) == (at, text)

    async def agent(messages, language):
        yield {"type": "text", "text": "Rejected.[1]"}
        yield {"type": "sources", "sources": fake_agent.VOTE_SOURCES, "votes": [vote]}
        yield {"type": "done", "request_id": "r"}

    html = TestClient(make_app(agent=agent)).post("/en/chat", data={"q": "?"}).text
    assert f'<span class="majority" style="left:{at}%"></span>' in html
    assert f"Majority: more than {text} votes." in html
    assert "<figcaption" in html  # the chat's chart keeps its caption


def test_a_dutch_vote_has_no_abstain_segment():
    _, html = vote_page("by-party", "nl")
    assert 'class="abstain"' not in html


def test_vote_chart_in_english_marks_the_dutch_title():
    _, html = vote_page("by-party", "en")
    assert "Rejected" in html and "54 for, 96 against." in html
    assert '<span lang="nl">Motie van het lid Goudzwaard' in html


def test_cited_votes_takes_only_cited_ones_and_get_vote_over_search_votes():
    def record(n: int) -> dict:
        return {"url": f"https://www.tweedekamer.nl/{n}", "identifier": f"Besluit({n})"}

    numbered = {n: record(n) for n in (1, 2, 3, 4)}
    # search_votes gives vote a the motion paper (4) as its source; get_vote lists it second
    found = {
        "vote_id": "a",
        "source": 4,
        "for": 80,
        "against": 70,
        "outcome": "adopted",
    }
    other = {"vote_id": "b", "source": 2, "for": 1, "against": 149}
    full = {
        "vote_id": "a", "source": 3, "method": "by_party",
        "sources": [{"n": 3, **record(3)}, {"n": 4, **record(4)}],
        "totals": {"for": 80, "against": 70, "not_participating": 0},
        "parties": [{"party": "X", "seats": 80, "position": "for"},
                    {"party": "Y", "seats": 70, "position": "against"}],
    }  # fmt: skip
    calls = [
        {"tool": "search_votes", "result": json.dumps({"results": [found, other]})},
        {"tool": "get_vote", "result": json.dumps(full)},
        {"tool": "get_vote", "result": "Error in get_vote: the call failed."},
    ]
    # check() renumbers by first citation: old 3 is the first, so its vote carries 1
    [vote] = cited_votes(calls, numbered, [{"n": 1, **record(3)}])
    assert vote["source"] == 1
    assert vote["parties"][0] == {
        "party": "X",
        "for": 80,
        "against": 0,
        "not_participating": 0,
    }
    # cited only through the paper, the vote still comes from get_vote, with its groups
    [vote] = cited_votes(calls, numbered, [{"n": 1, **record(4)}])
    assert vote["source"] == 1 and len(vote["parties"]) == 2
    both = cited_votes(
        calls[:1], numbered, [{"n": 1, **record(2)}, {"n": 2, **record(4)}]
    )
    assert [(v["source"], v["against"]) for v in both] == [(1, 149), (2, 70)]
    assert cited_votes(calls[:1], numbered, [{"n": 1, **record(9)}]) == []


def test_chat_about_a_vote_shows_its_chart_and_keeps_it_in_the_history(client):
    page = client.post("/nl/chat", data={"q": "Hoe is er gestemd over de motie?"}).text
    assert '<figure class="chart"' in page and "Verworpen" in page
    history = re.search(r'name="history" value="([^"]*)"', page)[1]
    again = client.post(
        "/nl/chat", data={"q": "", "history": html_unescape(history)}
    ).text
    assert again.count('<figure class="chart"') == 2


def test_history_votes_are_cleaned():
    history = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a", "sources": [],
         "votes": [{"title": "<b>", "for": "9", "against": -1, "parties": [{"party": 5}]}] * 5},
    ]  # fmt: skip
    votes = parse_history(json.dumps(history))[1]["votes"]
    assert len(votes) == 3
    assert votes[0]["for"] == 0 and votes[0]["against"] == 0
    assert votes[0]["parties"][0]["party"] == "5"


def test_history_vote_without_seats_drops_a_group_with_an_unknown_position(client):
    forged = {"seats": False, "outcome": "adopted",
              "parties": [{"party": "x", "position": "maybe"},
                          {"party": "y", "position": "for"}]}  # fmt: skip
    history = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a", "sources": [], "votes": [forged]},
    ]
    [vote] = parse_history(json.dumps(history))[1]["votes"]
    assert vote["seats"] is False
    assert vote["parties"] == [{"party": "y", "position": "for"}]
    page = client.post("/nl/chat", data={"q": "", "history": json.dumps(history)})
    assert (
        page.status_code == 200
        and '<tr><th scope="row">y</th><td>voor</td>' in page.text
    )


@pytest.mark.parametrize("lang", ["nl", "en"])
def test_a_senate_vote_without_seats_shows_its_groups_and_no_bars(lang):
    v = json.loads((FILES / "vote-senate-no-seats.json").read_text())
    calls = [{"tool": "get_vote", "result": json.dumps(v)}]
    record = v["sources"][v["source"]]
    [vote] = cited_votes(calls, {v["source"]: record}, [{"n": 1, **record}])
    assert vote["seats"] is False and vote["for"] is None

    async def agent(messages, language):
        yield {"type": "text", "text": "Aangenomen.[1]"}
        yield {"type": "sources", "sources": [{"n": 1, **record}], "votes": [vote]}
        yield {"type": "done", "request_id": "r"}

    page = TestClient(make_app(agent=agent)).post(f"/{lang}/chat", data={"q": "?"}).text
    assert '<figure class="chart"' in page and 'class="bar"' not in page
    assert 'class="legend"' not in page and TEXT[lang]["vote_no_seats"] in page
    word = {
        "for": TEXT[lang]["vote_for"],
        "against": TEXT[lang]["vote_against"],
        "not_participating": TEXT[lang]["vote_absent"],
    }
    for p in v["parties"]:
        row = (
            f'<tr><th scope="row">{p["party"]}</th><td>{word[p["position"]]}</td></tr>'
        )
        assert row in page


def test_the_fake_agent_shows_both_kinds_of_vote_chart(client):
    page = client.post("/en/chat", data={"q": "How did they vote on the motion?"}).text
    assert page.count('<figure class="chart"') == 2
    assert TEXT["en"]["vote_no_seats"] in page


# count_votes charts


def count_page(name: str, lang: str = "nl") -> tuple[dict, str, TestClient]:
    """A recorded count_votes result as the agent hands it on, and the chat page with its
    chart."""
    result = fake_agent.COUNTS[name.replace("-", "_")]
    record = result["sources"][result["source"]]
    calls = [{"tool": "count_votes", "args": {}, "result": json.dumps(result)}]
    counts = cited_counts(calls, {result["source"]: record}, [{"n": 1, **record}])

    async def agent(messages, language):
        yield {"type": "text", "text": "Geteld.[1]"}
        yield {"type": "sources", "sources": [{"n": 1, **record}], "counts": counts}
        yield {"type": "done", "request_id": "r"}

    client = TestClient(make_app(agent=agent))
    return result, client.post(f"/{lang}/chat", data={"q": "?"}).text, client


def number_rows(html: str) -> dict[str, list[str]]:
    """Each table row's header and its number cells, of the first chart table."""
    table = html[html.index("<table>", html.index('class="chart count"')) :]
    table = table[: table.index("</table>")]
    return {
        re.sub(r"<[^>]+>", "", head).strip(): re.findall(
            r'<td class="num">([^<]*)</td>', cells
        )
        for head, cells in re.findall(
            r'<tr><th scope="row">(.*?)</th>(.*?)</tr>', table
        )
    }


def test_parties_chart_shows_each_party_share_and_its_table():
    result, html, _ = count_page("parties")
    rows = number_rows(html)
    for p in result["parties"]:
        assert rows[p["party"]] == [str(p[k]) for k in (
            "for", "against", "split", "not_participating", "took_part", "for_pct",
            "against_pct")]  # fmt: skip
        assert re.search(
            rf'<span>{re.escape(p["party"])}</span><div class="bar"><span class="for" '
            rf'style="width:{p["for_pct"]}%"></span>',
            html,
        )
    first, last = result["parties"][0], result["parties"][-1]
    assert (
        f"{first['party']} stemde het vaakst voor ({first['for_pct']}%), "
        f"{last['party']} het minst vaak ({last['for_pct']}%)." in html
    )
    assert "PRO volgt GroenLinks-PvdA op sinds 10 juni 2026" in html
    # the counted votes, each with its case page
    assert f"De 8 nieuwste van {result['counted']} stemmingen" in html
    for v in result["votes"]:
        url = v["url"].replace("&", "&amp;")
        assert f'<a href="{url}">{v["case_number"]}</a>' in html


def test_agreement_chart_names_the_party_and_skips_it():
    result, html, _ = count_page("agreement")
    assert "Hoe vaak partijen hetzelfde stemden als VVD" in html
    rows = number_rows(html)
    assert "VVD" not in rows
    assert rows["D66"] == ["1341", "1594", "84"]
    assert len(rows) == len(result["agreement"])


def test_over_time_marks_the_periods_with_a_change_of_group():
    result, html, _ = count_page("over-time")
    assert "Hoe vaak PRO voor stemde, per jaar" in html
    marked = re.findall(
        r'<div class="column change">\s*<span class="flag">◆</span>.*?'
        r'<span class="period">(\d+)',
        html,
        re.DOTALL,
    )
    assert marked == ["2023", "2026"]
    rows = number_rows(html)
    assert list(rows) == [
        "2022",
        "2023GroenLinks-PvdA volgt GL en PvdA op",
        "2024",
        "2025",
        "2026PRO volgt GroenLinks-PvdA op",
    ]
    for p, cells in zip(result["periods"], rows.values(), strict=True):
        assert cells == [
            str(p[k]) for k in ("counted", "adopted", "adopted_pct", "for", "for_pct")
        ]


def test_areas_chart_gives_the_committee_names_in_dutch_on_an_english_page():
    result, html, _ = count_page("areas", "en")
    assert "Adopted and rejected by policy area" in html
    first = result["areas"][0]
    assert (
        f'{first["area"]}<span class="visually-hidden">:</span> '
        f'<span class="muted" lang="nl">{first["name"]}</span>'
        in html.replace("&amp;", "&")
    )
    assert "68 votes, bills only, 1 January 2026 to 9 December 2026." in html


def test_history_keeps_a_count_without_its_votes_and_redraws_it():
    _, html, client = count_page("parties")
    history = json.loads(
        html_unescape(re.search(r'name="history" value="([^"]*)"', html)[1])
    )
    [count] = history[1]["counts"]
    assert count["votes"] == [] and count["rows"][0]["party"] == "PRO"
    again = client.post(
        "/nl/chat", data={"q": "?", "history": json.dumps(history)}
    ).text
    assert again.count('<figure class="chart count"') == 2
    assert (
        again.count("<summary>De 8 nieuwste van 40 stemmingen") == 1
    )  # the vote list of the newest only


def test_history_counts_are_cleaned():
    bad_vote = {
        "url": "javascript:alert(1)",
        "title": "x",
        "outcome": "<b>",
        "for": 999,
    }
    forged = [
        {"view": "parties", "counted": 3, "selection": {"query": "<b>", "x": "y"},
         "rows": [{"party": "A", "for_pct": 150, "against_pct": -1, "for": "9"}] * 60,
         "votes": [bad_vote]},
        {"view": "pie", "counted": 3, "rows": [{"party": "A"}]},
        {"view": "areas", "counted": 0, "rows": [{"area": "X"}]},
    ]  # fmt: skip
    [count] = clean_counts(forged)
    assert len(count["rows"]) == 40 and set(count["selection"]) == {"query"}
    assert count["rows"][0]["for_pct"] is None and count["rows"][0]["for"] == 0
    assert count["votes"][0]["url"] == "" and count["votes"][0]["outcome"] == ""
    assert count["votes"][0]["for"] == 0
    assert clean_counts(forged, votes=False)[0]["votes"] == []


@pytest.mark.parametrize(
    ("question", "title"),
    [
        ("Hoe stemden partijen over klimaat in 2026?", "Hoe de partijen stemden"),
        ("Hoe vaak stemde de VVD hetzelfde als D66?", "hetzelfde stemden als VVD"),
        (
            "Hoe stemde PRO over klimaat door de jaren?",
            "Hoe vaak PRO voor stemde, per jaar",
        ),
        (
            "Op welk beleidsterrein zijn de meeste wetten aangenomen?",
            "per beleidsterrein",
        ),
    ],
)
def test_fake_agent_draws_each_count_view(client, question, title):
    page = client.post("/nl/chat", data={"q": question}).text
    assert page.count('<figure class="chart count"') == 1 and title in page
    assert '<figure class="chart"' not in page  # no single-vote chart beside it


def big_turn(n: int, text: str = "a") -> dict:
    """A turn with three counts of 40 rows each, about 20 KB in the history."""
    row = {
        "party": "Groep Markuszower " * 3,
        "took_part": 999,
        "for": 500,
        "against": 499,
        "split": 0,
        "not_participating": 0,
        "for_pct": 50,
        "against_pct": 50,
    }
    count = {"view": "parties", "counted": 999, "selection": {"query": "klimaat"},
             "rows": [row] * 40}  # fmt: skip
    return new_turn(f"q{n}") | {"text": text, "counts": clean_counts([count] * 3)}


def test_history_with_many_charts_keeps_within_the_cap():
    history: list[dict] = []
    for n in range(20):
        history = extended(history, big_turn(n))
        assert len(json.dumps(history)) <= MAX_HISTORY_BYTES
    # all twenty turns stay: the oldest answers lost their charts, never their text
    assert len(history) == 40 and history[0]["content"] == "q0"
    assert history[1]["content"] == "a" and history[1]["counts"] == []
    assert len(history[-1]["counts"]) == 3
    assert parse_history(json.dumps(history)) != []


def test_history_of_long_answers_drops_the_oldest_turns_within_the_cap():
    history: list[dict] = []
    for n in range(20):
        history = extended(history, big_turn(n, "x" * 15_000))
    assert len(json.dumps(history)) <= MAX_HISTORY_BYTES
    assert history[-2]["content"] == "q19" and history[0]["content"] != "q0"
    assert parse_history(json.dumps(history)) != []


def test_a_forged_change_date_is_dropped_and_the_page_renders(client):
    forged = {"view": "over_time", "counted": 1, "rows": [{"period": "2024-Q1"}],
              "changes": [{"date": "x"}, {"date": "2024-02-30x"}]}  # fmt: skip
    assert clean_counts([forged])[0]["changes"] == []
    history = [
        {"role": "user", "content": "q"},
        {"role": "assistant", "content": "a", "sources": [], "counts": [forged]},
    ]
    page = client.post("/nl/chat", data={"q": "", "history": json.dumps(history)})
    assert page.status_code == 200 and '<figure class="chart count"' in page.text


def test_monthly_over_time_scrolls_in_a_focusable_region(client):
    page = client.post(
        "/nl/chat", data={"q": "Hoe stemde de PVV per maand over asiel?"}
    ).text
    assert "Hoe vaak PVV voor stemde, per maand" in page
    assert len(re.findall(r'<div class="column[ a-z-]*">', page)) == 11
    # every columns row is a labelled region a keyboard can reach and scroll
    assert (
        '<div class="columns-wrap" role="region" tabindex="0" '
        'aria-label="Hoe vaak PVV voor stemde, per maand">' in page
    )


def test_a_chart_of_one_party_notes_only_its_own_line_changes(client):
    page = client.post(
        "/nl/chat", data={"q": "Hoe stemde de PVV per maand over asiel?"}
    ).text
    assert "Hoe vaak PVV voor stemde, per maand" in page
    assert (
        "volgt GroenLinks-PvdA" not in page
        and '<div class="column change">' not in page
    )
    # the same count of PRO notes and marks PRO's change in June
    [count] = clean_counts(fake_agent.count_event("over_time_months")["counts"])
    count["selection"]["party"] = "PRO"
    shown = figure(count, "nl")
    assert len(shown["notes"]) == 1 and "PRO volgt GroenLinks-PvdA" in shown["notes"][0]
    assert [c["period"] for c in shown["columns"] if c["change"]] == ["2026-06"]
    # the server takes any case and counts an older name under its newest line
    for asked in ("pro", "GroenLinks-PvdA"):
        count["selection"]["party"] = asked
        assert figure(count, "nl")["notes"] == shown["notes"], asked
    # from GL, the yearly line walks forward to GroenLinks-PvdA and PRO and back to PvdA
    [years] = clean_counts(fake_agent.count_event("over_time")["counts"])
    years["selection"]["party"] = "gl"
    assert len(figure(years, "nl")["notes"]) == 2


@pytest.mark.parametrize(
    ("lang", "summary", "labels"),
    [
        ("nl", ("PRO stemde voor in 100% van de stemmingen in december 2025 en in 50% in "
         "december 2026."), ["dec", "jan", "feb", "mrt"]),
        ("en", ("PRO voted for in 100% of the votes in December 2025 and in 50% in "
         "December 2026."), ["Dec", "Jan", "Feb", "Mar"]),
    ],
)  # fmt: skip
def test_a_year_of_months_is_named_in_words(lang, summary, labels):
    [count] = clean_counts(fake_agent.count_event("over_time_year")["counts"])
    shown = figure(count, lang)
    assert shown["summary"] == summary
    columns = shown["columns"]
    assert len(columns) == 13 and [c["label"] for c in columns[:4]] == labels
    # the year at the start and where it changes
    assert [c["year"] for c in columns[:3]] == [2025, 2026, ""]
    assert columns[0]["words"] == ("december 2025" if lang == "nl" else "December 2025")
    assert period_words("2026-Q2", lang) == "Q2 2026" and period_words("x", lang) == "x"


def test_a_month_without_votes_differs_from_a_month_of_zero_percent():
    _result, html, _ = count_page("over-time-year")
    july, august = re.findall(
        r'<div class="column[^"]*">.*?</div>', html[html.index('class="columns"') :],
        re.DOTALL,
    )[7:9]  # fmt: skip
    assert 'class="column"' in july and '<span class="value">0%</span>' in july
    assert "no-votes" in august and '<span class="value">–</span>' in august
    assert "– geen stemmingen" in html
    rows = number_rows(html)
    assert rows["juli 2026"] == ["1", "0", "0", "0", "0"]
    assert rows["augustus 2026"] == ["0", "0", "–", "0", "–"]


def test_a_vote_with_abstentions_shows_them_in_its_text_and_table():
    vote = {
        "title": "Kritieke geneesmiddelen", "date": "2026-11-25", "outcome": "adopted",
        "seats": True, "for": 592, "against": 35, "abstain": 30, "not_participating": 0,
        "parties": [
            {"party": "Renew", "for": 70, "against": 0, "abstain": 5, "not_participating": 0},
            {"party": "PfE", "for": 40, "against": 30, "abstain": 10, "not_participating": 0},
        ],
    }  # fmt: skip

    async def agent(messages, language):
        yield {"type": "text", "text": "Aangenomen.[1]"}
        yield {"type": "sources", "sources": fake_agent.VOTE_SOURCES, "votes": [vote]}
        yield {"type": "done", "request_id": "r"}

    html = TestClient(make_app(agent=agent)).post("/nl/chat", data={"q": "?"}).text
    assert "592 voor, 35 tegen, 30 onthouden." in html
    assert '<th scope="col" class="num">onthouden</th>' in html
    assert '<td class="num">5</td>' in html
    # a third segment in the totals bar and per group, with its own legend entry
    assert '<span class="abstain">onthouden</span>' in html
    assert '<span class="abstain" style="width:4.6%"></span>' in html
    assert re.search(
        r'<span>PfE</span><div class="bar"><span class="abstain" style="width:[\d.]+%"></span></div><span class="count">10</span>',
        html,
    )
    # a majority is of the votes for and against
    assert chart(clean_votes([vote])[0])["majority"] == (592 + 35) // 2


# --- the public MCP endpoints ----------------------------------------------------------------

TOOLS_CALL = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "x"},
}
TOOLS_LIST = {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}
SSE_REPLY = b'event: message\ndata: {"jsonrpc": "2.0", "id": 1, "result": {}}\n\n'


@pytest.fixture
def upstream(monkeypatch):
    """The internal MCP servers as a fake transport; records each request it gets."""
    monkeypatch.setenv("GOVBOT_LAWS_URL", "http://laws.internal:8001/mcp")
    monkeypatch.setenv("GOVBOT_PUBLIC_LIMIT_HOUR", "2")
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            content=SSE_REPLY,
            headers={"content-type": "text/event-stream", "mcp-session-id": "s1"},
        )

    app = make_app(agent=fake_agent.answer, mcp_transport=httpx.MockTransport(handle))
    return TestClient(app), seen


def test_mcp_forwards_and_streams_sse(upstream):
    client, seen = upstream
    response = client.post(
        "/mcp/laws",
        json=TOOLS_CALL,
        headers={"accept": "application/json, text/event-stream", "cookie": "a=b"},
    )
    assert response.status_code == 200
    assert response.content == SSE_REPLY
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["mcp-session-id"] == "s1"
    assert str(seen[0].url) == "http://laws.internal:8001/mcp"
    assert json.loads(seen[0].content) == TOOLS_CALL
    assert "cookie" not in seen[0].headers


def test_mcp_limit_counts_only_tool_calls(upstream):
    client, seen = upstream
    for _ in range(5):
        assert client.post("/mcp/laws", json=TOOLS_LIST).status_code == 200
    assert client.post("/mcp/laws", json=TOOLS_CALL).status_code == 200
    assert client.post("/mcp/laws", json=TOOLS_CALL).status_code == 200
    over = client.post("/mcp/laws", json=TOOLS_CALL)
    assert over.status_code == 429
    assert over.json()["error"] == "rate_limited"
    assert over.json()["self_hosting"] == "/developers/self-hosting"
    assert 0 < int(over.headers["retry-after"]) <= 3600
    assert len(seen) == 7  # the call over the limit never reaches the server
    # each server counts on its own, and a list call still passes
    assert client.post("/mcp/parliament", json=TOOLS_CALL).status_code == 200
    assert client.post("/mcp/laws", json=TOOLS_LIST).status_code == 200


def test_mcp_council_is_public_only_with_its_url(upstream, monkeypatch):
    client, seen = upstream
    assert client.post("/mcp/council", json=TOOLS_CALL).status_code == 404
    monkeypatch.setenv("GOVBOT_COUNCIL_URL", "http://council.internal:8005/mcp")
    with_council = TestClient(
        make_app(
            agent=fake_agent.answer,
            mcp_transport=httpx.MockTransport(
                lambda r: seen.append(r) or httpx.Response(200)
            ),
        )
    )
    assert with_council.post("/mcp/council", json=TOOLS_CALL).status_code == 200
    assert str(seen[-1].url) == "http://council.internal:8005/mcp"


def test_mcp_unknown_server_and_batch(upstream):
    client, _ = upstream
    assert client.post("/mcp/eu-laws", json=TOOLS_CALL).status_code == 404
    assert client.post("/mcp/laws", json=[TOOLS_CALL] * 3).status_code == 429


def test_limit_wait():
    limit = Limit(2, window=100)
    assert limit.wait("ip", now=0) == 0
    limit.allow("ip", now=0)
    limit.allow("ip", now=10)
    assert limit.wait("ip", now=20) == 80
    assert limit.wait("ip", n=2, now=20) == 90
    assert limit.wait("ip", n=3, now=20) == 100


def test_mcp_refuses_a_body_over_the_cap(upstream):
    from govbot.web.app import MAX_MCP_BODY

    client, seen = upstream
    response = client.post("/mcp/laws", content=b"x" * (MAX_MCP_BODY + 1))
    assert response.status_code == 413
    assert seen == []


def test_mcp_closes_the_upstream_when_the_visitor_hangs_up(monkeypatch):
    import anyio

    closed = []

    class Endless(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield SSE_REPLY
            await anyio.sleep(60)  # a server that keeps the stream open
            yield SSE_REPLY

        async def aclose(self):
            closed.append(True)

    def handle(request):
        return httpx.Response(
            200, stream=Endless(), headers={"content-type": "text/event-stream"}
        )

    monkeypatch.setenv("GOVBOT_LAWS_URL", "http://laws.internal:8001/mcp")
    app = make_app(agent=fake_agent.answer, mcp_transport=httpx.MockTransport(handle))
    sent, body = [], json.dumps(TOOLS_LIST).encode()
    messages = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        if messages:
            return messages.pop(0)
        while not any(m.get("body") for m in sent):
            await anyio.sleep(0.01)
        return {"type": "http.disconnect"}  # after the first chunk, the visitor goes

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "path": "/mcp/laws",
        "raw_path": b"/mcp/laws",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("1.2.3.4", 1),
        "server": ("testserver", 80),
        "scheme": "http",
        "root_path": "",
    }

    async def run():
        with anyio.fail_after(5):
            await app(scope, receive, send)

    anyio.run(run)
    assert closed == [True]


def test_the_steps_fold_under_the_answer_and_stay_in_the_history(client):
    first = client.post("/nl/chat", data={"q": QUESTION})
    folded = re.search(r'<details class="trail">.*?</details>', first.text, re.DOTALL)[
        0
    ]
    assert "<summary>Zo zocht Govbot (2 stappen)</summary>" in folded
    assert (
        '<li class="done">Zoekt in de wetten naar “privacy” <span class="meta">· 2 gevonden</span></li>'
        in folded
    )
    assert '<li class="done">Leest artikel 10 van de Grondwet</li>' in folded
    final = stream_turn(client, "Nog een vraag")
    history = json.loads(final["history"])
    assert history[1]["steps"] == [
        {"label": "Zoekt in de wetten naar “privacy”", "outcome": "2 gevonden"},
        {"label": "Leest artikel 10 van de Grondwet", "outcome": ""},
    ]
    assert "Zo zocht Govbot (2 stappen)" in final["html"]
    # a reload of the conversation renders the steps on the server
    again = client.post("/nl/chat", data={"history": final["history"]})
    assert again.text.count('<details class="trail">') == 1


def test_one_step_is_one_step_in_the_summary():
    async def one(messages, language):
        yield {
            "type": "step",
            "id": 1,
            "label": "Reads the result of a vote",
        }
        yield {"type": "step_done", "id": 1, "outcome": ""}
        yield {"type": "text", "text": "x"}
        yield {"type": "done", "request_id": "r"}

    response = TestClient(make_app(agent=one)).post("/en/chat", data={"q": "q"})
    assert "<summary>How Govbot searched (1 step)</summary>" in response.text


def test_history_steps_are_cleaned():
    raw = json.dumps(
        [
            {"role": "user", "content": "q"},
            {
                "role": "assistant",
                "content": "a",
                "steps": [
                    {"label": "x" * 500, "outcome": 3, "id": 7},
                    "bad",
                    {"outcome": "o"},
                ]
                * 20,
            },
        ]
    )
    steps = parse_history(raw)[1]["steps"]
    assert len(steps) == 20
    assert steps[0] == {"label": "x" * 200, "outcome": "3"}
