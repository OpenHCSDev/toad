"""Textual-facing: a wire message's lines wrap at the full width as Rich draws them, and its names stay clickable at every width."""

from dataclasses import replace

from agent_comms.messaging.display_references import ProjectReferences
from agent_comms.messaging.message_page import MessagePageRequest
from agent_comms.messaging.messages import InfoKind, Message
from rich.style import Style
from support.styling import awaits_styling
from textual.app import App

from toad.client.fragment_parts import MessageShown
from toad.client.line_blocks import Divider, OpenTarget, Span, UserRole
from toad.link_click import OpenLineLink
from toad.markdown_links import LinkContext
from toad.message_rows import IrcMessageStyle, MarkdownMessageStyle
from toad.client.notification_status import CheckedNotifications
from toad.textual_colours import ThemedApp
from toad.widgets.rich_line_renderer import RichLineRenderer
from toad.widgets.transcript_lines import (
    LinePreparation,
    NoRows,
    PlainLines,
    TranscriptLinesRenderTask,
)
from toad.widgets.wire_history import WireFragment


class MessageApp(ThemedApp, App):
    pass


def fragment(target, style=IrcMessageStyle()):
    message = Message(sender="explorer-grandchild", target=target,
                      body="payload " * 30 + "\nsecond paragraph [literal markup]", type=InfoKind)
    return WireFragment.of(message, shown=MessageShown(style=style), evidence=None, reader="reader", page=MessagePageRequest.empty)


def theme():
    app = MessageApp()
    app.get_css_variables()
    return app.colours.line_theme


def clicks(rows):
    return {segment.style.meta["@click"] for row in rows for segment in row
            if segment.style is not None and "@click" in segment.style.meta}


def test_rows_fit_the_width_wrap_on_words_and_keep_drawn_names_clickable_at_every_width(tmp_path):
    context = LinkContext(tmp_path, ProjectReferences())
    for target in ("#all", "receiver-with-long-name"):
        shown = fragment(target)
        renderer = RichLineRenderer(theme())
        prepared = TranscriptLinesRenderTask(LinePreparation(shown.line_blocks, renderer.theme), context).execute()
        for width in (80, 36, 120):
            lines = prepared.wrap(width, renderer)
            rows = tuple(lines)
            text = ["".join(segment.text for segment in row) for row in rows]
            assert all(len(line) <= width for line in text), (width, text)
            body = [text[index] for index in shown.text_rows(lines)]
            words = [line.split() for line in body[:-1]]
            assert sum(words, []) == ["payload"] * 30, (width, body)
            assert body[-1].rstrip() == "second paragraph [literal markup]", (width, body)
            names = (shown.message.sender, target)
            drawn = "\n".join(text)
            if width >= 80:
                assert all(name in drawn for name in names), (width, text)
            expected = {OpenLineLink(OpenTarget(name)) for name in names if name in drawn}
            actual = clicks(rows) - {OpenLineLink(shown.details_link), OpenLineLink(shown.collapse_link)}
            assert actual == expected, (width, text, actual, expected)


def test_divider_acquisition_reuses_equal_fades_rewraps_and_repaints_changed_styles() -> None:
    current_theme = theme()
    link = OpenTarget("receiver-with-long-name")
    block = Divider((Span("Sender 界 → receiver-with-long-name", UserRole, link),), UserRole)
    acquired = NoRows().plain(36, RichLineRenderer(current_theme, 36), (block,))
    first = acquired.lines
    assert tuple(first) == RichLineRenderer(current_theme, 36).rows((block,))
    assert OpenLineLink(link) in clicks(first)

    equal_fade = replace(current_theme, styles=dict(current_theme.styles))
    assert acquired.plain(36, RichLineRenderer(equal_fade, 36), (block,)) is acquired
    assert acquired.lines is first
    assert acquired.plain(80, RichLineRenderer(equal_fade, 80), (block,)) is acquired
    assert acquired.lines is not first
    assert tuple(acquired.lines) == RichLineRenderer(equal_fade, 80).rows((block,))

    changed_fade = replace(current_theme, styles={**current_theme.styles, UserRole: Style(color="red")})
    changed = acquired.plain(80, RichLineRenderer(changed_fade, 80), (block,))
    assert changed is not acquired
    assert tuple(changed.lines) == RichLineRenderer(changed_fade, 80).rows((block,))
    assert tuple(changed.lines) != tuple(acquired.lines)
    assert OpenLineLink(link) in clicks(changed.lines)


