"""Deterministic GFM-to-Telegram HTML formatter and UTF-16-safe chunker.

Telegram's default Telethon ``md`` parser leaves CommonMark headings (``###``),
single-asterisk italics, bullet lists, and horizontal rules as raw symbols or
breaks entities on underscores inside identifiers. Converting model/admin text
to escaped Telegram HTML (``parse_mode="html"``) makes formatting deterministic
and prevents untrusted characters from corrupting entities.
"""

from __future__ import annotations

import html
import re
from collections.abc import Sequence

_FENCE_RE = re.compile(r"```([A-Za-z0-9_+-]*)\r?\n([\s\S]*?)```")
_INLINE_CODE_RE = re.compile(r"`([^`\r\n]+)`")
_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*#*\s*$")
_HR_RE = re.compile(r"^\s*([-*_])(?:\s*\1){2,}\s*$")
_BULLET_RE = re.compile(r"^(\s*)[-*+]\s+(.+)$")
_BLOCKQUOTE_RE = re.compile(r"^&gt;\s?(.*)$")

_BOLD_STAR_RE = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDER_RE = re.compile(r"__(.+?)__")
_STRIKE_RE = re.compile(r"~~(.+?)~~")
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*(?!\s)(.+?)(?<!\s)\*(?!\*)")
_ITALIC_UNDER_RE = re.compile(r"(?<![\w])_(?!\s)(.+?)(?<!\s)_(?![\w])")

_SAFE_LINK_SCHEMES = ("http://", "https://", "tg://")
_PLACEHOLDER_SPLIT_RE = re.compile(r"(\x00(?:CB|IC|LK)\d+\x00)")
_HTML_TOKEN_RE = re.compile(r"(<[^>]+>|&[A-Za-z0-9#]+;|[\s\S])")
_TAG_OPEN_RE = re.compile(r"^<([a-zA-Z0-9]+)(?:\s[^>]*)?>$")
_TAG_CLOSE_RE = re.compile(r"^</([a-zA-Z0-9]+)>$")


def utf16_len(text: str) -> int:
    """Return the length of *text* in UTF-16 code units (Telegram's limit unit)."""
    return len(text.encode("utf-16-le")) // 2


def format_telegram_html(text: str) -> str:
    """Convert CommonMark/GFM *text* into Telegram-compatible HTML."""
    if not text:
        return ""

    code_blocks: list[str] = []
    inline_codes: list[str] = []
    links: list[str] = []

    def _stash_code_block(match: re.Match[str]) -> str:
        lang = match.group(1).strip()
        body = html.escape(match.group(2).rstrip("\r\n"), quote=False)
        if lang:
            rendered = (
                f'<pre><code class="language-{html.escape(lang, quote=True)}">{body}</code></pre>'
            )
        else:
            rendered = f"<pre><code>{body}</code></pre>"
        idx = len(code_blocks)
        code_blocks.append(rendered)
        return f"\x00CB{idx}\x00"

    def _stash_inline_code(match: re.Match[str]) -> str:
        body = html.escape(match.group(1), quote=False)
        idx = len(inline_codes)
        inline_codes.append(f"<code>{body}</code>")
        return f"\x00IC{idx}\x00"

    def _stash_link(match: re.Match[str]) -> str:
        label = html.escape(match.group(1), quote=False)
        url = match.group(2).strip()
        idx = len(links)
        if url.lower().startswith(_SAFE_LINK_SCHEMES):
            links.append(f'<a href="{html.escape(url, quote=True)}">{label}</a>')
        else:
            links.append(label)
        return f"\x00LK{idx}\x00"

    working = _FENCE_RE.sub(_stash_code_block, text)
    working = _INLINE_CODE_RE.sub(_stash_inline_code, working)
    working = _LINK_RE.sub(_stash_link, working)

    # Escape raw HTML characters outside stashed tokens.
    parts = _PLACEHOLDER_SPLIT_RE.split(working)
    escaped_parts = [
        part if _PLACEHOLDER_SPLIT_RE.fullmatch(part) else html.escape(part, quote=False)
        for part in parts
    ]
    working = "".join(escaped_parts)

    out_lines: list[str] = []
    quote_buf: list[str] = []

    def _flush_quote() -> None:
        if quote_buf:
            out_lines.append("<blockquote>" + "\n".join(quote_buf) + "</blockquote>")
            quote_buf.clear()

    for line in working.splitlines():
        if _HR_RE.match(line):
            _flush_quote()
            out_lines.append("")
            continue
        bq_match = _BLOCKQUOTE_RE.match(line)
        if bq_match:
            quote_buf.append(_format_inline(bq_match.group(1)))
            continue
        _flush_quote()
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            out_lines.append(f"<b>{_format_inline(heading_match.group(1))}</b>")
            continue
        bullet_match = _BULLET_RE.match(line)
        if bullet_match:
            indent = bullet_match.group(1)
            out_lines.append(f"{indent}• {_format_inline(bullet_match.group(2))}")
            continue
        out_lines.append(_format_inline(line))

    _flush_quote()
    result = "\n".join(out_lines)

    for idx, rendered in enumerate(links):
        result = result.replace(f"\x00LK{idx}\x00", rendered)
    for idx, rendered in enumerate(inline_codes):
        result = result.replace(f"\x00IC{idx}\x00", rendered)
    for idx, rendered in enumerate(code_blocks):
        result = result.replace(f"\x00CB{idx}\x00", rendered)
    return result


