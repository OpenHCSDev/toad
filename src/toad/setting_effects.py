"""What the app does when a declared setting changes."""
from __future__ import annotations
from formbridge.forms.declared_fields import DeclaredField


from toad.client.history import WireView
from toad.client.paging_window import PagingWindow
from toad.client.prompt_composer import PromptSettingEffects
from toad.client.prompt_stack import SettingVisible
from toad.client.view_layout import LayoutFollower
from toad.setting_declarations import AppEffect, Effect, PerFieldEffect


@PerFieldEffect
def visibility(app, field: DeclaredField) -> None:
    for widget in Effect.open_widgets(app, SettingVisible):
        if widget.visibility_setting == field.path.value:
            widget.apply_setting_visibility()
    # A shown or hidden row changes the room the prompt's parts take (the info bar's margin
    # reads the footer): each prompt places its input box again.
    for prompt in Effect.open_widgets(app, PromptSettingEffects):
        prompt.place_input_box()


@Effect
def wheel_scroll_rows(app, field: DeclaredField) -> None:
    app.follow_wheel_scroll_rows()


@Effect
def context_menu(app, field: DeclaredField) -> None:
    app.follow_context_menu()


@Effect
def list_chrome(app, field: DeclaredField) -> None:
    app.follow_list_chrome()


@Effect
def overlays(app, field: DeclaredField) -> None:
    app.follow_overlays()


@Effect
def sidebar_chrome(app, field: DeclaredField) -> None:
    app.follow_sidebar_chrome()


@Effect
def tab_bar(app, field: DeclaredField) -> None:
    app.follow_tab_bar()


@Effect
def history_buffer_viewports(app, field: DeclaredField) -> None:
    for window in Effect.open_widgets(app, PagingWindow):
        window.apply_buffer_viewports()


@Effect
def conversation_layout(app, field: DeclaredField) -> None:
    for widget in Effect.open_widgets(app, LayoutFollower):
        widget.apply_layout_preferences()


@AppEffect
def sidebar_filters(app, field: DeclaredField) -> None:
    # Core lists every thread any channel shows; each channel then lists its own.
    app.coordination_access.update_sidebar_interest()
    app.coordination_access.relist_sidebar()
    # The session tabs append the unread badge `sidebar.unread_counts` draws (`show_session_tabs`).
    app.update_show_sessions()


@Effect
def theme(app, field: DeclaredField) -> None:
    app.follow_theme()


@Effect
def key_mode(app, field: DeclaredField) -> None:
    app.follow_key_mode()


@Effect
def sessions_bar(app, field: DeclaredField) -> None:
    app.update_show_sessions()


@Effect
def blink_title(app, field: DeclaredField) -> None:
    app.input_attention.update()



@Effect
def message_style(app, field: DeclaredField) -> None:
    for view in Effect.open_widgets(app, WireView):
        view.apply_message_style()
