"""Turn Notes' HTML into plain text, and build small HTML snippets safely."""

from __future__ import annotations

import html
import re

_BLOCK = re.compile(r"<br\s*/?>|</div>|</p>|</li>|</h[1-6]>|</tr>", re.I)
_TAG = re.compile(r"<[^>]+>")


def html_to_text(s: str) -> str:
    s = _BLOCK.sub("\n", s or "")
    s = _TAG.sub("", s)
    s = html.unescape(s).replace("\xa0", " ")
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def first_line(s: str) -> str:
    for line in html_to_text(s).splitlines():
        if line.strip():
            return line.strip()
    return ""


def para(text: str) -> str:
    return f"<div>{html.escape(text)}</div>"


def heading(text: str) -> str:
    return f"<div><h1>{html.escape(text)}</h1></div>"
