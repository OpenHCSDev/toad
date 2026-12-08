from __future__ import annotations
from abc import ABC, abstractmethod
import re
from typing import Sequence

from rich.text import Text

from textual.reactive import reactive
from textual.content import Content
from textual.highlight import highlight, HighlightTheme, TokenType
from textual.widgets import TextArea

from pygments.token import Token


RE_MATCH_FILE_PROMPT = re.compile(r"(@\S+)|@\"(.*)\"")


class TextualHighlightTheme(HighlightTheme):
    """Contains the style definition for user with the highlight method."""

    STYLES: dict[TokenType, str] = {
        Token.Comment: "$text 60%",
        Token.Error: "$text-error on $error-muted",
        Token.Generic.Strong: "bold",
        Token.Generic.Emph: "italic",
        Token.Generic.Error: "$text-error on $error-muted",
        Token.Generic.Heading: "$text-primary underline",
        Token.Generic.Subheading: "$text-primary",
        Token.Keyword: "$text-accent",
        Token.Keyword.Constant: "bold $text-success 80%",
        Token.Keyword.Namespace: "$text-error",
        Token.Keyword.Type: "bold",
        Token.Literal.Number: "$text-warning",
        Token.Literal.String.Backtick: "$text 60%",
        Token.Literal.String: "$text-success 90%",
        Token.Literal.String.Doc: "$text-success 80% italic",
        Token.Literal.String.Double: "$text-success 90%",
        Token.Name: "$text-primary",
        Token.Name.Attribute: "$text-warning",
        Token.Name.Builtin: "$text-accent",
        Token.Name.Builtin.Pseudo: "italic",
        Token.Name.Class: "$text-warning bold",
        Token.Name.Constant: "$text-error",
        Token.Name.Decorator: "$text-primary bold",
        Token.Name.Entity: "$text",
        Token.Name.Function: "$text-warning underline",
        Token.Name.Function.Magic: "$text-warning underline",
        Token.Name.Tag: "$text-primary bold",
        Token.Name.Variable: "$text-secondary",
        Token.Number: "$text-warning",
        Token.Operator: "bold",
        Token.Operator.Word: "bold $text-error",
        Token.String: "$text-success",
        Token.Whitespace: "",
    }


class HighlightLanguage(ABC):
    """Syntax-highlighting mode for `HighlightedTextArea`."""

    @classmethod
    @abstractmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]: ...


class MarkdownHighlight(HighlightLanguage):
    """Highlight prompt text as Markdown with `@file` references."""

    @classmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]:
        return area.highlight_markdown(text).split("\n", allow_blank=True)[:-1]


class ShellHighlight(HighlightLanguage):
    """Highlight prompt text as a shell command."""

    @classmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]:
        return area.highlight_shell(text).split("\n", allow_blank=True)


class HighlightedTextArea(TextArea):
    highlight_language: reactive[type[HighlightLanguage]] = reactive(lambda: MarkdownHighlight)

    def __init__(
        self,
        text: str = "",
        *,
        disabled: bool = False,
        placeholder: str | Content = "",
    ):
        self._text_cache: dict[int, Text] = {}
        self._highlight_lines: list[Content] | None = None
        super().__init__(
            text,
            disabled=disabled,
            highlight_cursor_line=False,
            placeholder=placeholder,
        )
        self.compact = True

    def _clear_caches(self) -> None:
        self._highlight_lines = None
        self._text_cache.clear()

    def watch_highlight_language(self) -> None:
        self._clear_caches()

    def notify_style_update(self) -> None:
        # Highlighted content resolves its styles when rendered: only the
        # rendered lines depend on CSS, not the (costly) highlighting.
        self._text_cache.clear()
        return super().notify_style_update()

    @property
    def highlight_lines(self) -> Sequence[Content]:
        if self._highlight_lines is None:
            text = self.text
            if text.startswith("/") and "\n" not in text:
                content = self.highlight_slash_command(text)
                self._highlight_lines = [content]
                return self._highlight_lines

            self._highlight_lines = self.highlight_language.highlight_lines(self, text)
        return self._highlight_lines

    def highlight_slash_command(self, text: str) -> Content:
        return Content.styled(text, "$text-success")

    def highlight_markdown(self, text: str) -> Content:
        """Highlight markdown content.

        Args:
            text: Text containing Markdown.

        Returns:
            Highlighted content.
        """
        content = highlight(
            text + "\n```",
            language="markdown",
            theme=TextualHighlightTheme,
        )
        content = content.highlight_regex(RE_MATCH_FILE_PROMPT, style="$primary")
        return content

    def highlight_shell(self, text: str) -> Content:
        """Highlight text with a bash shell command.

        Args:
            text: Text containing shell command.

        Returns:
            Highlighted content.
        """
        content = highlight(text, language="sh")
        return content

    def _build_highlight_map(self) -> None:
        # TextArea rebuilds its derived rows here, in the same call as every load, edit,
        # undo and redo. A Changed message arrives after a paint may already have
        # cached the previous text's line under a key that never changes again.
        self._clear_caches()
        super()._build_highlight_map()

    def invalidate_engine_regions(self, regions) -> None:
        # Engine edits to an editor without a syntax query skip the rebuild above.
        self._clear_caches()
        super().invalidate_engine_regions(regions)

    def get_line(self, line_index: int) -> Text:
        if (cached_line := self._text_cache.get(line_index)) is not None:
            return cached_line.copy()
        try:
            line = self.highlight_lines[line_index]
        except IndexError:
            return Text("", end="", no_wrap=True)
        rendered_line = list(line.render_segments(self.visual_style))
        text = Text.assemble(
            *[(text, style) for text, style, _ in rendered_line],
            end="",
            no_wrap=True,
        )
        self._text_cache[line_index] = text.copy()
        return text
