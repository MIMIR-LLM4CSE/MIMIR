"""Files tests lay down."""
from __future__ import annotations

import os


def write(path: str, text: str) -> None:
    """*text* at *path*, its directory made first."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