def test_opening_notification_details_draws_more_rows_than_the_collapsed_message():
    status = CheckedNotifications.from_notifications(())
    for style in (IrcMessageStyle(), MarkdownMessageStyle()):
        shown = fragment("#all", style)
        shown.request_show(MessageShown(style=style, status=status))
        for width in (36, 80):
            lines = PlainLines(width, RichLineRenderer(theme()), shown.line_blocks)
            opened = fragment("#all", style)
            opened.request_show(MessageShown(style=style, status=status, details_open=True))
            taller = PlainLines(width, RichLineRenderer(theme()), opened.line_blocks)
            assert taller.height > lines.height


def test_a_status_change_keeps_the_drawn_rows_until_the_new_rows_arrive(tmp_path):
    """Scrolling exposes a message, its notification status arrives, and the
    reader must not see it rewrap as plain rows before the styled ones return."""
    context = LinkContext(tmp_path, ProjectReferences())
    renderer = RichLineRenderer(theme())
    shown = fragment("#all")
    request = TranscriptLinesRenderTask(LinePreparation(shown.line_blocks, renderer.theme), context)
    drawn = request.execute().wrap(80, renderer)
    assert shown.hold_lines(request, drawn)
    assert shown.lines_for(80, renderer.theme) is drawn

    status = CheckedNotifications.from_notifications(())
    assert shown.request_show(replace(shown.shown, status=status))
    assert awaits_styling(shown.lines_for(80, renderer.theme))
    assert shown.stand_in_lines(80, renderer.theme) is drawn
    assert shown.retains_lines(drawn, renderer.theme)


def test_every_notification_answer_keeps_a_narrow_message_at_one_height():
    """Status arrives after layout, only for messages in view: its answer may
    change the receipt's text but never the message's height, or the rows
    below jump while the reader scrolls."""
    from toad.client.notification_status import (
        UnavailableNotifications,
        UncheckedNotifications,
    )

    statuses = (UncheckedNotifications(), CheckedNotifications.from_notifications(()),
                UnavailableNotifications("could not reach Core " * 8))
    renderer = RichLineRenderer(theme())
    for style in (IrcMessageStyle(), MarkdownMessageStyle()):
        for width in (24, 36, 80):
            heights = set()
            for status in statuses:
                shown = fragment("#all", style)
                shown.request_show(MessageShown(style=style, status=status))
                heights.add(PlainLines(width, renderer, shown.line_blocks).height)
            assert len(heights) == 1, (style, width, heights)


def test_the_bar_marks_the_start_of_every_row_and_never_a_wrap_point(tmp_path):
    """A wrapped body must break at the bar, not splice the next bar into the text.

    A reader saw "He's     \u258cduring well" - the following row's bar landing inside a
    soft-wrapped visual line - and the rest of the body never painted. Both symptoms
    are what an over-wide row does: the terminal wraps it and the next row's prefix
    lands mid-line, while the overflow pushes the remainder out of the painted region.
    """
    context = LinkContext(tmp_path, ProjectReferences())
    renderer = RichLineRenderer(theme())
    shown = fragment("#all")
    prepared = TranscriptLinesRenderTask(LinePreparation(shown.line_blocks, renderer.theme), context).execute()
    for width in (36, 44, 80, 120):
        lines = prepared.wrap(width, renderer)
        rows = tuple(lines)
        bar = next(block.bar.bar_mark for block in shown.line_blocks if hasattr(block, "bar"))
        text = ["".join(segment.text for segment in row) for row in rows]
        body = [text[index] for index in shown.text_rows(lines)]
        if bar:
            for line in body:
                assert line.startswith(bar), (width, line)
                assert bar not in line[len(bar):], (width, line)
        assert all(len(line) <= width for line in text), (width, text)
