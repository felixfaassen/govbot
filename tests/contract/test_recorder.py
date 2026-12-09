"""The fixture recorder keeps only successes and real 404s; anything else fails the run."""

import asyncio

import conftest
import httpx
import pytest
from conftest import FixtureTransport


def _record(tmp_path, answer):
    transport = FixtureTransport(tmp_path, "record")
    transport.real = httpx.MockTransport(answer)

    async def get():
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.get("https://example.org/x")

    return asyncio.run(get())


def _fixtures(tmp_path):
    return list((tmp_path / "fixtures").rglob("*.http"))


@pytest.mark.parametrize("status", [200, 404])
def test_success_and_404_are_recorded(tmp_path, status):
    assert _record(tmp_path, lambda r: httpx.Response(status)).status_code == status
    assert len(_fixtures(tmp_path)) == 1


@pytest.mark.parametrize(
    "answer",
    [
        lambda r: httpx.Response(500),
        lambda r: httpx.Response(429),
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)),
    ],
    ids=["500", "429", "timeout"],
)
def test_failure_is_not_recorded_and_fails_the_run(tmp_path, monkeypatch, answer):
    refused: list[str] = []
    monkeypatch.setattr(conftest, "REFUSED", refused)
    with pytest.raises((RuntimeError, httpx.ReadTimeout)):
        _record(tmp_path, answer)
    assert _fixtures(tmp_path) == []
    assert refused and "example.org/x" in refused[0]
