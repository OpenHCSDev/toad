"""One syntax and link resolver for line, inline and Textual Markdown views."""

from __future__ import annotations

import re
from abc import abstractmethod
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from threading import local

from agent_comms.messaging.display_references import ReferenceContext
from agent_comms.nominal.field_codec import FieldCodec
from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.token import Token
from metaclass_registry.declared_family import DeclaredFamily
from textual.widget import Widget

from toad.client.line_blocks import LineLink, LinkHref, OpenReference
from toad.file_position import FilePosition
from toad.project_link import ProjectLink
from toad.project_path_owner import ProjectPathOwner
from toad.prompt.extract import RE_MATCH_FILE_PROMPT, extract_paths_from_prompt

# A bare `name.ext` spelling is a path; a number with a unit (`40.1s`, `3.12.0`) or range
# (`4..5`) never is.
_PATH_PATTERN = re.compile(
    r"(?<![\w:/@#])"
    r"(?P<path>(?:(?:~|\.{1,2})?/)?(?:[\w.@+-]+/)+[\w.@+-]+"
    r"|(?!\d+(?:\.\d+)+[A-Za-z]*(?![\w.@+-]))[\w@+-]+(?:\.[\w@+-]+)*\.[A-Za-z0-9][\w+-]*)"
    rf"(?:{FilePosition.pattern})?"
    r"(?![\w/])"
)


@dataclass(frozen=True)
class LinkContext:
    """Original filesystem and Core observation, captured once per render job."""

    root: Path
    references: ReferenceContext

    @classmethod
    async def acquire(cls, widget):
        return await cls.containing(widget).settled_by(widget.app.coordination_access)

    @classmethod
    async def observed(cls, root: Path, access):
        """The names a view of the bus `access` observes links through, beside `root`'s files."""
        references = access.reference_context(str(access.observation.observed().root))
        return await cls(root, references).settled_by(access)

    async def settled_by(self, access):
        """This context with its references read from Core, as every frontend draws with."""
        references = await self.references.acquire_from(partial(access.observation.current_references, access))
        return LinkContext(self.root, references)

    @classmethod
    def containing(cls, widget: Widget):

        owner = ProjectPathOwner.containing(widget)
        return cls(owner.project_root.resolve(), owner.reference_context)

    def current_for(self, widget: Widget):
        if widget.is_attached:
            return self == self.containing(widget)
        return False

    def for_source(self, source):
        return LinkContext(self.root, self.references.for_source(source))

    def matches(self, text: str):
        if not text:
            return []
        has_at = "@" in text
        has_path_sep = "." in text or "/" in text
        has_targets = bool(self.references.targets)
        if not (has_at or has_path_sep or has_targets):
            return []
        candidates = []
        # The composer and ACP builder own the @file grammar. Preserve the
        # complete quoted spelling, including spaces, when linking it here.
        if has_at:
            for path, start, end in extract_paths_from_prompt(text):
                tokens = ProjectLink.file_spelling(self.root, path, search=False).inline_tokens(
                    Token("text", "", 0, content=text[start:end])
                )
                if tokens:
                    candidates.append((start, end, tokens))
        if has_path_sep:
            for match in _PATH_PATTERN.finditer(text):
                matched = match.group()
                tokens = ProjectLink.file_spelling(self.root, matched).inline_tokens(
                    Token("text", "", 0, content=matched)
                )
                if tokens:
                    candidates.append((match.start(), match.end(), tokens))
        if has_targets and not text.isspace():
            for match in self.references.find(text):
                content = Token("text", "", 0, content=text[match.start : match.end])
                tokens = OpenReference(match.reference).inline_tokens(content)
                if tokens:
                    candidates.append((match.start, match.end, tokens))
        if len(candidates) <= 1:
            return candidates
        found = []
        for start, end, tokens in candidates:
            if not any(left < end and start < right for left, right, _ in found):
                found.append((start, end, tokens))
        return sorted(found)

    def exact_match(self, text: str):
        """Match only when the entire `text` span is one link (`CodeInlineTokenRule`),
        skipping interior regex scans and `DisplayReferences.find` walks while preserving
        `matches()` precedence."""
        if not text:
            return []
        length = len(text)
        has_at = "@" in text
        prompt_match = RE_MATCH_FILE_PROMPT.fullmatch(text) if text[0] == "@" else None
        if prompt_match is not None:
            path = prompt_match.group(1) or prompt_match.group(2)
            tokens = ProjectLink.file_spelling(self.root, path, search=False).inline_tokens(
                Token("text", "", 0, content=text)
            )
            if tokens:
                return [(0, length, tokens)]
        has_path_sep = "." in text or "/" in text
        if has_path_sep and _PATH_PATTERN.fullmatch(text) is not None:
            if has_at:
                for path, _start, _end in extract_paths_from_prompt(text):
                    if ProjectLink.file_spelling(self.root, path, search=False).inline_tokens(
                        Token("text", "", 0, content=text)
                    ):
                        return []
            tokens = ProjectLink.file_spelling(self.root, text).inline_tokens(Token("text", "", 0, content=text))
            if tokens:
                return [(0, length, tokens)]
        if self.references.targets and not text.isspace():
            reference = self.references.match_whole(text)
            if reference is not None:
                if has_path_sep or (has_at and prompt_match is None):
                    return [(start, end, tokens) for start, end, tokens in self.matches(text) if (start, end) == (0, length)]
                return [(0, length, OpenReference(reference).inline_tokens(Token("text", "", 0, content=text)))]
        return []


