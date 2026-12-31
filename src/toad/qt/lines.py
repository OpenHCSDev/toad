"""Toad's line blocks as Qt rich text: the blocks RichLineRenderer paints for Textual,
in the same roles and the same theme colours, through the same `LineBlockPainter` contract."""

from __future__ import annotations
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette

from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import lru_cache
from html import escape

from markdown_it import MarkdownIt
from metaclass_registry.mro_dispatch import handles
from pygments.lexer import Lexer
from pygments.lexers import find_lexer_class_by_name
from pygments.token import _TokenType
from pygments.util import ClassNotFound
from PySide6.QtWidgets import QFrame, QWidget
from rich.cells import cell_len
from rich.style import Style
from rich.syntax import ANSI_DARK, ANSI_LIGHT
from toad.client import platform as toad_platform
from toad.client.chrome_settings import (
    ListChromeSettings,
    OverlayChromeSettings,
    SidebarChromeSettings,
)
from toad.client.rich_text_body import RichTextBody, palette_colour
from toad.client.theme_tones import ScrollbarTones
from pyqt_reactive.widgets.layout_metrics import scaled_px
from ui_theme.colour import require_terminal_palette
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    ColourScheme,
    FloatHoverToneColour,
    FloatToneColour,
    ForegroundColour,
    MutedColour,
    RuleColour,
    ThemeColour,
)

from toad.client.line_blocks import (
    Body,
    CELL_SUMMARY_FIT,
    Divider,
    Gap,
    LineBlock,
    LineLink,
    LineRole,
    MarkdownBody,
    MutedRole,
    NoLink,
    Span,
    SpanColumns,
    Spans,
    Summary,
    SummaryFit,
    SurfaceBlock,
)
from toad.client.line_painting import LineBlockPainter, LinkPresentation
from toad.markdown_links import LinkContext, MessageMarkdownParser
from toad.message_rows import CellRoom, DIVIDER_TIME, WireBody
from toad.patch import (
    DiffSettings,
    NoPatchCell,
    Patch,
    PatchCell,
    PatchRowPainter,
    PatchRows,
    PlainLexer,
)


@lru_cache(maxsize=128)
def _lexer_class_by_name(language: str) -> type[Lexer | PlainLexer]:
    try:
        return find_lexer_class_by_name(language)
    except ClassNotFound:
        return PlainLexer


class QtLinkMarkup(LinkPresentation[tuple[str, str]]):
    """The anchor around linked text, as Textual's `LinkStyle` gives it a click action."""

    @handles(LineLink)
    def linked(self, link: LineLink, colour: str) -> tuple[str, str]:
        return f'<a href="{escape(link.encoded_href)}" style="color:{colour};text-decoration:{link.css_text_decoration}">', "</a>"

    @handles(NoLink)
    def plain(self, link: NoLink, colour: str) -> tuple[str, str]:
        return "", ""


QT_LINK_MARKUP = QtLinkMarkup()


class ScaledThemeSurface:
    """A Qt chrome surface painted from `QtLineRenderer` at UI zoom ``scale``."""

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        raise NotImplementedError


