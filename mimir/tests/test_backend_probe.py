"""The readiness probe that gates server startup.

Nothing else runs until ``wait_for_backend`` returns: the WS server does not bind
its port, so a probe that waits on a verdict it already has costs the user the whole
timeout and shows them nothing. These tests pin the two halves of that: what counts
as ready, and what counts as never going to be ready.
"""
from __future__ import annotations

import asyncio
import os
import unittest
from unittest import mock
import queue

import httpx
import pytest

from mimir.client.ui.ws.worker.backend_wait import wait_for_backend
from mimir.tests.support.workers import bare_worker


class _Stub:
    """The only attribute the probe touches on ``self``."""

    def __init__(self) -> None:
        self.out_q: queue.Queue = queue.Queue()

    def messages(self) -> list[dict]:
        out = []
        while not self.out_q.empty():
            out.append(self.out_q.get())
        return out


def _run(stub: _Stub) -> None:
    asyncio.run(wait_for_backend(stub.out_q))


@pytest.fixture
def vllm_env(monkeypatch):
    monkeypatch.setenv("LLM_BACKEND", "vllm")
    monkeypatch.setenv("VLLM_BASE_URL", "https://endpoint.internal")
    # Any real wait would make a failing test hang rather than fail.
    monkeypatch.setenv("MIMIR_BACKEND_TIMEOUT", "0")
    monkeypatch.setenv("MIMIR_BACKEND_POLL_INTERVAL", "0")


def _responder(monkeypatch, handler):
    """Route every probe GET through *handler* (url -> Response, or raises)."""
    asked: list[str] = []

    def _get(self, url, *a, **kw):
        asked.append(str(url))
        return handler(str(url))

    monkeypatch.setattr(httpx.Client, "get", _get)
    return asked


class TestReady:
    def test_the_model_list_answering_is_what_ready_means(self, monkeypatch, vllm_env):
        asked = _responder(monkeypatch, lambda url: httpx.Response(200, json={"data": []}))
        _run(_Stub())
        # The request the agent depends on, not a side door that can differ from it.
        assert asked == ["https://endpoint.internal/v1/models"]

    def test_a_guarded_endpoint_is_up(self, monkeypatch, vllm_env):
        # 401/403 proves the server is answering; the agent's own request carries
        # the key. Treating it as "not ready" would wait out a live endpoint.
        _responder(monkeypatch, lambda url: httpx.Response(403))
        _run(_Stub())

    def test_a_base_url_already_ending_in_v1_is_not_doubled(self, monkeypatch, vllm_env):
        monkeypatch.setenv("VLLM_BASE_URL", "https://endpoint.internal/v1/")
        asked = _responder(monkeypatch, lambda url: httpx.Response(200, json={"data": []}))
        _run(_Stub())
        assert asked == ["https://endpoint.internal/v1/models"]

    def test_health_carries_a_vllm_still_loading_its_weights(self, monkeypatch, vllm_env):
        # A local vLLM answers /health before /v1/models. The fallback exists for
        # exactly that window, so a cold start is not reported as a dead endpoint.
        def handler(url):
            return httpx.Response(200) if url.endswith("/health") else httpx.Response(404)

        asked = _responder(monkeypatch, handler)
        _run(_Stub())
        assert asked == [
            "https://endpoint.internal/v1/models",
            "https://endpoint.internal/health",
        ]


class TestPermanentFailures:
    """Failures that answer the same on the hundredth attempt as on the first."""

    def test_a_refused_certificate_stops_the_wait_and_names_the_remedy(
        self, monkeypatch, vllm_env
    ):
        def handler(url):
            raise httpx.ConnectError(
                "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate"
            )

        _responder(monkeypatch, handler)
        stub = _Stub()
        with pytest.raises(RuntimeError) as exc:
            _run(stub)
        # Waiting cannot add a CA to the trust store, so the message must say what can.
        assert "VLLM_VERIFY_SSL" in str(exc.value)
        assert "did not become ready" not in str(exc.value)

    def test_nothing_served_anywhere_fails_fast(self, monkeypatch, vllm_env):
        _responder(monkeypatch, lambda url: httpx.Response(404))
        with pytest.raises(RuntimeError, match="404"):
            _run(_Stub())


class TestRetried:
    def test_a_server_not_up_yet_is_waited_on(self, monkeypatch, vllm_env):
        # A refused connection is the ordinary cold start: keep waiting, and fail
        # on the timeout rather than declaring the endpoint hopeless.
        def handler(url):
            raise httpx.ConnectError("connection refused")

        _responder(monkeypatch, handler)
        with pytest.raises(RuntimeError, match="did not become ready"):
            _run(_Stub())


