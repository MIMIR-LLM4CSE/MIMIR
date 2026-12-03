"""What a tool sends back: how its payload is rendered for the model, and read again.

The wire format of a result, shared by every layer that builds or reads one — an error
the policy engine refuses a call with is the same shape as one a server returns.
Depends on nothing above it.
"""
from __future__ import annotations

import json
from typing import Any

from ...shared.responses import err


# Payload keys whose value is a block of program text — a file's contents, a run's
# output — rather than a datum.
_TEXT_BLOCK_KEYS = ("content", "stdout", "stderr")
# Names the manifest under, and where the blocks are put back on the way in.
_MANIFEST_KEY = "text_blocks"


def payload_json(payload: Any) -> str:
    """*payload* as the model reads it: one line of JSON. Indentation was 15 to 40 % of a
    result's characters, paid again at every step that reads it back."""
    return json.dumps(payload, ensure_ascii=False)


def _block_marker(name: str) -> str:
    return f"--- {name} ---"


def _render_payload(payload: Any) -> str:
    """Render *payload* as one line of JSON, with program text moved out into blocks.

    Escaped text cannot be copied as an anchor. A manifest of ``{name: length}`` lets
    :func:`parse_tool_payload` put the blocks back exactly.
    """
    if not isinstance(payload, dict):
        return payload_json(payload)
    blocks = {
        key: payload[key] for key in _TEXT_BLOCK_KEYS
        if isinstance(payload.get(key), str) and payload[key]
    }
    if not blocks:
        return payload_json(payload)

    envelope = {k: v for k, v in payload.items() if k not in blocks}
    envelope[_MANIFEST_KEY] = {name: len(text) for name, text in blocks.items()}
    rendered = payload_json(envelope)
    for name, text in blocks.items():
        rendered += f"\n\n{_block_marker(name)}\n{text}"
    return rendered


# How the note in place of an image begins; dispatch says whether it was shown.
PICTURE_NOTE = "an image the tool returned"

# The largest image a result may carry to the model; past it the note says it was left out.
IMAGE_MAX_BYTES = 4_000_000


def normalize_tool_content(result: Any, images: list[dict] | None = None) -> str:
    """Convert an MCP tool result into the text the model reads.

    An image block leaves a note in its place, never its base64; given *images*, the
    image itself is added there (``{media_type, data}``) for a backend that shows it.
    """
    parts: list[str] = []
    for block in result.content:
        if getattr(block, "type", "") == "image" and isinstance(getattr(block, "data", None), str):
            size = len(block.data) * 3 // 4
            kind = getattr(block, "mimeType", "") or "image"
            if images is not None and size <= IMAGE_MAX_BYTES:
                images.append({"media_type": kind, "data": block.data})
                parts.append(f"[{PICTURE_NOTE} ({kind}, {size // 1024} kB)]")
            else:
                parts.append(f"[an image ({kind}, {size // 1024} kB) the tool returned, not shown]")
        elif hasattr(block, "text"):
            text = block.text
            try:
                parts.append(_render_payload(json.loads(text)))
            except json.JSONDecodeError:
                parts.append(text)
        else:
            parts.append(str(block))
    return "\n".join(parts)


def truncate_text(text: str, limit: int = 20000) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + "\n... (truncated)"


def json_error_payload(message: str, hint: str = "", **extra: Any) -> str:
    """An error answer as the model reads it, with *message* kept verbatim."""
    return payload_json(err(message, hint, tidy=False, **extra))


def parse_tool_payload(result_text: str) -> dict[str, Any] | None:
    """The leading JSON object of a tool result, with its text blocks put back.

    A result is an envelope, then the blocks named in its manifest, then whatever the
    executor appended. Callers see the payload the server built: the split is a wire
    format for the model's benefit, not a change to the contract they read.
    """
    try:
        payload, end = json.JSONDecoder().raw_decode(result_text.lstrip())
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    manifest = payload.pop(_MANIFEST_KEY, None)
    if isinstance(manifest, dict):
        _restore_text_blocks(payload, manifest, result_text.lstrip()[end:])
    return payload


def _restore_text_blocks(payload: dict, manifest: dict, tail: str) -> None:
    """Slice *tail* back into the named blocks, by length from each marker."""
    cursor = 0
    for name, length in manifest.items():
        if not isinstance(length, int) or length < 0:
            continue
        marker = tail.find(_block_marker(name), cursor)
        if marker < 0:
            continue
        start = marker + len(_block_marker(name)) + 1  # past the marker's newline
        payload[name] = tail[start:start + length]
        cursor = start + length
