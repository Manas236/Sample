"""
html_comments.py — strip developer `<!-- ... -->` comments from HTML responses.

**Off unless `STRIP_HTML_COMMENTS=1`.** The templates carry long developer notes
as HTML comments; on a public demo box those are readable through View Source.
This filter removes them from `text/html` responses at the very end of the
request. With the flag unset (the default, and what the test suite runs with)
`install()` registers a hook that returns every response untouched, so the
product and every golden behave exactly as before.

What is left alone:
  * the contents of `<script>`, `<style>`, `<textarea>` and `<pre>` — a `<!--`
    inside them is data, not a comment;
  * IE conditional comments (`<!--[if ...]> ... <![endif]-->` and the
    downlevel-revealed `<!--<![endif]-->`).

The scan is one left-to-right pass over an alternation, so a comment that
mentions `<script>` is removed as a comment, and a `<script>` that contains
`<!--` is kept as a script: whichever opens first wins.

Imports nothing from the application; `app.py` calls `install(app)`.
"""

import os
import re

ENV_FLAG = "STRIP_HTML_COMMENTS"

_TOKEN = re.compile(
    r"(?P<comment><!--.*?-->)"
    r"|(?P<raw><(?P<tag>script|style|textarea|pre)\b[^>]*>.*?</(?P=tag)\s*>)",
    re.S | re.I,
)
_CONDITIONAL = re.compile(r"<!--\s*(?:\[if\b|<!\[endif\])", re.I)


def enabled() -> bool:
    return os.environ.get(ENV_FLAG, "").strip().lower() in ("1", "true", "yes", "on")


def strip_comments(html: str) -> str:
    """`html` with every non-conditional comment outside raw-text elements removed."""
    def _keep_or_drop(m):
        if m.group("comment") is not None and not _CONDITIONAL.match(m.group("comment")):
            return ""
        return m.group(0)
    return _TOKEN.sub(_keep_or_drop, html)


def install(app) -> None:
    @app.after_request
    def _strip_html_comments(response):
        if not enabled():
            return response
        if response.direct_passthrough or response.is_streamed:
            return response
        if response.mimetype != "text/html":
            return response
        body = response.get_data(as_text=True)
        if "<!--" not in body:
            return response
        response.set_data(strip_comments(body))
        return response
