"""Tests for B22 Telegram formatting normalization, UTF-16 chunking, and prompt guidance."""

from __future__ import annotations

from datetime import UTC, datetime

from tgagent.agent.prompts import build_system_prompt
from tgagent.config.settings import Settings
from tgagent.interfaces.telegram_format import (
    format_telegram_html,
    split_telegram_html,
    utf16_len,
)


class TestTelegramHtmlFormatter:
    def test_converts_gfm_headings_lists_and_rules(self) -> None:
        raw = (
            "### Заголовок раздела\n"
            "## Подраздел\n"
            "---\n"
            "- Первый пункт\n"
            "  - Вложенный пункт\n"
            "* Второй пункт"
        )
        html = format_telegram_html(raw)
        assert "###" not in html
        assert "##" not in html
        assert "---" not in html
        assert "<b>Заголовок раздела</b>" in html
        assert "<b>Подраздел</b>" in html
        assert "• Первый пункт" in html
        assert "  • Вложенный пункт" in html
        assert "• Второй пункт" in html

    def test_converts_code_and_escapes_html_preserving_snake_case(self) -> None:
        raw = (
            "Use `a < b & c` with `my_var_name` and snake_case_ident.\n"
            "```python\n"
            "if x < 10 and y > 0:\n"
            "    print('ok & done')\n"
            "```"
        )
        html = format_telegram_html(raw)
        assert "<code>a &lt; b &amp; c</code>" in html
        assert "snake_case_ident" in html
        assert "<i>" not in html
        assert '<pre><code class="language-python">' in html
        assert "if x &lt; 10 and y &gt; 0:" in html
        assert "print('ok &amp; done')" in html

    def test_converts_emphasis_strike_and_safe_links_only(self) -> None:
        raw = (
            "**bold** and *italic* and ~~strike~~\n"
            "[docs](https://example.com/a?b=1&c=2)\n"
            "[xss](javascript:alert(1))"
        )
        html = format_telegram_html(raw)
        assert "<b>bold</b>" in html
        assert "<i>italic</i>" in html
        assert "<s>strike</s>" in html
        assert '<a href="https://example.com/a?b=1&amp;c=2">docs</a>' in html
        assert "javascript:" not in html

    def test_utf16_chunking_and_balanced_html_tags(self) -> None:
        # Each rocket emoji is 2 UTF-16 code units.
        raw = "<b>" + ("🚀 Привет мир! " * 12) + "</b>"
        chunks = split_telegram_html(raw, limit=60)
        assert len(chunks) >= 2
        for chunk in chunks:
            assert utf16_len(chunk) <= 60
            assert chunk.count("<b>") == chunk.count("</b>")


class TestTelegramPromptGuidance:
    def test_system_prompt_guides_against_commonmark_headers_and_tables(self) -> None:
        prompt = build_system_prompt(Settings(), now=datetime(2026, 12, 9, tzinfo=UTC))
        lowered = prompt.lower()
        assert "telegram" in lowered
        assert "###" in prompt or "heading" in lowered
        assert "table" in lowered