def _format_inline(text: str) -> str:
    """Apply inline emphasis formatting outside stashed placeholders."""
    segments = _PLACEHOLDER_SPLIT_RE.split(text)
    formatted: list[str] = []
    for seg in segments:
        if _PLACEHOLDER_SPLIT_RE.fullmatch(seg):
            formatted.append(seg)
            continue
        seg = _BOLD_STAR_RE.sub(r"<b>\1</b>", seg)
        seg = _BOLD_UNDER_RE.sub(r"<b>\1</b>", seg)
        seg = _STRIKE_RE.sub(r"<s>\1</s>", seg)
        seg = _ITALIC_STAR_RE.sub(r"<i>\1</i>", seg)
        seg = _ITALIC_UNDER_RE.sub(r"<i>\1</i>", seg)
        formatted.append(seg)
    return "".join(formatted)


def _closing_tags(stack: Sequence[tuple[str, str]]) -> str:
    return "".join(f"</{tag}>" for tag, _ in reversed(stack))


def _opening_tags(stack: Sequence[tuple[str, str]]) -> str:
    return "".join(full for _, full in stack)


def split_telegram_html(html_text: str, limit: int = 4096) -> list[str]:
    """Split *html_text* into chunks <= *limit* UTF-16 code units with balanced tags."""
    if limit <= 0:
        return [html_text]
    if utf16_len(html_text) <= limit:
        return [html_text]

    tokens = [tok for tok in _HTML_TOKEN_RE.findall(html_text) if tok]
    chunks: list[str] = []
    idx = 0
    open_stack: list[tuple[str, str]] = []

    while idx < len(tokens):
        prefix = _opening_tags(open_stack)
        buf: list[str] = [prefix] if prefix else []
        buf_u16 = utf16_len(prefix)
        stack = list(open_stack)
        last_break_idx: int | None = None
        last_break_buf_len: int | None = None
        last_break_stack: list[tuple[str, str]] | None = None
        progressed = False

        while idx < len(tokens):
            tok = tokens[idx]
            tok_u16 = utf16_len(tok)
            next_stack = list(stack)
            if tok.startswith("<") and tok.endswith(">"):
                close_m = _TAG_CLOSE_RE.match(tok)
                if close_m:
                    tag_name = close_m.group(1).lower()
                    for pos in range(len(next_stack) - 1, -1, -1):
                        if next_stack[pos][0] == tag_name:
                            next_stack.pop(pos)
                            break
                else:
                    open_m = _TAG_OPEN_RE.match(tok)
                    if open_m and not tok.endswith("/>"):
                        next_stack.append((open_m.group(1).lower(), tok))

            closing_u16 = utf16_len(_closing_tags(next_stack))
            if buf_u16 + tok_u16 + closing_u16 > limit and progressed:
                break

            buf.append(tok)
            buf_u16 += tok_u16
            stack = next_stack
            idx += 1
            progressed = True

            if tok in ("\n", " ") and buf_u16 >= limit // 2:
                last_break_idx = idx
                last_break_buf_len = len(buf)
                last_break_stack = list(stack)

        if idx < len(tokens) and last_break_idx is not None and last_break_buf_len is not None:
            buf = buf[:last_break_buf_len]
            idx = last_break_idx
            stack = last_break_stack if last_break_stack is not None else stack

        chunk_body = "".join(buf).rstrip()
        chunks.append(chunk_body + _closing_tags(stack))
        open_stack = stack

        # Skip leading whitespace on the next chunk.
        while idx < len(tokens) and tokens[idx] in ("\n", " ") and not open_stack:
            idx += 1

    return [c for c in chunks if c] or [""]


def truncate_telegram_html(html_text: str, limit: int) -> str:
    """Truncate *html_text* to fit in *limit* UTF-16 code units, preserving balanced tags."""
    if utf16_len(html_text) <= limit:
        return html_text
    if limit <= 1:
        return "…"[:limit]
    chunks = split_telegram_html(html_text, limit=limit - 1)
    head = chunks[0].rstrip()
    # Insert ellipsis before trailing closing tags so HTML stays valid.
    m = re.search(r"((?:</[a-zA-Z0-9]+>)+)$", head)
    if m:
        split_at = m.start()
        return head[:split_at].rstrip() + "…" + m.group(1)
    return head + "…"
