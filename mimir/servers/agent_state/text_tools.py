"""Front matter and its YAML scalars, as the agent-state servers write and read them."""
import re

_FRONT_MATTER_RE = re.compile(r"^---\n(.*?)\n---\n?(.*)$", re.DOTALL)
_YAML_RESERVED_WORDS = {
    "true", "false", "null", "yes", "no", "on", "off", "~",
}


def yaml_scalar(value: str) -> str:
    """Render a string as a YAML scalar, quoting it when plain style is unsafe."""
    text = str(value or "").replace("\n", " ").replace("\r", " ").strip()
    if not text:
        return '""'
    needs_quote = (
        text[0] in "-?:,[]{}#&*!|>'\"%@`"
        or ": " in text
        or text.endswith(":")
        or " #" in text
        or text.lower() in _YAML_RESERVED_WORDS
    )
    if needs_quote:
        return "'" + text.replace("'", "''") + "'"
    return text


def yaml_unquote(value: str) -> str:
    """Inverse of :func:`yaml_scalar` for the simple scalars we emit."""
    text = (value or "").strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        inner = text[1:-1]
        return inner.replace("''", "'") if text[0] == "'" else inner
    return text


def split_front_matter(content: str) -> tuple[list[str], str] | None:
    """The front matter lines of *content* and the body below them, None when it has none."""
    m = _FRONT_MATTER_RE.match(content)
    return (m.group(1).splitlines(), m.group(2).strip()) if m else None