class TestReporting:
    def test_the_attempt_is_announced_before_the_first_request(self, monkeypatch, vllm_env):
        _responder(monkeypatch, lambda url: httpx.Response(200, json={"data": []}))
        stub = _Stub()
        _run(stub)
        said = stub.messages()
        # During startup the WS port is not bound, so this also goes to stdout —
        # what the output channel shows while the user waits.
        assert said[0]["phase"] == "waiting"
        assert "https://endpoint.internal/v1/models" in said[0]["url"]
        assert any(m["phase"] == "ready" for m in said)


class TestOtherBackends:
    def test_ollama_is_asked_for_its_tags(self, monkeypatch):
        monkeypatch.setenv("LLM_BACKEND", "ollama")
        monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")
        monkeypatch.setenv("MIMIR_BACKEND_TIMEOUT", "0")
        monkeypatch.setenv("MIMIR_BACKEND_POLL_INTERVAL", "0")
        asked = _responder(monkeypatch, lambda url: httpx.Response(200, json={"models": []}))
        _run(_Stub())
        assert asked == ["http://127.0.0.1:11434/api/tags"]

    def test_ray_is_asked_for_its_model_list_and_has_no_health_fallback(
        self, monkeypatch
    ):
        # /health belongs to the vLLM engine, not the Serve router: asking it behind
        # a route only spends a round-trip on a 404.
        monkeypatch.setenv("LLM_BACKEND", "ray")
        monkeypatch.setenv("RAY_BASE_URL", "http://head:8000/llm")
        monkeypatch.setenv("MIMIR_BACKEND_TIMEOUT", "0")
        monkeypatch.setenv("MIMIR_BACKEND_POLL_INTERVAL", "0")
        asked = _responder(monkeypatch, lambda url: httpx.Response(404))
        with pytest.raises(RuntimeError):
            _run(_Stub())
        assert asked == ["http://head:8000/llm/v1/models"]


class TestHostedBackends:
    def test_a_hosted_api_is_not_waited_on(self, monkeypatch):
        # It fell into the Ollama branch, and waited the whole timeout on a localhost
        # Ollama that was never going to answer.
        monkeypatch.setenv("LLM_BACKEND", "anthropic")
        monkeypatch.setenv("MIMIR_BACKEND_TIMEOUT", "0")
        asked = _responder(monkeypatch, lambda url: httpx.Response(500))
        _run(_Stub())
        assert asked == []


def test_a_second_conversation_does_not_wait_on_the_backend_again(monkeypatch):
    # The backend belongs to the server: a new conversation's agent re-probing it showed
    # "waiting for the LLM backend" again on an endpoint already known to be up.
    from mimir.client import agent_core
    from mimir.client.ui.ws.worker import worker as ws_worker

    monkeypatch.setattr(ws_worker, "_backend_seen_up", False)
    probes: list[int] = []

    async def _probe(out_q):
        probes.append(1)

    monkeypatch.setattr(ws_worker, "wait_for_backend", _probe)

    class _NoAgent:
        def __init__(self, *a, **kw):
            raise RuntimeError("past the probe")

    monkeypatch.setattr(agent_core, "MimirAgent", _NoAgent)
    for sid in ("s1", "s2"):
        worker = bare_worker("m", sid)
        asyncio.run(worker._setup())
    assert probes == [1]


class TlsVerificationDefaultTests(unittest.TestCase):
    """Unverified, an endpoint's key and prompts go to whoever answers in its place."""

    def test_verified_unless_turned_off(self) -> None:
        import ssl
        from mimir.shared.tls import endpoint_verify
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VLLM_VERIFY_SSL", None)
            # A context, not True: httpx built with trust_env=False ignores SSL_CERT_FILE.
            self.assertIsInstance(endpoint_verify(), ssl.SSLContext)
            for off in ("0", "false", "off", "no"):
                os.environ["VLLM_VERIFY_SSL"] = off
                self.assertIs(endpoint_verify(), False, off)

    def test_the_site_ca_is_trusted_beside_the_usual_roots(self) -> None:
        import ssl
        import tempfile
        import certifi
        from mimir.shared import tls
        # A real CA certificate, taken from the usual roots, stands in for a site's own.
        with open(certifi.where(), encoding="ascii") as f:
            first = f.read().split("-----END CERTIFICATE-----")[0] + "-----END CERTIFICATE-----\n"
        site = tempfile.NamedTemporaryFile("w", suffix=".pem", delete=False)
        site.write(first[first.index("-----BEGIN"):])
        site.close()
        with mock.patch.dict(os.environ, {"MIMIR_CA_BUNDLE": site.name,
                                          "SSL_CERT_FILE": "/nowhere.pem"}):
            self.assertEqual(tls.ca_bundle(), site.name)
            self.assertIsInstance(tls.ssl_context(), ssl.SSLContext)
        with mock.patch.dict(os.environ, {"MIMIR_CA_BUNDLE": "/nowhere.pem",
                                          "SSL_CERT_FILE": site.name}):
            self.assertEqual(tls.ca_bundle(), site.name)