class QtLineRenderer(LineBlockPainter[str]):
    """Each shared block as a fragment of Qt rich text; Markdown through the shared parser."""

    def __init__(
        self,
        scheme: ColourScheme,
        links: LinkContext,
        diff: DiffSettings,
        list_chrome: ListChromeSettings = ListChromeSettings(),
        overlays: OverlayChromeSettings = OverlayChromeSettings(),
        sidebar_chrome: SidebarChromeSettings = SidebarChromeSettings(),
    ) -> None:
        self.links = links
        self.list_chrome = list_chrome
        self.overlays = overlays
        self.sidebar_chrome = sidebar_chrome
        self.followers: list[Callable[[], None]] = []
        """What repaints when this renderer's scheme, diff marks, or list chrome change (`follows_theme`)."""
        # HTML emission only; MessageMarkdownParser owns token parsing and linkify, so
        # skip eager LinkifyIt regex compilation inside this emission-only renderer.
        self.markdown = MarkdownIt("gfm-like", {"breaks": True, "linkify": False, "highlight": self.highlight})
        self.markdown.renderer.rules["link_open"] = self.link_open
        self._bind_palette(scheme, diff)
        self.width = 1
        self.summary_fit: SummaryFit = CELL_SUMMARY_FIT

    def _bind_palette(self, scheme: ColourScheme, diff: DiffSettings) -> None:
        self.scheme = scheme
        self.diff = diff
        self.terminal = scheme.terminal.resolve(require_terminal_palette)
        # Toad draws code in the terminal palette through Rich's ANSI syntax theme.
        self.syntax = ANSI_DARK if scheme.dark else ANSI_LIGHT
        self._token_attrs: dict[_TokenType, tuple[str | None, bool, bool, bool]] = {}
        self._patch_backgrounds: dict[type[LineRole], str] = {}

    def follow(self, scheme: ColourScheme, diff: DiffSettings) -> None:
        """Draw under this scheme with these diff settings from now on (`ui.theme`, `diff`).
        The app's renderer is the one its widgets hold; a preparation already on the pool
        keeps the copy it was handed (`bound`)."""
        if scheme == self.scheme and diff == self.diff:
            return
        self._bind_palette(scheme, diff)
        for repaint in tuple(self.followers):
            repaint()

    def follow_list_chrome(self, list_chrome: ListChromeSettings) -> None:
        """Update `ui.list_chrome` settings and repaint every subscribed Qt widget live."""
        if list_chrome == self.list_chrome:
            return
        self.list_chrome = list_chrome
        for repaint in tuple(self.followers):
            repaint()

    def follow_overlays(self, overlays: OverlayChromeSettings) -> None:
        """Update `ui.overlays` settings and repaint every subscribed Qt widget live."""
        if overlays == self.overlays:
            return
        self.overlays = overlays
        for repaint in tuple(self.followers):
            repaint()

    def follow_sidebar_chrome(self, sidebar_chrome: SidebarChromeSettings) -> None:
        """Update `ui.sidebar_chrome` settings and repaint every subscribed Qt widget live."""
        if sidebar_chrome == self.sidebar_chrome:
            return
        self.sidebar_chrome = sidebar_chrome
        for repaint in tuple(self.followers):
            repaint()

    @handles(SurfaceBlock)
    def live_surface(self, block: SurfaceBlock) -> str:
        """The document opens this structured slot; workers emit no replacement text."""
        return ""

    @staticmethod
    def apply_sheet(widget: QWidget, sheet: str) -> None:
        """Give ``widget`` this style sheet. Qt repolishes a widget and asks its parents to
        lay out again on every `setStyleSheet`, even with the sheet it already has, so a
        line restyled on each status update or focus change re-laid out the composer each
        time; an unchanged sheet now costs nothing."""
        if widget.styleSheet() != sheet:
            widget.setStyleSheet(sheet)

    @staticmethod
    def apply_palette(
        widget: QWidget,
        roles: Mapping[QPalette.ColorRole, QColor | str],
    ) -> None:
        """Apply one or more colour roles to ``widget``'s palette."""
        palette = widget.palette()
        for role, colour in roles.items():
            palette.setColor(role, QColor(colour))
        widget.setPalette(palette)

    def themed(self, widget: QWidget, paint: Callable[[], None]) -> None:
        """``paint`` draws ``widget``'s own colours from this renderer's scheme: now, and
        again each time the scheme changes. Colours set once keep the scheme they were
        built in."""
        paint()
        self.follows_theme(widget, paint)

    def follows_theme(self, widget: QWidget, repaint: Callable[[], None]) -> None:
        """``repaint`` runs each time `ui.theme` or the `diff` settings change this renderer
        (`follow`), until ``widget`` goes."""
        self.followers.append(repaint)
        widget.destroyed.connect(lambda: self.followers.remove(repaint))

    def bound(self, **fields) -> QtLineRenderer:
        """An independent data renderer for one preparation.

        Constructing it from declarations instead of copying the live renderer keeps
        followers, widgets and Markdown parser state out of the process boundary.
        """
        bound = type(self)(
            self.scheme,
            self.links,
            self.diff,
            self.list_chrome,
            self.overlays,
            self.sidebar_chrome,
        )
        bound.__dict__.update(fields)
        return bound

    def at_width(self, width: int, *, summary_fit: SummaryFit = CELL_SUMMARY_FIT) -> QtLineRenderer:
        """Draw at this many monospace cells, optionally fitting `Summary` rows to exact pixels.
        Reuses the palette-bound `MarkdownIt` renderer and token-attribute cache without
        recompiling parser state."""
        view = object.__new__(type(self))
        view.links = self.links
        view.list_chrome = self.list_chrome
        view.overlays = self.overlays
        view.sidebar_chrome = self.sidebar_chrome
        view.followers = []
        view.markdown = self.markdown
        view.scheme = self.scheme
        view.diff = self.diff
        view.terminal = self.terminal
        view.syntax = self.syntax
        view._token_attrs = self._token_attrs
        view._patch_backgrounds = self._patch_backgrounds
        view.width = max(1, width)
        view.summary_fit = summary_fit
        return view

    def with_links(self, links: LinkContext) -> QtLineRenderer:
        return self.bound(links=links)

    def token_style(self, token: _TokenType) -> Style:
        """The nearest declared ancestor's style: Rich's theme names token families."""
        return next((self.syntax[kind] for kind in (token, *token.split()[::-1]) if kind in self.syntax), Style())

    def _style_attrs(self, style: Style) -> tuple[str | None, bool, bool, bool]:
        return (
            palette_colour(style, self.terminal.ansi),
            bool(style.bold),
            bool(style.italic),
            bool(style.underline),
        )

    def _token_style_attrs(self, token: _TokenType) -> tuple[str | None, bool, bool, bool]:
        attrs = self._token_attrs.get(token)
        if attrs is None:
            attrs = self._style_attrs(self.token_style(token))
            self._token_attrs[token] = attrs
        return attrs

    @staticmethod
    def _wrap_attrs(text: str, attrs: tuple[str | None, bool, bool, bool]) -> str:
        """Emit Qt HTML tags (`<font color>`, `<b>`, `<i>`, `<u>`) instead of `<span style=...>`
        so `QTextDocument.setHtml` bypasses `QCss::Parser::parse()` (~3x faster document builds
        and eliminates 53% of `setHtml` CPU + allocator churn on Android)."""
        colour, bold, italic, underline = attrs
        inner = escape(text)
        if bold:
            inner = f"<b>{inner}</b>"
        if italic:
            inner = f"<i>{inner}</i>"
        if underline:
            inner = f"<u>{inner}</u>"
        return f'<font color="{colour}">{inner}</font>' if colour is not None else inner

    def _merged_runs(self, items) -> str:
        """Coalesce adjacent tokens/segments sharing identical styling into one HTML run."""
        parts: list[str] = []
        current_attrs: tuple[str | None, bool, bool, bool] | None = None
        buf: list[str] = []
        for attrs, text in items:
            if not text:
                continue
            if attrs == current_attrs:
                buf.append(text)
            else:
                if buf and current_attrs is not None:
                    parts.append(self._wrap_attrs("".join(buf), current_attrs))
                current_attrs = attrs
                buf = [text]
        if buf and current_attrs is not None:
            parts.append(self._wrap_attrs("".join(buf), current_attrs))
        return "".join(parts)

    def highlight(self, code: str, language: str, attributes: str) -> str:
        """A fenced block in its language's colours, as Toad highlights code; an unknown
        language or a bare fence stays plain."""
        spans = self.code_spans(code, language)
        return f"<pre>{spans}</pre>" if spans else ""

    def code_tokens(self, code: str, lexer: Lexer | PlainLexer) -> str:
        """Code in its language's colours through a render-local lexer."""
        return self._merged_runs(
            (self._token_style_attrs(token), text) for token, text in lexer.get_tokens(code)
        )

    def code_spans(self, code: str, language: str) -> str:
        """Code in its language's colours; "" when the language is unknown."""
        lexer = _lexer_class_by_name(language.lower())(stripnl=False, ensurenl=False)
        return self.code_tokens(code, lexer)

    def colour(self, role: type[LineRole]) -> str:
        return self.theme(role.colour)

    def color_style(self, role: type[LineRole]) -> str:
        """The QSS color declaration for a role, as Qt consumers set it on a widget."""
        return f"color: {self.colour(role)}"

    def colour_style(self, member: type[ThemeColour]) -> str:
        """The QSS color declaration for a `ThemeColour` token."""
        return f"color: {self.theme(member)}"

    def notice_card_sheet(self, background_hex: str, accent_hex: str) -> str:
        """Unified QSS for floating notice cards (`#notice`), driven by `ui.overlays`."""
        cfg = self.overlays
        alpha = round(cfg.notice_border_opacity * 255 / 100)
        border = self.theme_rgba(RuleColour, alpha)
        return (
            f"#notice {{ background: {background_hex}; border: 1px solid {border};"
            f" border-left: 3px solid {accent_hex}; border-radius: {cfg.notice_radius}px; }}"
            f"#notice QLabel {{ background: transparent; border: none; }}"
        )

    def pending_card_sheet(self, background_hex: str) -> str:
        """Unified QSS for the floating pending-work card (`#pending`), driven by `ui.overlays`."""
        cfg = self.overlays
        alpha = round(cfg.notice_border_opacity * 255 / 100)
        border = self.theme_rgba(RuleColour, alpha)
        fg = self.theme(ForegroundColour)
        return (
            f"#pending {{ background: {background_hex}; color: {fg};"
            f" border: 1px solid {border}; border-radius: {cfg.notice_radius}px; }}"
            f"#pending QLabel {{ color: {fg}; background: transparent; border: none; }}"
        )

    def combo_box_sheet(
        self,
        selector: str,
        *,
        bg: str,
        fg: str,
        border: str,
        focus_border: str,
        pad_y: int = 4,
        pad_x: int = 8,
        border_w: int = 1,
    ) -> str:
        """Unified QSS for a themed `QComboBox` including its dark popup item list."""
        return (
            f"{selector} {{ background-color: {bg}; color: {fg};"
            f" border: {border_w}px solid {border}; border-radius: 2px;"
            f" padding: {pad_y}px {pad_x}px; }}"
            f"{selector}:focus {{ border: {border_w}px solid {focus_border}; }}"
            + self.item_list_sheet(f"{selector} QAbstractItemView")
        )

    def theme(self, member: type[ThemeColour]) -> str:
        """A theme colour under this scheme, as Toad resolves it."""
        return member.rgb(self.scheme).hex

    def theme_rgba(self, member: type[ThemeColour], alpha: int) -> str:
        """A theme colour with ``alpha`` (0–255) for translucent QSS borders and dividers."""
        rgb = member.rgb(self.scheme)
        return f"rgba({rgb.red}, {rgb.green}, {rgb.blue}, {alpha})"

    def bind_role_color(self, widget: QWidget, role: type[LineRole]) -> None:
        """Bind `widget`'s foreground colour stylesheet to `role` across theme changes."""
        self.themed(widget, lambda: widget.setStyleSheet(self.color_style(role)))

    def scrollbar_sheet(
        self,
        *,
        selector: str = "QScrollBar",
        scale: int = 100,
        fixed_thickness: bool = True,
    ) -> str:
        """Shared scrollbar stylesheet matching Textual's `$scrollbar-*` tokens across Qt."""
        track = self.theme(ScrollbarTones.track_colour)
        thumb = self.theme(ScrollbarTones.thumb_colour)
        hover = self.theme(ScrollbarTones.hover_colour)
        active = self.theme(ScrollbarTones.active_colour)
        cfg = self.overlays
        min_thumb = scaled_px(cfg.scrollbar_min_thumb, scale)
        radius = scaled_px(cfg.scrollbar_radius, scale, minimum=0) if cfg.scrollbar_radius > 0 else 0
        size_qss = ""
        if fixed_thickness:
            thick = scaled_px(cfg.scrollbar_thickness, scale)
            size_qss = (
                f"{selector}:vertical {{ width: {thick}px; }}"
                f"{selector}:horizontal {{ height: {thick}px; }}"
            )
        modality = toad_platform.host.input_modality
        return (
            f"{selector}:vertical, {selector}:horizontal {{"
            f" background-color: {track}; border: none; margin: 0px; }}"
            + size_qss
            + f"{selector}::handle:vertical, {selector}::handle:horizontal {{"
            f" background-color: {thumb}; border: none; border-radius: {radius}px;"
            f" min-width: {min_thumb}px; min-height: {min_thumb}px; }}"
            + modality.hover_rule(
                f"{selector}::handle:vertical:hover, {selector}::handle:horizontal:hover {{"
                f" background-color: {hover}; }}"
            )
            + f"{selector}::handle:vertical:pressed, {selector}::handle:horizontal:pressed {{"
            f" background-color: {active}; }}"
            f"{selector}::add-line:vertical, {selector}::sub-line:vertical,"
            f"{selector}::add-line:horizontal, {selector}::sub-line:horizontal {{"
            f" width: 0px; height: 0px; background-color: {track}; border: none; }}"
            f"{selector}::add-page:vertical, {selector}::sub-page:vertical,"
            f"{selector}::add-page:horizontal, {selector}::sub-page:horizontal {{"
            f" background-color: {track}; border: none; }}"
            f"QAbstractScrollArea::corner {{ background-color: {track}; }}"
        )

    def form_controls_sheet(
        self,
        *,
        button_padding: str = "3px 8px",
    ) -> str:
        """Unified QSS for themed form controls (`QLabel`, checkboxes, radios, inputs, combos, text areas, buttons, scrollbars)."""
        fg = self.theme(ForegroundColour)
        bg = self.theme(BackgroundColour)
        muted = self.theme(MutedColour)
        rule = self.theme(RuleColour)
        accent = self.theme(AccentColour)
        radius = self.list_chrome.border_radius
        plain = (
            f"QPlainTextEdit, QTextEdit {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: {radius}px; padding: 4px 6px; }}"
            f"QPlainTextEdit:focus, QTextEdit:focus {{ border-color: {accent}; }}"
        )
        checkbox = (
            f"QCheckBox {{ spacing: 6px; }}"
            f"QCheckBox::indicator {{ width: 13px; height: 13px; border-radius: 3px;"
            f" border: 1px solid {rule}; background: {bg}; }}"
            f"QCheckBox::indicator:checked {{ border: 1px solid {accent}; background: {accent}; }}"
            f"QCheckBox::indicator:hover {{ border-color: {accent}; }}"
        )
        radio = (
            f"QRadioButton {{ spacing: 6px; }}"
            f"QRadioButton::indicator {{ width: 13px; height: 13px; border-radius: 7px;"
            f" border: 1px solid {rule}; background: {bg}; }}"
            f"QRadioButton::indicator:checked {{ width: 7px; height: 7px; border-radius: 7px;"
            f" border: 4px solid {accent}; background: {bg}; }}"
            f"QRadioButton::indicator:hover {{ border-color: {accent}; }}"
        )
        return (
            f"QLabel, QCheckBox, QRadioButton {{ color: {fg}; background: transparent; }}"
            f"QLabel:disabled, QCheckBox:disabled, QRadioButton:disabled {{ color: {muted}; }}"
            + checkbox
            + radio
            + plain
            + self.combo_box_sheet("QComboBox", bg=bg, fg=fg, border=rule, focus_border=accent)
            + self.line_input_sheet("QLineEdit")
            + self.line_input_sheet("QSpinBox")
            + self.line_input_sheet("QDoubleSpinBox")
            + f"QSpinBox QLineEdit, QDoubleSpinBox QLineEdit {{ background: transparent; color: {fg}; border: none; padding: 0; }}"
            + self.button_sheet(padding=button_padding)
            + self.scrollbar_sheet()
        )

    def bind_inline_dock(self, widget: QFrame, object_name: str) -> None:
        """Configure and style an inline composer/window dock `QFrame` with widget flags,
        frameless chrome, theme float tone, 1px top divider, and hidden initial state."""
        widget.setWindowFlags(Qt.WindowType.Widget)
        widget.setFrameShape(QFrame.Shape.NoFrame)
        widget.setObjectName(object_name)
        widget.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.themed(
            widget,
            lambda: widget.setStyleSheet(
                f"#{object_name} {{ background: {self.theme(FloatToneColour)};"
                f" border: none; border-top: 1px solid {self.theme(RuleColour)}; }}"
                f"QScrollArea, QScrollArea > QWidget > QWidget {{ background: transparent; border: none; }}"
                + self.form_controls_sheet()
            ),
        )
        widget.hide()

    def _chrome_palette(self) -> tuple[str, str, str, str, str, str, str, int]:
        return (
            self.theme(BackgroundColour),
            self.theme(FloatToneColour),
            self.theme(ForegroundColour),
            self.theme(MutedColour),
            self.theme(FloatHoverToneColour),
            self.theme(RuleColour),
            self.theme(AccentColour),
            self.list_chrome.border_radius,
        )

    def line_input_sheet(self, selector: str) -> str:
        """Unified QSS for themed single-line text inputs with readable placeholder ink
        and `AccentColour` focus ring."""
        bg, _, fg, muted, _, rule, accent, radius = self._chrome_palette()
        return (
            f"{selector} {{ background: {bg}; color: {fg}; placeholder-text-color: {muted};"
            f" border: 1px solid {rule}; border-radius: {radius}px; padding: 4px 8px; }}"
            f"{selector}:focus {{ border-color: {accent}; }}"
        )

    def button_sheet(self, *, padding: str = "3px 8px") -> str:
        """Unified QSS for themed `QPushButton` controls with hover, pressed, and disabled states."""
        _, surface, fg, muted, hover, rule, _, radius = self._chrome_palette()
        return (
            f"QPushButton {{ background: {surface}; color: {fg}; border: 1px solid {rule};"
            f" border-radius: {radius}px; padding: {padding}; }}"
            f"QPushButton:hover, QPushButton:pressed {{ background: {hover}; }}"
            f"QPushButton:disabled {{ color: {muted}; }}"
        )

    def item_list_sheet(self, selector: str, *, item_padding: str | None = None) -> str:
        """Unified QSS for themed item lists and trees driven by `ui.list_chrome`."""
        cfg = self.list_chrome
        bg, _, fg, _, hover, rule, accent, radius = self._chrome_palette()
        alpha = round(cfg.separator_opacity * 255 / 100)
        row_rule = self.theme_rgba(RuleColour, alpha)
        pad = item_padding if item_padding is not None else f"{cfg.row_padding}px 8px"
        sep = f" border-bottom: 1px solid {row_rule};" if cfg.row_separators and alpha > 0 else ""
        rail = f" border-left: 2px solid {accent};" if cfg.selection_rail else ""
        return (
            f"{selector} {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: {radius}px; padding: 0; outline: 0; }}"
            f"{selector}::item {{ padding: {pad};{sep} }}"
            f"{selector}::item:hover {{ background: {hover}; }}"
            f"{selector}::item:selected {{ background: {hover}; color: {fg};{rail} }}"
        )

    def table_sheet(self) -> str:
        """Unified QSS for `QTableWidget` and `QHeaderView` driven by `ui.list_chrome`."""
        cfg = self.list_chrome
        bg, surface, fg, muted, hover, rule, _, radius = self._chrome_palette()
        alpha = round(cfg.separator_opacity * 255 / 100)
        grid = self.theme_rgba(RuleColour, alpha) if cfg.row_separators and alpha > 0 else "transparent"
        return (
            f"QTableWidget {{ background: {surface}; color: {fg}; gridline-color: {grid};"
            f" border: 1px solid {rule}; border-radius: {radius}px;"
            f" selection-background-color: {hover}; selection-color: {fg}; }}"
            f"QHeaderView::section {{ background: {bg}; color: {muted}; border: none;"
            f" border-bottom: 1px solid {rule}; padding: {cfg.row_padding}px 6px; font-weight: bold; }}"
        )

    def tab_widget_sheet(self) -> str:
        """Unified QSS for `QTabWidget` panes and `QTabBar` tabs inside dialogs."""
        bg, surface, fg, muted, hover, rule, accent, radius = self._chrome_palette()
        return (
            f"QTabWidget::pane {{ background: {surface}; border: 1px solid {rule};"
            f" border-radius: {radius}px; top: -1px; }}"
            f"QTabBar::tab {{ background: {bg}; color: {muted}; border: 1px solid {rule};"
            f" border-bottom: none; padding: 5px 10px; margin-right: 2px; border-top-left-radius: {radius}px;"
            f" border-top-right-radius: {radius}px; }}"
            f"QTabBar::tab:hover {{ background: {hover}; color: {fg}; }}"
            f"QTabBar::tab:selected {{ background: {surface}; color: {fg};"
            f" border-top: 2px solid {accent}; }}"
        )

    def sidebar_panel_sheet(
        self,
        *,
        header_selector: str = "",
        status_selector: str = "",
        input_selector: str = "",
        list_selector: str = "",
        list_padding: str = "2px 6px",
        text_selector: str = "",
        focus_border_selector: str = "",
        checkable_buttons: bool = False,
    ) -> str:
        """Unified QSS for themed thread-sidebar panels (Changes, Context, Terminal)."""
        bg = self.theme(BackgroundColour)
        fg = self.theme(ForegroundColour)
        muted = self.theme(MutedColour)
        rule = self.theme(RuleColour)
        accent = self.theme(AccentColour)
        parts: list[str] = []
        if header_selector:
            parts.append(f"{header_selector} {{ color: {fg}; font-weight: bold; }}")
        if status_selector:
            parts.append(f"{status_selector} {{ color: {muted}; }}")
        if list_selector:
            parts.append(self.item_list_sheet(list_selector, item_padding=list_padding))
        if text_selector:
            parts.append(
                f"{text_selector} {{ background: {bg}; color: {fg};"
                f" border: 1px solid {rule}; border-radius: {self.list_chrome.border_radius}px; outline: 0; }}"
            )
        if focus_border_selector:
            parts.append(f"{focus_border_selector}:focus {{ border-color: {accent}; }}")
        if input_selector:
            parts.append(self.line_input_sheet(input_selector))
        parts.append(self.button_sheet())
        parts.append(self.scrollbar_sheet())
        parts.append("QSplitter::handle { background: transparent; }"
                     f"QSplitter::handle:hover {{ background: {accent}; }}")
        if checkable_buttons:
            parts.append(f"QPushButton:checked {{ border-color: {accent}; color: {accent}; }}")
        return "".join(parts)

    def styled(self, text: str, role: type[LineRole]) -> str:
        return self._wrap_attrs(text, (self.colour(role), role.bold, role.italic, role.underline))

    def span(self, span: Span, role: type[LineRole]) -> str:
        """A span in a role, inside its link's anchor when it leads somewhere."""
        start, end = QT_LINK_MARKUP.project_value(span.link, self.colour(role))
        return f"{start}{self.styled(span.text, role)}{end}"

    def link_open(self, tokens, index: int, options, env) -> str:
        link = tokens[index].attrs["href"].target
        return QT_LINK_MARKUP.project_value(link, self.colour(QT_LINK_MARKUP.markdown_role))[0]

    def html(self, blocks: tuple[LineBlock, ...]) -> str:
        return "".join(self.project_value(block) for block in blocks)

    def barred(self, text: str, bar: type[LineRole]) -> str:
        """Content behind its accent bar, laid out as flat blocks (`margin-left:11px`) instead
        of a `<table>` so `QTextDocumentLayout` keeps single-pass layout and O(1) per-tile
        `context.clip` block skipping; `QtSurfaceDocument.paint_accent_bars` draws the 3 px
        left stripe from the `-qt-user-state` RGB marker."""
        if not bar.bar_mark:
            return f'<div style="-qt-user-state:0">{text}</div>'
        rgb = bar.colour.rgb(self.scheme)
        bar_state = 1 + ((rgb.red << 16) | (rgb.green << 8) | rgb.blue)
        return f'<div style="margin-left:11px; -qt-user-state:{bar_state}">{text}</div>'

    @handles(Divider)
    def divider(self, block: Divider) -> str:
        """Every row of the title flanked by rules filling the width, as Textual's divider does.
        Each row gets its own full-width table so multi-line headers center every row
        independently and extend the side rules right up to each row's text."""
        room = CellRoom(self.width)
        groups = [row for group in DIVIDER_TIME.project_value(block.timestamp, block.spans, room, block.age)
                  for row in room.wrapped(group)]
        colour = self.colour(block.role)
        left_rule = f'<td valign="middle" style="-qt-user-state:0"><hr style="background-color:{colour};color:{colour}"/></td>'
        right_rule = f'<td valign="middle"><hr style="background-color:{colour};color:{colour}"/></td>'
        return "".join(
            f'<table width="100%" cellspacing="0" cellpadding="0"><tr>'
            f'{left_rule}<td width="1" align="center" valign="middle" style="white-space:pre">'
            f'&nbsp;<b>{self.title(group, block)}</b>&nbsp;</td>{right_rule}</tr></table>'
            for group in groups
        )

    def title(self, spans: tuple[Span, ...], block: Divider) -> str:
        return "".join(self.span(span, span.link.heading_role(span.role, block.role)) for span in spans)

    @handles(Gap)
    def gap(self, block: Gap) -> str:
        return '<p style="-qt-user-state:0">&nbsp;</p>'

    @handles(Summary)
    def summary(self, block: Summary) -> str:
        """One row: the kept spans' room is reserved and the rest elides at the row's end."""
        return ('<p style="white-space:pre; -qt-user-state:0">'
                + "".join(self.span(span, span.role) for span in self.summary_fit.fit(block, self.width))
                + "</p>")

    @handles(SpanColumns)
    def span_columns(self, block: SpanColumns) -> str:
        """Cells flow into columns at the drawing width, wrapping only between whole cells.

        Qt's `QTextDocument` ignores `white-space:pre` on inline `<span>` elements, so using
        `&nbsp;&nbsp;` between cells with ordinary spaces inside them inverted wrapping: Qt
        glued cells together and broke inside `name: Read 20:18` / `name: Sent`. Using
        non-breaking spaces and hyphens inside each cell with `&nbsp; ` between cells keeps
        every `name: status` pair intact and wraps flush-left between pairs."""
        def unbroken(span: Span) -> Span:
            return replace(span, text=span.text.replace(" ", "\u00a0").replace("-", "\u2011"))

        cells = "&nbsp; ".join(
            "".join(self.span(unbroken(span), span.role) for span in cell)
            for cell in block.cells
        )
        return f'<p style="margin-left:{block.indent}ch; -qt-user-state:0">{cells}</p>'

    @handles(Spans)
    def spans(self, block: Spans) -> str:
        return ('<p style="white-space:pre-wrap; -qt-user-state:0">'
                + "".join(self.span(span, span.role) for span in block.spans) + "</p>")

    @handles(WireBody)
    def wire_body(self, block: WireBody) -> str:
        return self.project_value(block.prepared_in(self.links))

    @handles(Body)
    def body(self, block: Body) -> str:
        """Plain text, as written."""
        return self.coloured(f'<p style="white-space:pre-wrap">{escape(block.text)}</p>', block)

    @handles(MarkdownBody)
    def markdown_body(self, block: MarkdownBody) -> str:
        """Markdown or code: the block's own `prepare` hands its Markdown source to `marked`."""
        return block.prepare(self.marked)

    def marked(self, block: Body) -> str:
        """Markdown through the shared parser: paths, @mentions and links resolved."""
        tokens = MessageMarkdownParser(self.links).parse(block.text)
        return self.coloured(self.markdown.renderer.render(tokens, self.markdown.options, {}), block)

    def coloured(self, html: str, block: Body) -> str:
        return self.barred(f'<div style="color:{self.colour(block.role)}">{html}</div>', block.bar)

    @handles(Patch)
    def patch(self, block: Patch) -> str:
        longest = max((cell_len(line.expandtabs(4))
                       for line in (*block.before.values(), *block.after.values())), default=0)
        required = 2 * (longest + block.number_width + 4) + 3
        rows = self.diff.view.rows_at(self.width, required)
        return QtPatchPainter(self, block).table(rows)

    def _patch_background(self, role: type[LineRole]) -> str:
        try:
            return self._patch_backgrounds[role]
        except KeyError:
            rgb = role.colour.rgb(self.scheme)
            background = f"rgba({rgb.red},{rgb.green},{rgb.blue},{role.background_tint:.2f})"
            self._patch_backgrounds[role] = background
            return background

    def patch_line(self, gutter: str, code: str, role: type[LineRole], lexer: Lexer | PlainLexer) -> str:
        """One diff row on its role's tint, its code in its language's colours."""
        return (f'<span style="background-color:{self._patch_background(role)}">{self.styled(gutter, role.gutter())}'
                f'{self.code_tokens(code, lexer) or self.styled(code, role)}</span>\n')

    @handles(RichTextBody)
    def rich_text(self, block: RichTextBody) -> str:
        text = self._merged_runs(
            (self._style_attrs(segment.style or Style()), segment.text) for segment in block.segments
        )
        return self.barred(f'<pre style="color:{self.colour(block.role)}">{text}</pre>', block.bar)