class JoinedLines:
    """Paragraph source lines join with a space, as Markdown draws them."""

    @staticmethod
    def softbreak(token: Token) -> Token:
        return token


class QuotedLines(JoinedLines):
    """Every quoted source line stays its own line, as greentext."""

    @staticmethod
    def softbreak(token: Token) -> Token:
        return Token("hardbreak", "br", 0)


@dataclass(slots=True)
class _ProjectTokens:
    links: LinkContext
    linked: int = 0
    # The innermost open block decides how a source newline inside it is drawn.
    lines: list[type[JoinedLines]] = field(default_factory=lambda: [JoinedLines])


class ProjectTokenRule(DeclaredFamily, affix="TokenRule"):
    @classmethod
    @abstractmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None: ...


class InlineTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        if token.children:
            token.children = renderer.resolve(token.children, _ProjectTokens(context.links, lines=context.lines))
        out.append(token)


class BlockquoteOpenTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        context.lines.append(QuotedLines)
        out.append(token)


class BlockquoteCloseTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        context.lines.pop()
        out.append(token)


class SoftbreakTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        out.append(context.lines[-1].softbreak(token))


class LinkOpenTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        href = str(token.attrGet("href") or "")
        target = ProjectLink.from_href(lambda: context.links.root, href)
        token.attrSet("href", LinkHref.capture(target))
        context.linked += 1
        out.append(token)


class LinkCloseTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        context.linked -= 1
        out.append(token)


class ImageTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        # Images are links to a local preview or an external address, never network fetches.
        href = str(token.attrGet("src") or "")
        content = Token("text", "", 0, content=token.content or Path(href).name or "Image")
        if context.linked:
            out.append(content)
            return
        out.extend(LineLink.inline_tokens(ProjectLink.from_href(lambda: context.links.root, href), content))


class TextTokenRule(ProjectTokenRule):
    @classmethod
    def resolve(
        cls, renderer: ProjectTokenRenderer, token: Token, context: _ProjectTokens, out: list[Token]
    ) -> None:
        if context.linked:
            out.append(token)
            return
        matches = cls.matches(token.content, context.links)
        if not matches:
            out.append(token)
            return
        position = 0
        content = token.content
        for start, end, tokens in matches:
            if start > position:
                out.append(Token(token.type, token.tag, 0, content=content[position:start]))
            # Retain inline-code formatting on both linked and unlinked pieces.
            tokens[1].type, tokens[1].tag = token.type, token.tag
            out.extend(tokens)
            position = end
        if position < len(content):
            out.append(Token(token.type, token.tag, 0, content=content[position:]))

    @staticmethod
    def matches(text: str, links: LinkContext):
        return links.matches(text)


class CodeInlineTokenRule(TextTokenRule):
    """A code span links only when the whole span is a reference: `run file.md` is a command."""

    @staticmethod
    def matches(text: str, links: LinkContext):
        return links.exact_match(text)


class ProjectTokenRenderer:
    def __init__(self):
        self.rules = {FieldCodec.encode(rule): rule for rule in ProjectTokenRule.members_with(ProjectTokenRule)}

    def resolve(self, tokens: list[Token], context: _ProjectTokens):
        result: list[Token] = []
        rules = self.rules
        for token in tokens:
            rule = rules.get(token.type)
            if rule is None:
                result.append(token)
            else:
                rule.resolve(self, token, context, result)
        return result


class _MarkdownParserState(local):
    def __init__(self):
        self.parser = MarkdownIt("gfm-like")
        # Linkify owns written schemes and e-mail addresses. A schemeless spelling such as
        # file.md or declarations.py is a project path first, which TextTokenRule resolves.
        self.parser.linkify.set({"fuzzy_link": False})
        self.parser.validateLink = ProjectLink.opens
        self.resolver = ProjectTokenRenderer()
        self.syntax_rules = tuple(self.parser.core.ruler.getRules(""))


_parser_state = _MarkdownParserState()


def parse_markdown_syntax(source: str, env=None, *, inline: bool = False):
    state = StateCore(source, _parser_state.parser, {} if env is None else env)
    state.inlineMode = inline
    for rule in _parser_state.syntax_rules:
        rule(state)
    return state.tokens


class MessageMarkdownParser:
    def __init__(self, context: LinkContext):
        self.context = context

    def parse(self, source: str, env=None):
        return self.resolve_tokens(parse_markdown_syntax(source, env))

    def parse_inline(self, source: str):
        return self.resolve_tokens(parse_markdown_syntax(source, inline=True))

    def resolve_tokens(self, tokens: list[Token]):
        # Linkify is syntax: resolve its URLs too, before any frontend sees them.
        return _parser_state.resolver.resolve(tokens, _ProjectTokens(self.context))
