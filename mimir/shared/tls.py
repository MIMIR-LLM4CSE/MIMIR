"""How MIMIR verifies the TLS of the servers it talks to: on, against the CA a site names.

A site behind a private CA (an internal vLLM endpoint, a proxy that intercepts TLS) names
its CA file in ``MIMIR_CA_BUNDLE``, else ``SSL_CERT_FILE``; it is trusted beside the usual
roots. ``VLLM_VERIFY_SSL=0`` turns verification off for the model endpoint, the last
resort: unverified, its key and every prompt go to whoever answers in its place.
"""
from __future__ import annotations

import os
import ssl
from typing import Any

CA_BUNDLE_ENV = "MIMIR_CA_BUNDLE"


def ca_bundle() -> str:
    """The CA file the site names, or "" (a named file that does not exist counts as none)."""
    for name in (CA_BUNDLE_ENV, "SSL_CERT_FILE"):
        path = os.environ.get(name, "").strip()
        if path and os.path.isfile(os.path.expanduser(path)):
            return os.path.expanduser(path)
    return ""


def ssl_context() -> ssl.SSLContext:
    """A verifying context: the usual roots, and the site's CA when it names one."""
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    bundle = ca_bundle()
    if bundle:
        context.load_verify_locations(cafile=bundle)
    return context


def endpoint_verify_enabled() -> bool:
    """Whether TLS to the model endpoint is verified (``VLLM_VERIFY_SSL``, default on)."""
    val = os.environ.get("VLLM_VERIFY_SSL", "1").strip().lower()
    return val not in ("0", "false", "no", "off")


def endpoint_verify() -> Any:
    """httpx's ``verify`` for the model endpoint and the embedder: a context, or False.

    A context rather than ``True``: the clients are built with ``trust_env=False`` (no
    HTTP proxy to the cluster), which also makes httpx ignore ``SSL_CERT_FILE``.
    """
    return ssl_context() if endpoint_verify_enabled() else False