class QtPatchPainter(PatchRowPainter[str]):
    """The shared diff rows drawn as a Qt table, under the same view and wrap declarations as
    Textual: a pane is a cell, a row of panes a table row."""

    def __init__(self, renderer: QtLineRenderer, patch: Patch) -> None:
        self.renderer, self.patch = renderer, patch
        self.lexer = patch.lexer_class()(stripnl=False, ensurenl=False)

    def table(self, rows: PatchRows) -> str:
        white_space = self.renderer.diff.wrap.css_white_space
        gap = self.renderer.styled("…", MutedRole)
        body = rows.gap(self, gap).join(
            "".join(self.row(rows, before, after) for before, after in group)
            for group in self.patch.row_groups(rows))
        title = self.renderer.styled(self.patch.title, MutedRole)
        return (f'<p style="white-space:{white_space}; -qt-user-state:0">{title}</p>'
                f'<table cellspacing="0" cellpadding="0" style="white-space:{white_space}">{body}</table>')

    def paired(self, left: str, right: str) -> str:
        return f"<tr><td>{left}</td><td>{right}</td></tr>"

    def single(self, pane: str) -> str:
        return f"<tr><td>{pane}</td></tr>"

    @handles(PatchCell)
    def line(self, cell: PatchCell, prefix: str) -> str:
        gutter = prefix + self.renderer.diff.marks.prefix(cell.role)
        return self.renderer.patch_line(gutter, cell.selected().expandtabs(4), cell.role, self.lexer)

    @handles(NoPatchCell)
    def absent(self, cell: NoPatchCell, prefix: str) -> str:
        return self.renderer.styled(prefix + self.renderer.diff.marks.prefix(cell.role) + " ", MutedRole)
