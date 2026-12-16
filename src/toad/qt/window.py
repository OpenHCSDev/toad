"""The Qt application: the shared client application drawn as Toad's tabs over the
conversations you open, and its sidebar of channels and threads behind the bar above them.

Tabs open, switch and close through the shared SessionNavigation, as Textual's do: a
sidebar row is the shared history route, each tab is the shared conversation entry, and
QtWorkspaceViews draws its view, a Qt ConversationView.
"""

from __future__ import annotations

import asyncio
import os
import traceback
from collections import defaultdict
from collections.abc import Awaitable, Callable, Iterator

import shiboken6
from dataclasses import dataclass
from typing import cast, ClassVar, Never
from functools import partial
from pathlib import Path
from weakref import WeakSet

from agent_comms.execution.launch_runtime import LaunchRuntime
from agent_comms.messaging.message_search_wire import MessageSearchHit
from agent_comms.presentation import NoRevision, ReadState
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import GlobalSettingsScope
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.transport.request import CoreAccess
from pyqt_reactive.forms.declared_form import DeclaredForm
from toad.client.command_palette import (
    CommandPaletteView,
    PaletteItem,
    run_palette_item,
)
from toad.client.input_attention import InputAttention
from toad.client.message_search import MessageSearchView
from toad.client.transfer_forms import ThreadImportForm, TransferForm, WireExportForm
from toad.qt.bus_switcher import QtBusSwitcher
from toad.qt.composer_editor import ComposerEditor
from toad.qt.keymap_screen import QtKeymapScreen
from toad.qt.page import Page, QtNonTranscriptWidget
from toad.qt.metrics import UiGap, scaled_px
from toad.no_worker import UnitFuture, UnitTask
from toad.qt.presented_window import PresentedWindow
from toad.qt.settings_forms import QtSettingsProperties
from toad.qt.sidebar_panels import (
    ChannelActivitySidebar,
    QtSidebarBuses,
)
from toad.qt.sidebar_tree import (
    ConversationRow,
    Sidebar,
)
from toad.qt.team_board_screen import QtTeamBoardScreen
import toad.qt.acp_tab  # noqa: F401 - registers QtNativeSessionEntry on QtSessionEntry
from toad.qt.history_adapter import QtWireHistory
from toad.qt.row_tiles import RowPictures

from PySide6.QtCore import QFileSystemWatcher, QMargins, QPoint, QRect, Qt, QTimer, QUrl, qCritical
from PySide6.QtGui import QColor, QDesktopServices, QFont, QGuiApplication, QKeySequence, QPalette, QScreen, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QScrollBar,
    QScroller,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import ElidedLine
from toad.client.hints import ContextHint, HintHostSurface, PrimaryHint
from toad.workspace_frame import WorkspaceFrame as WorkspaceFrameContract
from toad.widget_actions import OpenContextHintsAction, OpenHintsAction
from toad.client.wire_pages import WireSource
from toad.qt.bus_address import BusAddress
from toad.qt.finger_press import FingerPress
from toad.qt.hints import QtHintOverlay
from toad.qt.session_entry import QtSessionEntry
from toad.qt.switch_toast import QtSwitchToast
from toad.qt.mailbox_view import QtMailboxView
from toad.qt.tap_flash import QtPushButton, QtTextButton
from toad.sidebar_arrangement import CHANNELS_PANEL
from ui_theme.scheme import BackgroundColour, ColourScheme, PrimaryColour
from ui_theme.wal import WalFile
from pyqt_reactive.core.deferred_callback import DeferredCallback, RepeatingCallback
from pyqt_reactive.services.ui_thread_dispatch import UiThreadDispatcher
from pyqt_reactive.theming import ColorScheme, StatusColorRole, ThemeManager

from toad.client.theme_tones import InputPlaceholderToneColour, WorkspaceTabTones

from toad.client.application import ACTIVE_PRESENCE, ApplicationPresence, ClientApplication
from toad.history_jump import JumpsHistory, JumpsToLatest
from ui_theme.clock import AnimationClock
from toad.qt.widget_animation import frame_interval, sync_qt_animation_interval
from toad.client.session_scope import NoConversationView
from toad.client.application_actions import ApplicationAction, MenuActionRun
from toad.client.bus_connect import BusConnectDecision
from toad.client.bus_selection import BusChoice, BusListing, TailnetAnswer
from toad.submission_queue import NoQueueSource, QueueSource
from toad.client.connection import CoreConnection, Observing
from toad.client.transfers import CapturedSource, TransferHost
from toad.client.host import BusOnAnotherRuntime, OperationKind, Severity
from toad.client.pending import PendingWork, ThreadOpening
from toad.client.conversation import ConversationKind
from toad.client.conversation_capabilities import ConversationSource
from toad.client.history import WireView
from toad.client.history_state import TRANSIENT_SOURCE_ERRORS
from toad.client.history_entry import HistorySessionEntry
from toad.application_lifetime import ApplicationStart
from toad.application_outcome import ApplicationOutcome, Closed, QtSucceeded
from toad.client import platform as toad_platform
from toad.client.platform import host
from toad.client.line_blocks import FailureRole, MutedRole
from toad.qt.banner import Banner
from toad.client.welcome import WelcomeLocation
from toad.client.session_scope import NoSessionOrigin, SessionOrigin, SessionScope
from toad.client.tab_identity.kinds import CommsTab
from toad.constants import WELCOME
from toad.core import session_requests
from toad.core.events import CoordinationObserved, ExternalTranscriptChanged, TabHistoryChanged
from toad.launch_binding import AgentBinding, NoAgent
from toad.launch_opening import LaunchOpening, NoLaunchOpening
from toad.navigation_context import NavigationOwner
from toad.session_navigation import TabElement
from toad.client.session_scope import HomeSessionOrigin
from toad.navigation_target import ConversationViewNavigation
from toad.navigation_target import NavigationTarget
from toad.qt.action_shortcuts import ActionKeys
from toad.qt.application_state import settled_states
from toad.qt.composer_strip import PeerThreadStrip
from toad.qt.command_form import WindowCommandOrigin
from toad.qt.composer import ChannelComposer, Composer, MessageComposer
from toad.qt.conversation import QtNavigationConversation
from toad.qt.transcript_fragments import QtWireFragment
from toad.client.menu_entry import MenuEntry, strip_menu_markup as _strip_menu_markup_shared
from toad.qt.menu import QtMenu, platform_input
# Imported at load, not in open_transfer: this declares the Transfer members the shared
# TransferMenuAction lists, so the menu offers Export and Import as Textual's does.
from toad.client.transfers import Transfer
from toad.qt.channel_sort import QtChannelListSort, QtChannelSortControl
from toad.motion import animations_enabled
from toad.qt.name_wave import QtSessionTabBar
from toad.qt.sidebar_panel import QtPanelEntry, QtSidebarPanels, QtSidebarShell
from toad.qt.view_settings import capability_widgets
from toad.qt.theme import offered_schemes
from toad.client.view_layout import LayoutFollower
from agent_comms.messaging.display_references import ProjectReferences
from toad.markdown_links import LinkContext
from toad.qt.float_layer import QtFloatLayer, QtPendingIndicator
from toad.qt.lines import QtLineRenderer
from toad.qt.goal import QtGoalBar
from toad.qt.placement import QtViewActions, ThreadSettingsPane
from toad.qt.side_bar import QtSideBar, QtWorkspaceChrome
from toad.qt.interactive_dialog import QtInteractiveDialog
from toad.qt.question import QtQuestion
from toad.session_host import SessionNavigator, WorkspaceViews
from toad.sidebar_placement import (
    ChannelsSidebarPlacement,
    SidebarPlacement,
    ThreadSidebarPlacement,
)
from toad.work_preparation import PreparationRuntime
from PySide6.QtWidgets import QLayout
from collections.abc import Mapping
from toad.qt.qt_types import (
    as_qwidget,
    hbox,
    populate_list_widget,
    single_shot_timer,
    vbox,
    wrapped_label,
)




class QtTransferDialog(PresentedWindow, TransferForm):
    """The native frame around a transfer's declared fields and submit/cancel actions."""

    def __init__(self, host: TransferHost, selected: CapturedSource, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.begin(selected)
        self.setModal(True)
        self.resize(560, 540)

        renderer = QtMenu.of(self.presentation_host()).renderer
        layout, scroll, error = self.build_scrolled_page(
            self.heading, heading=self.heading, error_renderer=renderer,
        )
        assert error is not None
        self._error = error
        self.form: DeclaredForm = DeclaredForm(self.state, ColorScheme.from_theme(renderer.scheme), self)
        scroll.column.addWidget(self.form)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText(self.submit_label)
        ok.setDefault(True)
        buttons.accepted.connect(self.confirm_request)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.finished.connect(self.release_form)

    def release_form(self) -> None:
        self.close_form()
        self.form.leave_state()

    def show_error(self, text: str) -> None:
        self._error.setText(text)
        self._error.setVisible(bool(text))

    def submit(self, request: Transfer) -> None:
        self._host.start_transfer_task(request, self.selected)
        self.accept()


class QtWireExportDialog(WireExportForm, QtTransferDialog):
    """Export's shared draft in a Qt dialog."""


class QtThreadImportDialog(ThreadImportForm, QtTransferDialog):
    """Import's shared draft in a Qt dialog."""


class QtWindowAttention(InputAttention):
    """The window title names the open tab, led by the app's icon, or by a blinking pointer
    while input is required and `notifications.blink_title` allows it."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self.deliveries: set[UnitTask] = set()

    def deliver(self, send: Callable[[], None]) -> None:
        """On the client's preparation thread; a failed delivery reaches the loop's handler."""
        task = asyncio.ensure_future(self.app.preparation.run_thread(send))
        self.deliveries.add(task)
        task.add_done_callback(self.delivered)

    def delivered(self, task: UnitTask) -> None:
        self.deliveries.discard(task)
        task.result()

    def publish_title(self, icon: str) -> None:
        tabs = self.app.tabs
        tab = tabs.tabText(tabs.currentIndex()) if tabs.count() else ""
        title = f"{self.title} — {tab}" if tab else self.title
        self.app.setWindowTitle(f"{icon} {title}")


class QtProfilePastePanel(QFrame):
    """A labelled multi-line text input with submit and cancel buttons. `open_for(submit)`
    binds the submit callback and reveals the panel; `hide()` is inherited. The panel
    clears its text on each open so a prior paste is not accidentally reused."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        renderer: QtLineRenderer,
    ) -> None:
        super().__init__(parent)
        self._submit: Callable[[str], object] | None = None
        renderer.bind_inline_dock(self, "toad-profile-paste")
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        self._prompt = wrapped_label(
            "Paste the profile JSON the bus owner handed over "
            "(agent-comms-connector grant-ui output)",
            self,
        )
        layout.addWidget(self._prompt)
        self._editor = QPlainTextEdit(self)
        self._editor.setPlaceholderText("{...profile JSON...}")
        self._editor.setMinimumHeight(140)
        layout.addWidget(self._editor, 1)
        buttons = hbox(spacing=UiGap.frame)
        cancel = QtPushButton("Cancel", self)
        cancel.clicked.connect(self._cancel)
        buttons.addWidget(cancel)
        buttons.addStretch(1)
        submit = QtPushButton("Hold profile", self)
        submit.setDefault(True)
        submit.clicked.connect(self._fire)
        buttons.addWidget(submit)
        layout.addLayout(buttons)

    def open_for(self, submit: Callable[[str], object]) -> None:
        """Reveal the panel and bind the callback a submit will invoke with the pasted
        text. A previous session's text is cleared so the panel always opens empty."""
        self._submit = submit
        self._editor.clear()
        self.show()
        self._editor.setFocus()

    def _cancel(self) -> None:
        self._submit = None
        self.hide()

    def _fire(self) -> None:
        submit, self._submit = self._submit, None
        self.hide()
        if submit is not None:
            submit(self._editor.toPlainText())


class QtCommandPaletteDialog(PresentedWindow, CommandPaletteView):
    """Searchable fuzzy command palette (actions + quick thread/channel jumps) for Qt."""

    _ITEM_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else as_qwidget(app)
        super().__init__(qt_parent)
        self._app = app
        self._state = self.create_palette_state()
        self._all_items: tuple[PaletteItem, ...] = self._state.entries(app)
        self.setWindowTitle("Command palette")
        self.resize(560, 440)

        _, self.search_input, self.results, footer = self.build_filter_list(
            placeholder="Type a command, @thread, or #channel…",
            footer_text="↑↓ navigate · Enter run · Esc close",
        )
        assert footer is not None
        self.hint_label = footer
        self.search_input.textChanged.connect(self._refilter)
        self.search_input.returnPressed.connect(self._activate_current)
        self.results.itemActivated.connect(lambda _item: self._activate_current())

        self._refilter("")
        self.search_input.setFocus()

    def _refilter(self, query: str) -> None:
        matched = self._state.filter(query, self._all_items)
        populate_list_widget(
            self.results,
            (
                (
                    f"{f'[{entry.category}] ' if entry.category != 'Action' else ''}"
                    f"{entry.label}"
                    f"{f'   ({entry.key_display})' if entry.key_display else ''}",
                    entry,
                    entry.description,
                )
                for entry in matched
            ),
            role=int(self._ITEM_ROLE),
        )

    def _activate_current(self) -> None:
        current = self.results.currentItem()
        if current is None:
            return
        entry: PaletteItem = current.data(self._ITEM_ROLE)
        self.accept()
        run_palette_item(entry, schedule=asyncio.ensure_future)


class QtMessageSearchDialog(PresentedWindow, MessageSearchView):
    """Modal full-text search across bus messages for Qt."""

    _HIT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else as_qwidget(app)
        super().__init__(qt_parent)
        self._app = app
        self._tasks: set[asyncio.Task] = set()
        self.init_message_search("#any")
        self.setWindowTitle("Search messages")
        self.resize(620, 460)

        self.search_button = QPushButton("Search", self)
        self.search_button.clicked.connect(self._run_search)
        _, self.query_input, self.results, footer = self.build_filter_list(
            placeholder=self.SEARCH_PLACEHOLDER,
            footer_text=self.SEARCH_IDLE_STATUS,
            header_extra=self.search_button,
        )
        assert footer is not None
        self.status_label = footer
        self.query_input.returnPressed.connect(self._run_search)
        self.results.itemActivated.connect(lambda _item: self._open_selected())

        self.query_input.setFocus()

    def _run_search(self) -> None:
        task = asyncio.ensure_future(
            self.execute_search(
                self.query_input.text(),
                lambda: self.active_core(self._app),
                self._app.preparation.run_thread,
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _open_selected(self) -> None:
        item = self.results.currentItem()
        if item is None:
            return
        hit: MessageSearchHit = item.data(self._HIT_ROLE)
        self.accept()
        self.invoke_hit_navigation(self._app, hit, schedule=asyncio.ensure_future)

    def apply_search_results(
        self,
        rows: tuple[tuple[MessageSearchHit, str], ...],
        summary: str,
    ) -> None:
        populate_list_widget(
            self.results,
            (
                (label, hit, f"#{hit.seq} · {hit.sender} → {hit.target} · {hit.timestamp}")
                for hit, label in rows
            ),
            role=int(self._HIT_ROLE),
        )
        self.status_label.setText(summary)

    def present_search_error(self, message: str) -> None:
        self.status_label.setText(message)


class QtGlobalSettingsWindow(PresentedWindow, metaclass=PyQtWidgetMeta):
    """App-level Global Settings dialog bound to ``GlobalSettingsScope()``."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Global Settings")

        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)

        self.settings_panel = QtSettingsProperties(
            app,
            None,
            app.renderer,
            self,
            scope=GlobalSettingsScope(),
        )
        layout.addWidget(self.settings_panel, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QtPushButton("Close", self)
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)

        self.resize(640, 720)

    def done(self, result: int) -> None:  # type: ignore[override]
        if self.settings_panel.settings_panel_alive():
            self.settings_panel.release_page()
            self.app.saved_settings.save_sync()
        super().done(result)


class QtOpeningSessionView(SessionScope, QtNonTranscriptWidget):
    """The Qt placeholder a `ThreadOpening` mounts while async navigation runs.

    `session_navigation.new(identity, lambda: view, ...)` accepts any `SessionScope`
    factory; this view carries just enough state (`.id`, `.opening_failed`) for the
    `ThreadOpening` flow to drive it before `prepared.bind(view)` replaces the content.
    """

    def __init__(self, title: str, renderer: QtLineRenderer, clock: AnimationClock) -> None:
        super().__init__()
        self._renderer = renderer
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("opening-session")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.id = ""  # workspace_sessions.prepare assigns the real mode name on mount
        self._title = title
        self._error: Exception | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.page, UiGap.page, UiGap.page, UiGap.page)
        # Textual's opening screen shows `ThreadLoading` swept in the theme's colours; Qt
        # shows the same words with Toad's activity sweep, once the shared delay passes so
        # a fast open never flashes it.
        self.pending = QtPendingIndicator(renderer, clock, self)
        self._label = QLabel(self)
        self._label.setObjectName("opening-error")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        self._label.hide()
        layout.addStretch(1)
        layout.addWidget(self.pending)
        layout.addWidget(self._label)
        layout.addStretch(1)
        renderer.themed(self, self._paint_theme)
        QTimer.singleShot(int(self.pending.pending_delay * 1000), self, self.show_waiting)

    def _paint_theme(self) -> None:
        bg = self._renderer.theme(BackgroundColour)
        err = self._renderer.colour(FailureRole)
        self._renderer.apply_sheet(
            self,
            f"#opening-session {{ background: {bg}; }}"
            f"#opening-error {{ color: {err}; background: transparent; }}",
        )

    def show_waiting(self) -> None:
        if self._error is None:
            self.pending.show_pending(ThreadOpening)

    def opening_failed(self, error: Exception) -> None:
        """Called by `ThreadOpening.run` on a failed navigation; repaint the label
        so the user sees the reason without the row silently doing nothing."""
        self._error = error
        self.pending.clear_pending(ThreadOpening)
        self._label.setText(f"Opening {self._title} failed:\n{error}")
        self._label.show()

    # SessionScope lifecycle methods raise NotImplementedError by default. The opening
    # view holds no Core subscriptions, no presentation and no wire binding — it's a
    # pure placeholder until `prepared.bind(view)` swaps the real view in. Overriding
    # these as no-ops lets `session_navigation.close_views` / `.detach_all` tear the
    # opening view down cleanly without having to guard every call site.

    def belongs_to_wire(self, root) -> bool:
        """Opening view is wire-agnostic until it's replaced by the bound view."""
        return False


@dataclass(frozen=True)
class ObservedSource(ConversationSource):
    """The observed Core's reads, in the project this window views."""

    observed: Observing
    core: CoreAccess
    root: Path
    project: Checkout

    def references(self):
        return self.observed.references()

    def listed_channel(self, name: str):
        return self.observed.listed_channel(name)

    def registry(self):
        return self.observed.registry()

    def canonical_viewer(self, name: str) -> str:
        return self.observed.canonical_viewer(name)

    def viewer_incarnation(self, name: str) -> ThreadIncarnation:
        return self.observed.viewer_incarnation(name)


@dataclass(frozen=True)
class QtTabAt(TabElement):
    """The open tab a Qt pointer is on (a QTabBar keeps no object per tab), as Textual's
    `SessionLabel`: its menu is the declared `TabElement.menu_entries`."""

    app: QtToadApp
    mode_name: str

    async def offer_menu(self, anchor: QRect) -> None:
        self.app.offer_entries(await self.menu_entries(), anchor)


class QtWelcomeOrigin(HomeSessionOrigin):
    """Standalone origin for Qt's welcome tab: Qt's `Welcome` widget cannot inherit
    `ProjectSessionOrigin` itself because `SessionOrigin`'s `AbstractHooksMeta` clashes
    with QWidget's shiboken6 metaclass, so the origin is a sibling object the window
    hands to `thread_navigation.open` through `QtWorkspaceViews.origin(WELCOME)`.

    Textual's `WelcomeScreen` (`screens/welcome.py:234`) inherits `HomeSessionOrigin`
    directly because its widget metaclass does not clash."""

    is_attached: bool = True

    def __init__(self, app: QtToadApp) -> None:
        self.app = app
        self.project_path = app.project_dir

    @property
    def coordination_root(self):
        return self.app.coordination_access.observation.observed().root


class Welcome(NoConversationView, QtNonTranscriptWidget):
    """The home page: what the pages show while no tab is (the welcome mode, the origin new
    targets open from), and in place of a saved tab this app has not opened. It draws
    nothing: while it is selected the comms sidebar holds the whole window
    (`SidebarLayout.holds_alone`), with the banner, the bus, the buses and the hints the
    welcome page used to show."""

    mode = WELCOME

    def __init__(self, window: QtToadApp) -> None:
        super().__init__()
        self.host = window

    def workspace_navigation_owner(self, views):
        """Home navigates through the welcome's origin, as Textual's `WelcomeScreen` does."""
        return views.home_origin


class QtHistorySessionEntry(QtSessionEntry, HistorySessionEntry, shows=(CommsTab,)):
    """The shared conversation entry, drawn in this window's ConversationView."""

    def __call__(self, sessions: SessionNavigator) -> ConversationView:
        return ConversationView(sessions.app, self)


class BusLabel(WelcomeLocation, ElidedLine):
    """Where the bus this window reads lives, as its connection names it, prefixed with
    the agent binding's `welcome_prefix` so the line reads the same way Textual's does
    at `screens/welcome.py:256` — `f"{agent_binding.welcome_prefix}{location}"`. A Qt
    client's own launch directory (on the phone, /data/data/…/app) says nothing about the
    Core it shows; the connection's location does.

    `welcome_prefix` is empty for `NoAgent` so a connection without an attached agent
    reads as before. With `AgentAttached`, the line reads e.g. `claude · <location>`."""

    def __init__(self, window: QtToadApp) -> None:
        super().__init__("")
        self.present(window)

    def present(self, app) -> None:
        """Name the connection observed now: a bus switch replaces the connection under the
        same window, so the line is read again whenever the observation answers."""
        line = self.location_line(app)
        self.setText(line)
        self.setToolTip(line)

    def location(self, app) -> str:
        return app.coordination_access.connection.location


class ObservationPrewarm(OperationKind):
    """Warm viewer identity and local read child after startup."""


class ConversationView(WireView, QtNavigationConversation, ConversationViewNavigation, SessionScope):
    """One conversation tab, Textual's `CommsChatView`: a `QtConversation` whose history is
    the conversation's wire, paged lazily by the pager Textual's channels use and drawn as
    virtual rows, read again whenever Core's stores change; the composer and activity its
    kind chooses, sending through the shared submissions to where its page source says.
    Inherits `MenuConversation` and its block menu from `QtConversation`."""

    # Until the live WireSource is wired in __init__, as `CommsChatView` declares it: the
    # wire is this view's queue, not its operational sources.
    queue_source: QueueSource = NoQueueSource()

    def __init__(self, app: QtToadApp, entry: QtHistorySessionEntry) -> None:
        super().__init__()
        self.app, self.entry = app, entry
        self.settings_parent_context = entry.initial_settings_context
        self.content_ready = asyncio.Event()
        self._deferred_stores_revision: ReadState = NoRevision()
        label = entry.unobserved_tab().label()
        self._setup_conversation(app)
        self.message_history = QtWireHistory(self.messages, self, app)
        # WireSource IS a BusQueueSource (client/history.py): the submissions read its
        # pending/queued/held state as `CommsChatView` does. Resolve live CoreAccess via
        # `app.coordination_access` instead of `app.source().core` so opening or restoring
        # a tab during a disconnect never crashes `__init__` and reconnects seamlessly.
        wire = WireSource(
            Path(entry.key.root), self.conversation, entry.project, entry.viewer,
            self.message_history.configured_message_style(),
            access=app.coordination_access, fragments=QtWireFragment)
        self.queue_source = wire
        self.message_history.initialize_source(wire)
        self.message_history.observe_source()
        # Textual's `CommsChatView.compose`: the flash under the window, the sweep painting
        # `working()` (an idle turn, the peer's observed row, or the first page loading),
        # the prompt (its info bar carries the thread status), then who is here.
        self.activity = tuple(self.conversation.compose_activity(self))
        # The inline consent prompt ("did you mean it?", edit/clear confirmations) — hidden
        # until the conversation asks, mounted below the composer so the picks sit where
        # the next message would be typed, mirroring Textual's Prompt.ask.
        self.question = QtQuestion(self.app, self)
        self.interactive_dialog = QtInteractiveDialog(self.app, self)
        layout = vbox(self)
        layout.addWidget(self.messages, 1)
        layout.addWidget(self.feedback)
        # Current channel tree / peer activity sits right above the input box, matching ThreadView.
        for line in self.activity:
            layout.addWidget(line)
        self._composer_label = label
        self.reserve_composer(layout, lambda: self.conversation.prompt(self),
                              self._composer_mounted, kind=self.conversation.composer_kind(self))
        layout.addWidget(self.question)
        layout.addWidget(self.interactive_dialog)

    def _composer_mounted(self, composer: Composer) -> None:
        composer.labelled(self._composer_label)
        self.sync_status()

    @property
    def mode(self) -> str:
        return self.entry.mode

    def shown(self, window: QtToadApp) -> None:
        self.attach_pooled_composer_if_warm()
        self.reload()

    def wire_view_open(self) -> bool:
        """Whether this tab is still open in the workspace."""
        return self.app.workspace_sessions.views.get(self.mode) is self

    async def wait_content_ready(self) -> None:
        await self.content_ready.wait()

    async def retire_presentation(self) -> None:
        """The history lets go of its page reader; its rows go with the widgets."""
        self.message_history.close()

    @property
    def conversation(self) -> ConversationKind:
        return self.entry.key.conversation

    @property
    def cancel_target(self):
        return self.conversation.cancel_target()

    def reload(self) -> None:
        self.message_history.page_source.schedule_refresh(self)

    def stores_observed(self, revision) -> None:
        if not self.is_current_session:
            return
        if self.messages.scroll_in_motion:
            self._deferred_stores_revision = revision
            self.messages.when_scroll_idle(self._flush_deferred_stores)
            return
        if self.message_history.undrawn and self.message_history.reading:
            return
        if self.needs_wire_refresh(revision):
            self.reload()

    def _flush_deferred_stores(self) -> None:
        revision, self._deferred_stores_revision = self._deferred_stores_revision, NoRevision()
        if not self.is_attached or not self.is_current_session:
            return
        if self.needs_wire_refresh(revision):
            self.reload()

    def source_read(self) -> None:
        self.content_ready.set()

    def source_drawn(self) -> None:
        """Refresh thread status and working mark after a source read lands."""
        self.refresh_thread_status()
        self.sync_working()

    def read_thread_config(self) -> None:
        self.deliver(self._refresh_thread_config)

    async def thread_label_read(self) -> None:
        # The label reads Core's thread references: off the GUI loop, as compose access is.
        # `ObservedSource.references()` returns the live sidebar observation's cached map
        # when already observed, avoiding a redundant `CommsReferenceNamesTool` RPC.
        # Resolve `app.source()` inside `run_thread` so a disconnected FailedObservation
        # raises inside the worker where `_refresh_thread_config` catches transient errors.
        references = await self.app.preparation.run_thread(lambda: self.app.source().references())
        label = self.app.coordination_access.observation.conversation_label(
            self.entry.key.root, self.conversation, references
        )
        self._composer_label = label
        self.on_composer("label", lambda composer: composer.labelled(label))

    # The kind's composer and activity (ConversationActivity)

    def channel_prompt(self, placeholder: str) -> ChannelComposer:
        return ChannelComposer(self, self.app.renderer, placeholder)

    def message_prompt(self) -> MessageComposer:
        return MessageComposer(self, self.app.renderer)

    def channel_prompt_kind(self) -> type[ChannelComposer]:
        return ChannelComposer

    def message_prompt_kind(self) -> type[MessageComposer]:
        return MessageComposer

    def compose_channel_activity(self) -> Iterator[ChannelActivitySidebar]:
        tree = ChannelActivitySidebar(self.app, self.conversation, parent=self)
        yield tree
        yield tree.search

    def compose_peer_activity(self, peer: ThreadIncarnation) -> Iterator[QtGoalBar | PeerThreadStrip]:
        # The peer's goal sits over its activity and the composer, as the TUI's goal bar
        # sits over its prompt.
        self.goal_bar = QtGoalBar(self.app, self.app.renderer, peer, root=self.coordination_root)
        yield self.goal_bar
        self.thread_activity = PeerThreadStrip(self)
        yield self.thread_activity
        yield self.thread_activity.search

    # Commands the composer offers after a /

    @property
    def coordination_root(self) -> str:
        """The root the tab was opened on, as Textual's `CommsScreen.coordination_root`."""
        return self.entry.key.root

    @property
    def thread_identity(self):
        """The viewer on this conversation's wire, as Textual's `CommsScreen` acts."""
        return self.entry.viewer_identity


class QtWorkspaceViews(WorkspaceViews):
    """The Qt window's open views, stacked so the selected one shows; the home page stands
    in for a mode with no view here: the welcome page, or a saved tab this app has not
    opened."""

    def __init__(self, app: QtToadApp) -> None:
        self.app = app
        self.home = Welcome(app)
        self.home_origin = QtWelcomeOrigin(app)
        self.pages = QStackedWidget(app)
        self.pages.addWidget(self.home)
        self.views: dict[str, ConversationView] = {}

    @property
    def selected(self) -> Page:
        return self.pages.currentWidget()

    def owns(self, view: object) -> bool:
        return self.selected is view

    def resident_origin(self, identity: str) -> SessionOrigin:
        return self.home_origin if identity == WELCOME else NoSessionOrigin(identity)

    def navigation_owner(self) -> NavigationOwner:
        """Derived from the selected page, as Textual's `WorkspaceSessions.navigation_owner`
        is from the selected view: a conversation tab navigates as itself, home as the
        welcome's origin."""
        return self.selected.workspace_navigation_owner(self)

    def prepare(self, mode: str) -> Page:
        if view := self.views.get(mode):
            return view
        sessions = self.app.session_navigation
        entry = sessions.get(mode)
        if entry is None:
            return self.home
        view = self.views[mode] = entry(sessions)
        # Textual's `WorkspaceViews.prepare` sets `view.id = identity` before mount;
        # Qt was missing this, so `view.id` stayed as the opening view's `""` default
        # and `workspace_sessions.views.get(view.id)` resolved to `None`, which made
        # `ThreadOpening.run` short-circuit "view not in workspace" BEFORE calling
        # `prepared.open` / `mount`. That kept the opening placeholder mounted
        # forever (no `prepared.bind` or lifecycle swap ever ran). Assign the mode
        # here so lookups by id round-trip through `.views`.
        view.id = mode
        self.pages.addWidget(view)
        return view

    def select(self, mode: str, visited: Callable[[CommsTab], object]) -> None:
        if (menu := QtMenu.of(self.app)) is not None and menu.isVisible():
            menu.hide()
        if not toad_platform.host.auto_focus_composer:
            self.app.clear_focus()
            QGuiApplication.inputMethod().hide()
        page = self.prepare(mode)
        self.pages.setCurrentWidget(page)
        page.shown(self.app)
        # The tab's visit, from the tab itself: a thread opened from the sidebar has no
        # session details, and each page reporting its own left thread tabs out of history.
        if (entry := self.app.session_navigation.get(mode)) is not None:
            visited(entry.identity)
        if not toad_platform.host.auto_focus_composer:
            self.app.clear_focus()

    def external_transcript_changed(self) -> None:
        """Every open view reads its CLI items, shown or parked, as Textual's screens do: a
        parked view that waited would draw what it missed as one burst on return."""
        for view in tuple(self.views.values()):
            view.external_transcript_changed()

    async def finish(self, view: ConversationView) -> None:
        # Rescue any pooled composer back to the workspace before tearing the view down so
        # closing a tab never destroys the reusable composer widget.
        self.composer_pool.release(view, keep_draft=False)
        # As Textual's `Conversation` unmount: the view's agent leaves its surface and stops
        # before the widgets it draws into are deleted.
        await view.operational_binding.retire_surface(view)
        view.close_configuration()
        self.pages.removeWidget(view)
        view.deleteLater()

    def swap_page(self, old: SessionScope, new: SessionScope) -> None:
        """Replace `old` with `new` in the pages stack and the views dict,
        preserving the mode slot. Called by `QtToadApp.replace_opening_view`
        when the opening placeholder transitions into the real bound view
        (Qt analogue of Textual's MainScreen handling both phases on one
        instance). The caller is responsible for setting `new.id = old.id`
        before this runs.

        This is only the structural replacement.  The replacement is not a
        visible conversation yet: `ThreadNavigator.mount` still has to bind
        its sources and thread.  Its `_prepare_content` method publishes the
        first selected frame after those facts exist.
        """
        mode = old.mode
        index = self.pages.indexOf(old)
        was_current = self.pages.currentWidget() is old
        if index >= 0:
            self.pages.removeWidget(old)
            self.pages.insertWidget(index, new)
        else:
            self.pages.addWidget(new)
        if mode in self.views:
            self.views[mode] = new
        if was_current:
            self.pages.setCurrentWidget(new)
            if not toad_platform.host.auto_focus_composer:
                self.app.clear_focus()
        old.deleteLater()


PRESENCE_TRANSITIONS: dict[Qt.ApplicationState, Callable[[ApplicationPresence, QtToadApp], ApplicationPresence]] = {
    Qt.ApplicationState.ApplicationSuspended: lambda presence, app: presence.suspend(app),
    Qt.ApplicationState.ApplicationHidden: lambda presence, app: presence.suspend(app),
    Qt.ApplicationState.ApplicationInactive: lambda presence, app: presence.deactivate(app),
    Qt.ApplicationState.ApplicationActive: lambda presence, app: presence.activate(app),
}


_SEVERITY_TO_STATUS_COLOR = {
    "information": StatusColorRole.INFO,
    "warning": StatusColorRole.WARNING,
    "error": StatusColorRole.ERROR,
}


class QtToadApp(
    ClientApplication,
    LayoutFollower,
    HintHostSurface,
    JumpsHistory,
    TransferHost,
    UiThreadDispatcher,
    WorkspaceFrameContract,
    QWidget,
    metaclass=PyQtWidgetMeta,
):
    """The shared client application on Qt, over the Core its connection selects: the threads,
    and a tab per open conversation; the bar under them is Toad's: the menu button, back
    and forward through the visit history, and the tabs."""

    session_entries = QtSessionEntry
    workspace_sessions: QtWorkspaceViews
    outcome: ApplicationOutcome = Closed()
    """What follows the window once it closes: nothing, unless the bus moved to another runtime."""

    def succeed_onto(self, runtime: LaunchRuntime) -> Never:
        """The bus belongs to ``runtime``: close, and let that runtime open it again in this
        process's place (`QtSucceeded`), as the terminal app does. Called from the worker thread
        that tried to attach, perhaps while the window is still opening; that attempt fails as
        any refused attach does, which the opening reports and the window outlives."""
        self.outcome = QtSucceeded(runtime)
        self.running_loop.call_soon_threadsafe(self.end)
        raise BusOnAnotherRuntime(runtime)

    def end(self) -> None:
        """Ask the window to end: a desktop quit, the last window closing, or another runtime
        taking the bus over, even while the window is still opening."""
        if not self.ended.done():
            self.ended.set_result(None)

    schedule_ui = UiThreadDispatcher.post

    @property
    def back_to_bottom_windows(self) -> tuple[JumpsToLatest, ...]:
        return ()

    @property
    def frame_presentation(self):
        raise AttributeError(
            "Qt widgets defer through QtToadApp.schedule_ui, not frame_presentation")

    @property
    def is_current(self) -> bool:
        return True

    @property
    def is_active(self) -> bool:
        return self.application_running

    def start_sidebar_navigation(self, sidebar) -> None:
        self.schedule_ui(sidebar.navigation.start)

    def focus_sidebar_return(self) -> None:
        self.clear_focus()

    def belongs_to_wire(self, root: Path) -> bool:
        return root == self.project_dir.path

    def reader_kept(self, window: JumpsToLatest) -> None:
        pass

    def repeat_ui(self, seconds: float, callback: Callable[[], None]) -> RepeatingCallback:
        return RepeatingCallback(self, int(seconds * 1000), callback)

    def delay_ui(self, seconds: float, callback: Callable[[], None]) -> None:
        DeferredCallback(self, int(seconds * 1000), callback)

    def run_operation(self, kind: type[OperationKind], task: Callable[[], Awaitable[None]]) -> None:
        if kind.exclusive:
            self.cancel_operations(kind)

        async def _execute() -> None:
            await self.float_layer.while_pending(PendingWork.for_operation(kind), task())

        running = asyncio.ensure_future(_execute())
        running.set_name(kind.__name__)
        self.operations[kind].add(running)
        running.add_done_callback(self.operations[kind].discard)
        running.add_done_callback(self.operation_finished)

    def operation_finished(self, running: UnitFuture) -> None:
        if not running.cancelled() and (error := running.exception()) is not None:
            self.report_fatal(cast(Exception, error))

    def cancel_operations(self, kind: type[OperationKind]) -> None:
        for running in self.operations.pop(kind, set()):
            running.cancel()

    async def end_operations(self) -> None:
        running = tuple(task for tasks in self.operations.values() for task in tasks)
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    async def wait_operations(self, kind: type[OperationKind]) -> None:
        await asyncio.gather(*tuple(self.operations[kind]), return_exceptions=True)

    @property
    def running_loop(self) -> asyncio.AbstractEventLoop:
        return self._loop

    def report_fatal(self, error: Exception) -> None:
        traceback.print_exception(error)
        super().report_fatal(error)

    def notify(self, message: str, *, title: str = "",
               severity: Severity = "information",
               markup: bool = True, sound: str | None = None) -> None:
        text = f"{title}: {message}" if title else message
        self.float_layer.post(text, _SEVERITY_TO_STATUS_COLOR[severity], self.notice_seconds)

    def log_error(self, text: str) -> None:
        qCritical(text)

    def copy_to_clipboard(self, text: str) -> None:
        QApplication.clipboard().setText(text)

    def open_url(self, url: str) -> None:
        QDesktopServices.openUrl(QUrl(url))

    def clear_focus(self) -> None:
        if (focused := QApplication.focusWidget()) is not None:
            focused.clearFocus()

    @property
    def application_running(self) -> bool:
        return not QApplication.closingDown()

    @property
    def display_size(self) -> tuple[int, int]:
        size = QApplication.primaryScreen().size()
        return size.width(), size.height()

    def end_application(self) -> None:
        QApplication.closeAllWindows()

    def __init__(self, connection: CoreConnection, project: Checkout,
                 preparation: PreparationRuntime, scheme: ColourScheme,
                 launch: AgentBinding = NoAgent(), opening: LaunchOpening = NoLaunchOpening()) -> None:
        self.project_dir = project
        self.preparation = preparation
        self.theme = ThemeManager(ColorScheme.from_theme(scheme))
        self.theme.apply_color_scheme(self.theme.color_scheme)
        self.operations: defaultdict[type[OperationKind], set[asyncio.Future[None]]] = defaultdict(set)
        self._loop = asyncio.get_running_loop()
        super().__init__()
        self.ended: UnitFuture = asyncio.get_running_loop().create_future()
        """Completes when the window is asked to end (`end`); `serve` waits for it."""
        # The launch's agent, as Textual's `-a`: New Session starts its session.
        # The conversation the launch named (`--open`), opened once the saved tabs are back.
        self.initialize_client(launch, connection, opening=opening)
        # Prewarm runs off the UI thread after the window opens (`start_frontend`) so local
        # desktop launches never stall ~700 ms before the first frame paints.
        self.input_attention = QtWindowAttention(self)
        self.action_keys = ActionKeys(lambda: self.settings)
        # Until a conversation reads Core's display references, bodies link the project's files.
        self.renderer = QtLineRenderer(
            scheme,
            LinkContext(project.path.resolve(), ProjectReferences()),
            self.settings.diff,
            self.settings.ui.list_chrome,
            self.settings.ui.overlays,
            self.settings.ui.sidebar_chrome,
        )
        self.row_pictures = RowPictures(self.preparation.max_bytes)
        """The rows every open history has drawn, kept as pictures within the app's limit."""
        # The one animation clock every effect's frames come from (ui_theme's
        # `AnimationClock`, as Textual's colours own theirs), on one Qt timer.
        self._animation_timer = QTimer(self)
        # Motion ticks every frame the screen shows; a coarse timer's few percent of slack
        # would land some ticks between two frames and show one frame twice.
        self._animation_timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._animation_timer.timeout.connect(self._tick_animation)
        self._animation_interval: float | None = None
        self._animations_paused = False
        self._scrolling_windows: WeakSet[object] = WeakSet()
        self._deferred_external_transcript = False
        self._focused_editor: QWidget | None = None
        self._global_settings_window: QtGlobalSettingsWindow | None = None
        self._layout_pending = False
        self._presence: ApplicationPresence = ACTIVE_PRESENCE
        self.animation_clock = AnimationClock(self._schedule_animation, enabled=animations_enabled())
        # Notices and the work the reader waits on float over the pages, never in their layout.
        self.float_layer = QtFloatLayer(
            self.theme.color_scheme, self.renderer, self.animation_clock, self)
        # One background task per transfer kind, cancelled + replaced when the same
        # kind is submitted again (Qt analog of Textual's run_worker exclusive=True).
        # Populated by `start_transfer_task`; the dict is the live registry.
        self._transfer_tasks: dict[type[Transfer], UnitTask] = {}
        self.workspace_sessions = QtWorkspaceViews(self)
        # Each sidebar is a toggle bar and the pane it opens. The channels-and-threads list and
        # the open thread's view settings are the two panes' content; the move and float
        # controls live inside the pane, from the shared family. The channels sidebar is always
        # available; the thread's settings only while a tab is open.
        self.sidebar = Sidebar(self)
        # The channel/thread tree is stacked under a QLineEdit search input that writes
        # into the sidebar's shared `SidebarFilter`; the pane takes the wrapper as its
        # content so the input is visible at the top of the pane, mirroring Textual's
        # `SideBar._compose_shell` which also stacks `SidebarSearch` over its panels.
        self.channel_sort = QtChannelListSort(self)
        self.sidebar_search = QtSidebarShell(
            self.sidebar.filter,
            QtSidebarPanels(self.sidebar_state, (QtPanelEntry.of(CHANNELS_PANEL, self.sidebar, (), CHANNELS_PANEL.title),)),
            self.action_keys, parent=self, header_controls=(self.channel_sort,))
        # While no tab is shown the comms sidebar holds the window (`SidebarLayout.holds_alone`)
        # and carries what the welcome page did: Toad's banner, the bus this window reads and
        # the buses it can open above the search and rows, so they are in the first screen
        # however many threads the rows list; the hints and the field to add a machine below
        # them. Beside a tab only the search and rows show. Textual's `ChannelsSidebar`
        # composes the same parts in the same order.
        self.banner = Banner(self.renderer.theme(PrimaryColour))
        self.renderer.follows_theme(self.banner, lambda: self.banner.paint_in(self.renderer.theme(PrimaryColour)))
        self.bus_label = BusLabel(self)
        self.bus_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.renderer.bind_role_color(self.bus_label, MutedRole)
        self.hints = QLabel(_strip_menu_markup_shared(self.welcome_hints))
        self.hints.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.hints.setWordWrap(True)
        self.renderer.bind_role_color(self.hints, MutedRole)
        self.bus_address = BusAddress(self)
        self.sidebar_buses = QtSidebarBuses(self)
        self.channels_column = QWidget(self)
        column = vbox(self.channels_column, spacing=UiGap.tight)
        for part in (self.banner, self.bus_label, self.sidebar_buses):
            column.addWidget(part)
        column.addWidget(self.sidebar_search, 1)
        # A clear gap under the rows: a row the tree's edge cuts must not read as running
        # under the hints.
        column.addSpacing(UiGap.loose)
        for part in (self.hints, self.bus_address):
            column.addWidget(part)
        self.sole_parts = (self.banner, self.bus_label, self.sidebar_buses, self.hints, self.bus_address)
        self.shown_alone: bool | None = None
        self.thread_pane = ThreadSettingsPane(self, parent=self,
                                              project_path=self.project_dir.path)
        # The pages and both sidebars live in one chrome that places them where the shared
        # SidebarChromeArrangement resolves them, as Textual's WorkspaceChrome does: a docked
        # sidebar pushes the pages, a floating one lies over them, a folded one is its strip.
        # Parent self throughout: a parentless QWidget on Qt-for-Android becomes its own
        # top-level window with its own EGL surface (PR #1885's SIGABRT).
        self.chrome = QtWorkspaceChrome(self.sidebar_layout, self.workspace_sessions.pages,
                                        clock=self.animation_clock,
                                        available=self._pane_available, parent=self)
        self.channels_side = QtSideBar(
            self.sidebar_layout, ChannelsSidebarPlacement, self.channels_column,
            heading=partial(self._pane_heading, ChannelsSidebarPlacement),
            laid_out=self.rearrange_sidebars, client=self, parent=self.chrome)
        self.thread_side = QtSideBar(
            self.sidebar_layout, ThreadSidebarPlacement, self.thread_pane,
            heading=partial(self._pane_heading, ThreadSidebarPlacement),
            laid_out=self.rearrange_sidebars, client=self, parent=self.chrome)
        self.chrome.sidebars = (self.channels_side, self.thread_side)
        # ≡ is in Android's Noto Sans Math; ☰ is in no font Android ships, so it drew a box.
        self.menu = self.bar_button("≡", "Menu", self.show_menu)
        self.back = self.bar_button("←", "Back", partial(self.tab_order.navigate, -1))
        self.forward = self.bar_button("→", "Forward", partial(self.tab_order.navigate, 1))
        # pyqt-reactive's tab bar in the theme's tab style; a dragged tab moves in the
        # shared tab order, which the bar then draws again.
        self.tabs = QtSessionTabBar(
            self.animation_clock,
            QColor(self.renderer.theme(WorkspaceTabTones.underline_colour)),
            QColor(self.renderer.theme(WorkspaceTabTones.active_text_colour)),
            QColor(self.renderer.theme(WorkspaceTabTones.inactive_text_colour)),
            tab_bar=self.settings.ui.tab_bar,
        )
        self.tabs.setTabsClosable(False)
        self.tabs.setExpanding(False)
        # Each tab keeps its own width and the strip scrolls: a swipe moves it on the phone
        # (every scroll area scrolls by finger, `finger_scrolling`), where many tabs were
        # squeezed behind two arrow buttons. A right-click, which a held finger is
        # (`finger_press`), offers the shared tab menu: moving and closing.
        self.tabs.setUsesScrollButtons(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideNone)
        self.tabs.tabBarClicked.connect(self.visit_index)
        self.tabs.tabCloseRequested.connect(self.close_index)
        self.tabs.tabMoved.connect(self.move_index)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tabs.customContextMenuRequested.connect(self.offer_tab_menu)
        self.tab_strip = QScrollArea(self)
        self.tab_strip.setWidget(self.tabs)
        self.tab_strip.setWidgetResizable(True)
        self.tab_strip.setFrameShape(QFrame.Shape.NoFrame)
        self.tab_strip.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tab_strip.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tab_strip.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.tab_strip.setObjectName("toad-tab-strip")
        self.tab_scrollbar = QScrollBar(Qt.Orientation.Horizontal, self)
        self.tab_scrollbar.setObjectName("toad-tab-scrollbar")
        self.tab_scrollbar.hide()
        strip_hbar = self.tab_strip.horizontalScrollBar()
        strip_hbar.rangeChanged.connect(self._sync_tab_scrollbar_range)
        strip_hbar.rangeChanged.connect(self._tab_range_changed)
        strip_hbar.valueChanged.connect(self.tab_scrollbar.setValue)
        self.tab_scrollbar.valueChanged.connect(strip_hbar.setValue)
        self._pending_tab_scroll: int | None = None
        QScroller.scroller(self.tab_strip.viewport()).stateChanged.connect(self._tab_scroller_settled)
        self.tab_column = QWidget(self)
        self.tab_column.setObjectName("toad-tab-column")
        tab_column_layout = vbox(self.tab_column)
        tab_column_layout.addWidget(self.tab_scrollbar)
        tab_column_layout.addWidget(self.tab_strip)
        self._last_tab_mode: str | None = None
        bar = QHBoxLayout()
        bar.setSpacing(UiGap.tight)
        bar.setContentsMargins(0, 0, 0, 0)
        self._nav_separators = tuple(self._nav_separator() for _ in range(3))
        bar.addWidget(self.menu)
        bar.addWidget(self._nav_separators[0])
        bar.addWidget(self.back)
        bar.addWidget(self._nav_separators[1])
        bar.addWidget(self.forward)
        bar.addWidget(self._nav_separators[2])
        bar.addWidget(self.tab_column, 1)
        # The bar row is Toad's header band: a frame in the theme's header tone. Notices
        # float over the pages in `float_layer`; they are no part of this band.
        self.navigation = chrome = QFrame(self)
        chrome.setObjectName("toad-navigation")
        chrome_layout = vbox(chrome)
        # QtMenu is the window's one pop-up menu (the application menu, the held/right-click
        # row menus, the bus-connect choices, a sort choice). It floats over the content as
        # a child of the window, in no layout, so opening it moves nothing (`QtMenu`).
        self.menu_panel = QtMenu(self, self.renderer, self.animation_clock)
        # Bus switcher: inline overlay panel for the hamburger "Switch bus" entry.
        # Registered as a `BusListing` so `tailnet_answered` routes answers to it
        # while shown (same shape as Welcome, which is always registered).
        # Welcome is always a BusListing; the switcher registers/deregisters
        # itself while shown so answers reach both.
        self._bus_listings: list[BusListing] = [self.sidebar_buses]
        self.bus_switcher = QtBusSwitcher(self)
        chrome_layout.addWidget(self.bus_switcher)
        # Paste surface for the bus-connect remediation ("Paste a profile" option on the
        # BusConnectDecision menu). Inline QFrame child of the window, not a QDialog —
        # same EGL rationale as QtMenu: a top-level popup needs its own surface and
        # deadlocks the compositor on Pixel 8a.
        self.profile_paste_panel = QtProfilePastePanel(self, renderer=self.renderer)
        chrome_layout.addWidget(self.profile_paste_panel)
        chrome_layout.addLayout(bar)
        self._rest_bottom_margin: int | None = None
        self._keyboard_open: bool = False
        self._base_app_font_pt: float = QApplication.font().pointSizeF()
        self._applied_font_scale: int = 100
        self._applied_nav_edge: str | None = None
        self._scale_chrome_timer = single_shot_timer(self._finish_scaled_chrome, 120, self)
        self.renderer.themed(self, self.paint_chrome_colours)
        layout = QVBoxLayout(self)
        layout.setSpacing(0)
        self.apply_layout_preferences()
        self.fit_screen()
        # The channels sidebar opens as the shared `sidebar.hide` setting says, as Textual's
        # ChannelsSidebar mounts; the thread sidebar starts folded, as Textual's ThreadSidebar.
        self.sidebar_layout.set_collapsed(ChannelsSidebarPlacement, self.settings.sidebar.hide)
        self.rearrange_sidebars()
        self.changes = self.coordination_access.events.subscribe(CoordinationObserved, self.stores_changed)
        # CLI drafts and finished items change no thread status, so `CoordinationObserved`
        # never carries them: without this a CLI's newest item waited for its next one.
        self.transcripts = self.coordination_access.events.subscribe(
            ExternalTranscriptChanged, self.external_transcript_changed)
        self.history = self.tab_order.events.subscribe(TabHistoryChanged, self.history_changed)
        self.history_changed()
        # Native Vimium UI hint overlay: floats as a child of this window (no top-level
        # QWindow / EGL surface), driven polymorphically by `QtHintTargetSource` controls.
        self.hint_overlay = QtHintOverlay(self, self.renderer)
        self.switch_toast = QtSwitchToast(self)
        # Android Back via native C++ QShortcut (zero per-event Python filter overhead);
        # unhandled Escape bubbles from child widgets into the app's keyPressEvent.
        self._back_shortcut = QShortcut(QKeySequence("Back"), self)
        self._back_shortcut.setContext(Qt.ShortcutContext.ApplicationShortcut)
        self._back_shortcut.activated.connect(self._handle_back_shortcut)
        self._app_shortcuts = [
            self.action_keys.bind(
                self,
                action,
                lambda _a=action: self.run_operation(MenuActionRun, partial(_a.apply, self)),
                Qt.ShortcutContext.ApplicationShortcut,
                context=self,
            )
            for action_cls in ApplicationAction.members_with(ApplicationAction)
            if action_cls.keys and action_cls.runs_on(self)
            for action in (action_cls(),)
        ]
        self._hint_shortcuts = (
            self.action_keys.bind(
                self,
                OpenHintsAction(),
                self.action_show_hints,
                Qt.ShortcutContext.WindowShortcut,
                context=self,
            ),
            self.action_keys.bind(
                self,
                OpenContextHintsAction(),
                self.action_show_context_hints,
                Qt.ShortcutContext.WindowShortcut,
                context=self,
            ),
        )
        self.winId()
        FingerPress.install(QApplication.instance()).watch(self.windowHandle())
        self.windowHandle().safeAreaMarginsChanged.connect(self.fit_safe_area)
        self._safe_area_resync_pending = False
        self._watch_android_ime_inset()
        input_method = QGuiApplication.inputMethod()
        input_method.visibleChanged.connect(
            self._schedule_safe_area_resync, Qt.ConnectionType.QueuedConnection
        )
        input_method.keyboardRectangleChanged.connect(
            self._schedule_safe_area_resync, Qt.ConnectionType.QueuedConnection
        )
        self.fit_safe_area(self.windowHandle().safeAreaMargins())
        self._display_screens: set[QScreen] = set()
        self.windowHandle().screenChanged.connect(self.follow_display)
        self.follow_display()
        # The saved settings drawn now the widgets exist, as Textual's `on_load` applies them
        # all; from here each change applies its `Effect` (`ClientApplication.open_settings`).
        self.saved_settings.apply_all()
        self.start_following_wal(os.environ)
        self.input_attention.attach()

    def connection_for(self, choice: BusChoice) -> CoreConnection:
        """The connection a chosen bus names, read by the launch's connection capability so
        desktop Qt can switch Local -> Remote -> Local without losing `LocalCoreConnection`."""
        return self._launch_connection.chosen(list(choice.arguments(())))

    def _nav_separator(self) -> QFrame:
        """Thin 1 px vertical divider in the navigation bar, matching `QtSideBarToggle`'s splitter."""
        separator = QFrame(self)
        separator.setObjectName("toad-nav-separator")
        separator.setFixedWidth(1)
        separator.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        return separator

    def bar_button(self, text: str, tip: str, action, *, min_width: int = 30) -> QtTextButton:
        button = QtTextButton(self)
        button.setText(text)
        button.setToolTip(tip)
        button.setAutoRaise(True)
        button._base_nav_width = min_width
        button.setFixedWidth(min_width)
        button.setMinimumHeight(32)
        font = button.font()
        font.setPointSizeF(font.pointSizeF() * 1.2)
        button.setFont(font)
        button.clicked.connect(action)
        return button

    def capture_command_origin(self) -> WindowCommandOrigin:
        return WindowCommandOrigin(self)

    KEYBOARD_MARGIN_THRESHOLD: ClassVar[int] = 100
    """Logical-pixel jump above the resting bottom safe-area inset that marks an open soft
    keyboard (system gesture/3-button bars sit at 0-56 dp; touch keyboards are 250-350 dp)."""

    def _watch_android_ime_inset(self) -> None:
        """Watch `TOAD_IME_INSET_FILE` so dismissing the Android keyboard via Back always
        resyncs safe-area margins even when Qt's `QtWindow` deduplicates an unchanged
        resting `safeAreaMarginsChanged` signal."""
        inset_path = os.environ.get("TOAD_IME_INSET_FILE")
        if not inset_path or not Path(inset_path).exists():
            return
        self._ime_watcher = QFileSystemWatcher([inset_path], self)
        self._ime_watcher.fileChanged.connect(self._on_ime_inset_file_changed)

    def _on_ime_inset_file_changed(self, path: str) -> None:
        if path not in self._ime_watcher.files() and Path(path).exists():
            self._ime_watcher.addPath(path)
        self._schedule_safe_area_resync()

    def _schedule_safe_area_resync(self) -> None:
        """Defer safe-area resync off `QAndroidInputContext::runOnQtThread()`."""
        if not self._safe_area_resync_pending:
            self._safe_area_resync_pending = True
            QTimer.singleShot(0, self, self._resync_safe_area)

    def _resync_safe_area(self) -> None:
        self._safe_area_resync_pending = False
        handle = self.windowHandle()
        if handle is not None:
            self.fit_safe_area(handle.safeAreaMargins())

    def _android_ime_bottom_dp(self) -> int | None:
        """Authoritative IME bottom inset (in logical dp) written by `ToadActivity`, or None
        when not running under Android's inset handoff file.

        Qt-for-Android's `QtWindow.onLayoutChange` reads raw `getRootWindowInsets()` (which
        bypasses `ToadActivity`'s folded IME inset on `android.R.id.content`) and emits a
        stale resting bottom margin whenever `m_editText` repositions on a tap inside an
        already-focused composer; conversely, pressing Back to dismiss the keyboard can
        write `0` before `QtWindow.safeAreaMargins()` drops its cached folded IME height.
        Checking `TOAD_IME_INSET_FILE` keeps the bottom margin authoritative in both
        directions."""
        inset_path = os.environ.get("TOAD_IME_INSET_FILE")
        if not inset_path:
            return None
        try:
            raw = Path(inset_path).read_text(encoding="ascii").strip()
            ime_px = int(raw) if raw else 0
        except (OSError, ValueError):
            return None
        if ime_px <= 0:
            return 0
        dpr = max(1.0, self.devicePixelRatioF())
        return round(ime_px / dpr)

    def fit_safe_area(self, margins: QMargins) -> None:
        """Keep every row clear of the status bar, navigation bar and soft keyboard.

        On Android 15, ``ToadActivity`` folds ``WindowInsets.Type.ime().bottom`` into
        ``systemBars().bottom`` so ``safeAreaMarginsChanged`` carries the exact keyboard
        height without resizing the EGL ``SurfaceView``. While the keyboard is up, bottom-
        docked chrome (bottom navigation bar and collapsed bottom sidebar toggle strips)
        hides so the composer sits flush above the keyboard."""
        ime_bottom = self._android_ime_bottom_dp()
        bottom = margins.bottom()
        if ime_bottom is not None:
            if ime_bottom > 0:
                bottom = max(bottom, ime_bottom)
            elif self._rest_bottom_margin is not None:
                bottom = min(bottom, self._rest_bottom_margin)
        self.setContentsMargins(margins.left(), margins.top(), margins.right(), bottom)
        if self._rest_bottom_margin is None or (
            (ime_bottom is None or ime_bottom == 0) and bottom < self._rest_bottom_margin
        ):
            self._rest_bottom_margin = bottom
        if ime_bottom is not None:
            self._keyboard_open = ime_bottom > 0
        else:
            self._keyboard_open = (bottom - self._rest_bottom_margin) >= self.KEYBOARD_MARGIN_THRESHOLD
        self._sync_keyboard_chrome()
        self._notify_viewport_geometry()

    def _notify_viewport_geometry(self) -> None:
        """Notify floating chrome and the active page when window size or safe-area margins
        change, instead of installing permanent per-event `eventFilter`s on `QtToadApp`."""
        if self.float_layer.isVisible():
            self.float_layer.place()
        if self.hint_overlay.isVisible():
            self.hint_overlay.sync_geometry()
        if self.switch_toast.isVisible():
            self.switch_toast.refit()
        self.workspace_sessions.selected.viewport_geometry_changed()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._notify_viewport_geometry()

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            if delta:
                self.adjust_message_font_scale(5 if delta > 0 else -5)
            event.accept()
            return
        super().wheelEvent(event)

    def _sync_keyboard_chrome(self) -> None:
        hide_nav = (
            self._keyboard_open
            and self.settings.ui.navigation_bar.yields_to_keyboard
            and not self.bus_switcher.isVisible()
            and not self.profile_paste_panel.isVisible()
        )
        self.navigation.setVisible(not hide_nav)
        self.chrome.set_keyboard_open(self._keyboard_open)

    def stores_changed(self, event: CoordinationObserved, subscription: object) -> None:
        self.bus_label.present(self)
        self.workspace_sessions.selected.stores_observed(event.revision)
        self._bind_thread_pane()

    def external_transcript_changed(self, event: ExternalTranscriptChanged, subscription: object) -> None:
        if self._scrolling_windows:
            self._deferred_external_transcript = True
            return
        self.workspace_sessions.external_transcript_changed()

    def history_changed(self, *event: object) -> None:
        """Back and forward are live exactly when the visit history has a step that way."""
        self.back.setEnabled(self.tab_order.history_target(-1) is not None)
        self.forward.setEnabled(self.tab_order.history_target(1) is not None)

    def source(self) -> ObservedSource:
        observed = self.coordination_access.observation.observed()
        return ObservedSource(observed, observed.core, observed.root, self.project_dir)

    # Tabs: SessionNavigation owns the open entries, TabOrder their order, the saved roster
    # and the visit history; the bar draws the shared tab projection.

    def _apply_animation_timer(self) -> None:
        if not shiboken6.isValid(self._animation_timer):
            return
        interval = self._animation_interval
        if interval is None or self._animations_paused:
            self._animation_timer.stop()
        else:
            self._animation_timer.start(max(1, int(interval * 1000)))

    def _schedule_animation(self, interval: float | None) -> None:
        """The clock's one timer: tick every ``interval`` seconds, or stop."""
        self._animation_interval = interval
        self._apply_animation_timer()

    def set_animations_paused(self, paused: bool) -> None:
        if self._animations_paused == paused:
            return
        self._animations_paused = paused
        self._apply_animation_timer()

    def set_scroll_active(self, holder: object, active: bool) -> None:
        """Track active history viewports while dragging or flinging: retire any in-flight
        switch toast so it cannot linger over scrolled rows and flush deferred transcript
        updates on settle. Never pauses animations."""
        was_active = bool(self._scrolling_windows)
        if active:
            self._scrolling_windows.add(holder)
        else:
            self._scrolling_windows.discard(holder)
        is_active = bool(self._scrolling_windows)
        if is_active != was_active:
            if is_active:
                self.switch_toast.retire()
            elif self._deferred_external_transcript:
                self._deferred_external_transcript = False
                self.workspace_sessions.external_transcript_changed()

    def _tick_animation(self) -> None:
        self.animation_clock.tick()

    def follow_display(self, *_changed) -> None:
        """The clock's frame interval is the screen's this window is on: it follows the window to
        another screen, and a screen that changes its refresh rate (a phone's adaptive 60/120 Hz)."""
        screen = self.windowHandle().screen()
        rate = toad_platform.host.display_refresh_rate(screen.refreshRate()) if screen is not None else 0.0
        interval = frame_interval(rate)
        self.animation_clock.frame_interval = interval
        sync_qt_animation_interval(interval)
        if screen is not None and screen not in self._display_screens:
            self._display_screens.add(screen)
            screen.refreshRateChanged.connect(self.follow_display)

    def paint_tabs(self) -> None:
        """The tabs as the navigation has them: a tab's title, unread count and busy wave; the
        bar redraws only what changed (`show_tabs`). The selected tab is marked every time, as
        before: marking it presents the panes, and a pane state change that asks for nothing
        else (the sidebar leaving the whole window as the first tab opens) is presented there."""
        self.tabs.blockSignals(True)
        badge = self.settings.sidebar.unread_counts.badge
        tabs = tuple(self.session_navigation.tabs)
        self.tabs.show_tabs([(tab.label() + tab.unread_suffix(badge), tab.mode_name) for tab in tabs])
        self.tabs.follow_tabs(tabs)
        self.tabs.blockSignals(False)
        self.mark_current()

    _last_pane_tab_state: tuple | None = None

    def mark_current(self) -> None:
        modes = self.session_navigation.tab_modes
        mode = self.selected_mode
        selection_changed = mode != self._last_tab_mode
        self._last_tab_mode = mode
        self.tabs.setCurrentIndex(modes.index(mode) if mode in modes else -1)
        # Keep strip height and panes synced when tab geometry, selection or pane state moved,
        # without scheduling a full `present_panes()` + `arrange()` cascade on unchanged bus ticks.
        pane_state = (
            mode,
            self.sidebar_layout.alone,
            self._conversation_open(),
            self.tabs.count(),
            self.tabs.sizeHint(),
        )
        if selection_changed or pane_state != self._last_pane_tab_state:
            self._last_pane_tab_state = pane_state
            QTimer.singleShot(0, partial(self.show_current_tab, scroll_to_current=selection_changed))

    def _tab_scrollbar_height(self) -> int:
        cells = platform_input().tab_scrollbar_cells
        return cells * self.tabs.fontMetrics().lineSpacing() if cells else 0

    def _sync_tab_scrollbar_range(self, minimum: int, maximum: int) -> None:
        strip_hbar = self.tab_strip.horizontalScrollBar()
        self.tab_scrollbar.setRange(minimum, maximum)
        self.tab_scrollbar.setPageStep(strip_hbar.pageStep())
        self.tab_scrollbar.setSingleStep(strip_hbar.singleStep())
        self.tab_scrollbar.setValue(strip_hbar.value())
        bar_h = self._tab_scrollbar_height()
        if bar_h > 0 and maximum > minimum:
            self.tab_scrollbar.setFixedHeight(bar_h)
            self.tab_scrollbar.show()
        else:
            self.tab_scrollbar.hide()

    def show_current_tab(self, *, scroll_to_current: bool = True) -> None:
        self.tabs.sync_strip_width(self.tab_strip.viewport().width())
        self.tab_strip.setFixedHeight(self.tabs.sizeHint().height())
        strip_hbar = self.tab_strip.horizontalScrollBar()
        self._sync_tab_scrollbar_range(strip_hbar.minimum(), strip_hbar.maximum())
        if scroll_to_current and (index := self.tabs.currentIndex()) >= 0:
            self._scroll_tab_into_view(index)
        self.present_panes()
        self.input_attention.update()

    def _ensure_tab_visible_if_idle(self, index: int) -> None:
        if QScroller.scroller(self.tab_strip.viewport()).state() == QScroller.State.Inactive:
            self._ensure_tab_visible(index)

    def _scroll_tab_into_view(self, index: int) -> None:
        self._pending_tab_scroll = index
        self._ensure_tab_visible_if_idle(index)

    def _tab_scroller_settled(self, state) -> None:
        if state == QScroller.State.Inactive and self._pending_tab_scroll is not None:
            self._ensure_tab_visible(self._pending_tab_scroll)

    def _tab_range_changed(self, _minimum: int, _maximum: int) -> None:
        index = self.tabs.currentIndex() if self._pending_tab_scroll is None else self._pending_tab_scroll
        if 0 <= index < self.tabs.count():
            self._ensure_tab_visible_if_idle(index)

    def _ensure_tab_visible(self, index: int) -> None:
        rect = self.tabs.tabRect(index)
        if rect.width() <= 0:
            self._pending_tab_scroll = index
            return
        self.tab_strip.ensureVisible(rect.center().x(), rect.center().y(), rect.width() // 2 + UiGap.dialog, 0)
        strip = self.tab_strip
        seen = strip.viewport().rect().translated(strip.horizontalScrollBar().value(), 0)
        if seen.contains(rect.center()):
            self._pending_tab_scroll = None
        else:
            self._pending_tab_scroll = index

    def paint_chrome_colours(self) -> None:
        """Delegate chrome theming to each widget's inherited colour declarations (`SidebarSurface`,
        `SidebarToggleFace`, `SidebarSearchField`, `SidebarPanelCollapse`, `WorkspaceTabTones`,
        `ScrollbarTones`) with zero parallel QSS colour copies."""
        scheme = self.theme.color_scheme
        renderer = self.renderer
        scale = self._applied_font_scale
        bar_bg = renderer.theme(WorkspaceTabTones.bar_tone)
        inactive_bg = renderer.theme(WorkspaceTabTones.inactive_tab_tone)
        selected_bg = renderer.theme(WorkspaceTabTones.selected_tab_tone)
        hover_bg = renderer.theme(WorkspaceTabTones.hover_tone)
        underline_hex = renderer.theme(WorkspaceTabTones.underline_colour)
        active_ink = renderer.theme(WorkspaceTabTones.active_text_colour)
        inactive_ink = renderer.theme(WorkspaceTabTones.inactive_text_colour)
        close_idle = renderer.theme(WorkspaceTabTones.close_idle_colour)
        close_hover = renderer.theme(WorkspaceTabTones.close_hover_colour)
        nav_hover_bg = renderer.theme(WorkspaceTabTones.header_button_hover_bg)
        nav_hover_fg = renderer.theme(WorkspaceTabTones.header_button_hover_fg)
        nav_disabled_fg = renderer.theme(WorkspaceTabTones.header_button_disabled_fg)
        scrollbar_qss = renderer.scrollbar_sheet(scale=scale)
        placeholder_hex = renderer.theme(InputPlaceholderToneColour)
        QtLineRenderer.apply_sheet(
            self,
            scrollbar_qss
            + f"QLineEdit, QPlainTextEdit {{ placeholder-text-color: {placeholder_hex}; }}",
        )
        for side in self.chrome.sidebars:
            side.paint_theme(renderer, scrollbar_qss=scrollbar_qss, scale=scale)
        self.sidebar_search.paint_theme(renderer, scale=scale)
        self.thread_pane.paint_theme(renderer, scale=scale)
        QtLineRenderer.apply_sheet(
            self.tab_scrollbar,
            renderer.scrollbar_sheet(selector="#toad-tab-scrollbar", scale=scale, fixed_thickness=False),
        )
        QtLineRenderer.apply_sheet(self.tab_column, f"#toad-tab-column {{ background-color: {bar_bg}; }}")
        QtLineRenderer.apply_sheet(
            self.tab_strip,
            f"#toad-tab-strip, #toad-tab-strip > QWidget {{"
            f" border: none; padding: 0px; background-color: {bar_bg}; }}",
        )
        tab_pad_y = scaled_px(4, scale)
        tab_pad_l = scaled_px(5, scale)
        tab_pad_r = scaled_px(1, scale)
        border_w = scaled_px(2, scale)
        tab_gap = self.tabs.scaled_tab_gap()
        modality = toad_platform.host.input_modality
        QtLineRenderer.apply_sheet(
            self.tabs,
            f"QTabBar {{ background-color: {bar_bg}; color: {active_ink}; }}"
            f"QTabBar::tab {{ background-color: {inactive_bg}; color: {inactive_ink}; border: none;"
            f" border-bottom: {border_w}px solid {hover_bg};"
            f" padding: {tab_pad_y}px {tab_pad_r}px {tab_pad_y}px {tab_pad_l}px; margin-right: {tab_gap}px;"
            " border-top-left-radius: 0px; border-top-right-radius: 0px; }"
            + modality.hover_rule(
                f"QTabBar::tab:hover {{ background-color: {hover_bg}; color: {active_ink}; }}"
            )
            + f"QTabBar::tab:selected {{ background-color: {selected_bg}; color: {active_ink};"
            f" font-weight: bold; border-bottom: {border_w}px solid {underline_hex}; }}",
        )
        self.tabs.set_colours(
            QColor(underline_hex),
            QColor(active_ink),
            QColor(inactive_ink),
            bar_bg=QColor(bar_bg),
            close_idle=QColor(close_idle),
            close_hover=QColor(close_hover),
            close_hover_bg=QColor(hover_bg),
        )
        sep_hex = self.palette().color(QPalette.ColorRole.Mid).name()
        nav_edge = self.settings.ui.navigation_bar.qt_separator_edge
        self._applied_nav_edge = nav_edge
        # The tabs keep their gap above and below; the separators run the band's whole height.
        nav_pad = scaled_px(2, scale)
        self.tab_column.layout().setContentsMargins(0, nav_pad, 0, nav_pad)
        QtLineRenderer.apply_sheet(
            self.navigation,
            f"QFrame#toad-navigation {{ background-color: {bar_bg}; padding: 0px {nav_pad}px;"
            f" border: none; {nav_edge}: 1px solid {sep_hex}; }}"
            f"QFrame#toad-nav-separator {{ border: none; padding: 0px; margin: 0px; background: {sep_hex}; }}"
            f"QFrame#toad-navigation QToolButton {{"
            f" background: transparent; color: {active_ink}; border: none; border-radius: 0px; padding: 0px; }}"
            + modality.hover_rule(
                f"QFrame#toad-navigation QToolButton:hover {{"
                f" background-color: {nav_hover_bg}; color: {nav_hover_fg}; }}"
            )
            + f"QFrame#toad-navigation QToolButton:disabled {{"
            f" color: {nav_disabled_fg}; }}",
        )
        self.float_layer.follow_scheme(scheme)

    def _finish_scaled_chrome(self) -> None:
        """Apply scaled stylesheet chrome once rapid zoom ticks pause (avoids 40ms+ root QSS
        repolish on every wheel notch or key-repeat step)."""
        self.paint_chrome_colours()
        self.sidebar.paint_colours()

    def settings_widgets(self, widget_type: type) -> list:
        return capability_widgets(self, widget_type)

    def apply_text_scale(self, percent: int) -> None:
        """Single hoisted UI-scale owner: applies font and layout scaling immediately (<2ms)
        and coalesces expensive root-window QSS chrome polish so rapid zooming feels instant."""
        clamped = max(50, min(200, int(percent)))
        if clamped == self._applied_font_scale:
            return
        self._applied_font_scale = clamped
        base = self._base_app_font_pt if self._base_app_font_pt > 0 else 10.0
        font = QFont(QApplication.font())
        font.setPointSizeF(round(base * clamped / 100.0, 2))
        QApplication.setFont(font)
        btn_min_h = scaled_px(32, clamped)
        for button in (self.menu, self.back, self.forward):
            btn_font = QFont(font)
            btn_font.setPointSizeF(round(font.pointSizeF() * 1.2, 2))
            button.setFont(btn_font)
            button.setFixedWidth(scaled_px(button._base_nav_width, clamped))
            button.setMinimumHeight(btn_min_h)
        self.tabs.apply_scale(clamped)
        self.show_current_tab(scroll_to_current=False)
        self.rearrange_sidebars()
        for index in range(self.sidebar.topLevelItemCount()):
            for item in self.sidebar.topLevelItem(index).subtree():
                item.fit()
        self.sidebar.doItemsLayout()
        self._scale_chrome_timer.start()

    def apply_layout_preferences(self) -> None:
        """The navigation bar sits above or below the conversation row as `ui.navigation_bar`
        places it, the setting Textual's `WorkspaceHeader` follows, and the unified text scale
        applies across the application."""
        layout = self.layout()
        for index, widget in enumerate(self.settings.ui.navigation_bar.around(self.navigation, self.chrome)):
            layout.removeWidget(widget)
            layout.insertWidget(index, widget, 1 if widget is self.chrome else 0)
        self.apply_text_scale(self.settings.ui.message_font_scale)
        if self._applied_nav_edge != self.settings.ui.navigation_bar.qt_separator_edge:
            self.paint_chrome_colours()
        self._sync_keyboard_chrome()

    @property
    def follows_wal(self) -> bool:
        return self.settings.ui.theme == WalFile.SCHEME

    def follow_theme(self) -> None:
        """Draw in the `ui.theme` scheme, among those Textual's colours offer; a name not
        offered (pywal's before pywal writes its palette) keeps the scheme in use, with
        Textual's warning."""
        name = self.settings.ui.theme
        offered = offered_schemes(os.environ)
        if name not in offered:
            self.show_warning(f"Theme {name!r} is not available"
                              + (f": pywal has not written {WalFile.directory(os.environ) / WalFile.NAME}"
                                 if name == WalFile.SCHEME else ""), "Theme")
            return
        self.restyle(offered[name])

    def follow_line_renderer(self) -> None:
        self.renderer.follow(self.renderer.scheme, self.settings.diff)

    def restyle(self, scheme: ColourScheme) -> None:
        """Every colour from ``scheme`` and the `diff` settings: the palette and stylesheet
        pyqt-reactive applies to the whole application, then the renderer every widget
        holds, which repaints each widget's own colours (`QtLineRenderer.themed`)."""
        if scheme != self.renderer.scheme:
            self.theme.apply_color_scheme(ColorScheme.from_theme(scheme))
        self.renderer.follow(scheme, self.settings.diff)

    def follow_wheel_scroll_rows(self) -> None:
        QApplication.setWheelScrollLines(self.settings.ui.wheel_scroll_rows)

    def follow_context_menu(self) -> None:
        cfg = self.settings.ui.context_menu
        FingerPress.install(QApplication.instance()).set_hold_interval(cfg.hold_ms)
        self.menu_panel.menu_settings = cfg
        for actions in capability_widgets(self, QtViewActions):
            actions.menu_settings = cfg

    def follow_list_chrome(self) -> None:
        self.renderer.follow_list_chrome(self.settings.ui.list_chrome)

    def follow_overlays(self) -> None:
        self.renderer.follow_overlays(self.settings.ui.overlays)

    def follow_sidebar_chrome(self) -> None:
        self.renderer.follow_sidebar_chrome(self.settings.ui.sidebar_chrome)

    def follow_tab_bar(self) -> None:
        self.tabs.follow_tab_bar(self.settings.ui.tab_bar)

    def follow_key_mode(self) -> None:
        for editor in capability_widgets(self, ComposerEditor):
            editor.follow_key_mode()
            editor.composer.refresh_editing_mode()
        self.action_keys.follow()

    def follow_keymap(self) -> None:
        self.action_keys.follow()

    def show_session_tabs(self, shown: bool) -> None:
        self.paint_tabs()
        self.tab_column.setVisible(shown)
        self._nav_separators[2].setVisible(shown)

    def pane_open(self, identity: type[SidebarPlacement]) -> bool:
        """Report this viewport's visible pane, including compact drawer presentation."""
        layout = self.sidebar_layout
        return not layout.shown_collapsed(identity, layout.is_collapsed(identity))

    def _conversation_open(self) -> bool:
        return self.workspace_sessions.selected is not self.workspace_sessions.home

    def _pane_available(self, identity: type[SidebarPlacement]) -> bool:
        """The thread's settings follow an open conversation; the sidebar is always there."""
        return identity.available(self._conversation_open())

    def _pane_heading(self, identity: type[SidebarPlacement]) -> str:
        return identity.heading(self._viewed_titles())

    def _viewed_titles(self) -> Iterator[str]:
        """The viewed tab's title, projecting only the single active entry instead of every open tab."""
        entry = self.session_navigation.get(self.selected_mode)
        if entry is None:
            return iter(())
        return iter((self.coordination_access.observation.tab(entry, self.session_navigation).title,))

    def _bind_thread_pane(self) -> None:
        """Follow the selected page independently of the pane's visibility.

        Folding changes layout, not the bound subject or its execution. A real selection or
        retirement still binds the replacement page; unrealized panels remain lazy.
        """
        self.thread_pane.bind(self.workspace_sessions.selected)

    def present_alone(self) -> None:
        """Show the welcome's parts in the comms sidebar while it holds the window; hide them
        when a tab is shown beside it."""
        alone = self.sidebar_layout.alone
        if alone == self.shown_alone:
            return
        self.shown_alone = alone
        for part in self.sole_parts:
            part.setVisible(alone)

    def present_panes(self) -> None:
        """Draw both sidebars from the one layout and place them; the thread's sidebar is
        presented only while a conversation is open."""
        self._layout_pending = False
        self.tabs.sync_strip_width(self.tab_strip.viewport().width())
        self._bind_thread_pane()
        self.present_alone()
        self.chrome.arrange()

    def rearrange_sidebars(self) -> None:
        """A move, resize, float or fold: present the panes again, once per turn of the event
        loop however many grip moves arrived in it. Folds and resizes retain the bound
        view; binding that same view is free."""
        if not self._layout_pending:
            self._layout_pending = True
            QTimer.singleShot(0, self, self._present_pending)

    def _present_pending(self) -> None:
        if not self._layout_pending:
            return
        self._layout_pending = False
        self.present_panes()

    def show_sidebar(self) -> None:
        self.channels_side.fold(False)
        self.present_panes()

    def hide_sidebar(self) -> None:
        self.channels_side.fold(True)
        self.present_panes()

    def begin_frontend(self) -> None:
        """The window opens as the platform opens windows; then the sidebar and welcome bind
        the observation the connection serves, and the shared start reopens the saved tabs,
        as the start a bus switch waits for. Moving to the background keeps the settings in
        use, since Android may end a backgrounded app without a quit."""
        host.open_window(self)
        QApplication.instance().applicationStateChanged.connect(self.application_state_changed)
        self.run_operation(ApplicationStart, self.start_frontend)

    async def start_frontend(self) -> None:
        await self.coordination_access.follow_sidebar(self.sidebar)
        await self.application.start()
        if self.selected_mode == WELCOME and not self.found_buses:
            self.discover_buses()
        self.run_operation(ObservationPrewarm, self._prewarm_observation)

    async def _prewarm_observation(self) -> None:
        try:
            await self.preparation.run_thread(
                self.coordination_access.observation.prewarm_observation, self.project_dir,
            )
        except TRANSIENT_SOURCE_ERRORS:
            return

    @property
    def app_focus(self) -> bool:
        """Textual's `App.app_focus`: whether the desktop has this app in front, which the
        notification policy (`notifications.system`) reads before a desktop notification."""
        return QApplication.applicationState() == Qt.ApplicationState.ApplicationActive

    def application_state_changed(self, announced: Qt.ApplicationState) -> None:
        for state in settled_states(announced):
            transition = PRESENCE_TRANSITIONS.get(state)
            if transition is not None:
                self._presence = transition(self._presence, self)

    def tailnet_answered(self, answer: TailnetAnswer) -> None:
        """Route the answer to every registered `BusListing`. The welcome is always
        registered; the bus switcher registers itself while shown. Shared
        `BusListing.shown_in` dispatch means Qt needs no per-listing branch."""
        for listing in tuple(self._bus_listings):
            answer.shown_in(listing)

    def register_bus_listing(self, listing: BusListing) -> None:
        """Called by `QtBusSwitcher.show_switcher` so tailnet answers reach it while
        shown. Welcome is registered at construction; the switcher comes and goes."""
        if listing not in self._bus_listings:
            self._bus_listings.append(listing)

    def deregister_bus_listing(self, listing: BusListing) -> None:
        if listing in self._bus_listings:
            self._bus_listings.remove(listing)

    def open_bus_switcher(self) -> None:
        """Hamburger `OpenBusAction` hook: show the inline Qt switcher instead of
        Textual's `BusChoices` modal. The shared `BusListing` contract gives the
        switcher the same rows, prompt text (`BusSwitcherPrompt`) and ask-tailnet
        behavior Textual has; the Qt layer is just rendering + input wiring."""
        self.navigation.show()
        self.bus_switcher.show_switcher()

    def start_neovim_task(self, coro):
        """Run the shared embedded Neovim child loop on Qt's qasync event loop."""
        return asyncio.create_task(coro, name="Neovim")

    async def close_native_views(self) -> None:
        self.switch_toast.retire()
        self.input_attention.close()
        await self.session_navigation.close_views()
        await self.close_neovim()
        self.sidebar.retire_all()
        self.thread_pane.retire_all()

    def workspace_takes_keys(self) -> bool:
        """No text field holds the keyboard, or the composer's modal editor is in command entry
        (Neovim's Normal mode), as Textual's prompt answers `allows_application_commands`."""
        focused = QApplication.focusWidget()
        if focused is None:
            return True
        if focused is self._focused_editor:
            return self._focused_editor.allows_application_commands
        return not focused.testAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled)

    def hints_available(self) -> bool:
        """Vimium UI hints yield while a text field owns keys, as the tab keys do."""
        return self.workspace_takes_keys()

    def action_show_hints(self) -> bool:
        return self.hint_overlay.open_for(PrimaryHint(), self.settings.ui.hint_labels)

    def action_show_context_hints(self) -> bool:
        return self.hint_overlay.open_for(ContextHint(), self.settings.ui.hint_labels)

    async def open_keymap_browser(self) -> None:
        """Qt override of `ClientApplication.open_keymap_browser`. Opens the
        shared-UX `QtKeymapScreen` modal; both frontends consume the same
        `KeymapBrowserState` so the browser logic lives once in
        `toad.client.keymap_browser`."""
        focused = self.action_keys.focused_invocations()
        dialog = QtKeymapScreen(self, focused)
        dialog.show()

    async def open_command_palette(self) -> None:
        """Qt override of `ClientApplication.open_command_palette`. Opens the
        shared-UX `QtCommandPaletteDialog` over `CommandPaletteState`."""
        dialog = QtCommandPaletteDialog(self)
        dialog.show()

    async def open_message_search(self) -> None:
        """Qt override of `ClientApplication.open_message_search`. Opens the
        shared-UX `QtMessageSearchDialog` over `MessageSearchView`."""
        dialog = QtMessageSearchDialog(self)
        dialog.show()

    def _clear_global_settings_window(self, _code: int = 0) -> None:
        self._global_settings_window = None

    async def edit_settings(self) -> None:
        """Qt override of `ClientApplication.edit_settings`: open the dedicated app-level
        Global Settings window (separate from a view's right-sidebar object inspector)."""
        existing = self._global_settings_window
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        dialog = QtGlobalSettingsWindow(self)
        self._global_settings_window = dialog
        dialog.finished.connect(self._clear_global_settings_window)
        dialog.show()

    async def open_team_board(self) -> None:
        """Qt override of `ClientApplication.open_team_board`. Opens the
        shared-UX `QtTeamBoardScreen`; both frontends subscribe to the same
        `TeamHudChanged` / `TeamHudFailed` Core events and route them through
        `toad.client.team_board.TeamBoardState` for identical filtering."""
        dialog = QtTeamBoardScreen(self)
        dialog.show()

    async def open_comms_servers(self) -> None:
        """Qt override of `ClientApplication.open_comms_servers`. Opens the
        `ZMQServerBrowserWidgetABC`-backed live comms server browser for the active bus root."""
        try:
            from toad.qt.comms_server_browser import QtCommsServerWindow
        except ImportError:
            self.show_info(
                "Comms ZMQ server browser is unavailable without pyzmq.",
                "Comms ZMQ servers",
            )
            return

        observed = self.coordination_access.observation.observed()
        bus_root = Path(observed.root) if observed.root else Path.home() / ".agent-comms"
        dialog = QtCommsServerWindow(bus_root, color_scheme=self.theme.color_scheme, parent=self)
        dialog.show()

    def show_transfer_dialog(self, kind, selected: CapturedSource) -> None:
        """Present the Qt member of the shared transfer-form family for `kind` over `selected`."""
        QtTransferDialog.for_kind(kind)(self, selected, parent=self).show()

    def start_transfer_task(self, request: Transfer, selected) -> None:
        """Qt analog of Textual's `run_worker(..., exclusive=True)`: cancel any
        running task of this transfer kind, then schedule the new one on the
        running loop. Keeps the shared `TransferRequest.execute` on the UI
        thread's event loop (its internal `preparation.run_thread` hop keeps
        the CPU work off the GIL)."""
        kind = type(request)
        existing = self._transfer_tasks.get(kind)
        if existing is not None and not existing.done():
            existing.cancel()
        self._transfer_tasks[kind] = asyncio.ensure_future(request.execute(self, selected))

    async def reveal_sidebar(self) -> bool:
        """The sidebar comes up over the conversation, as its bar would bring it."""
        self.show_sidebar()
        return True

    def toggle_sidebar(self) -> None:
        if self.pane_open(ChannelsSidebarPlacement):
            self.hide_sidebar()
        else:
            self.show_sidebar()

    def show_menu(self) -> None:
        """Toad's application actions under their labels and default keybindings, in the
        shared `QtMenu` panel over the bar; a choice runs as its own operation and closes
        the panel. The panel is part of this window: a QMenu or any other top-level
        window needs its own EGL surface and deadlocks the compositor on Android (same
        hazard as the deleted top-level QMessageBox calls)."""
        if self.menu_panel.isVisible():
            self.menu_panel.hide()
            return
        self.menu_panel.show_entries(self._application_menu_entries(), QtMenu.anchor_of(self.menu))

    def _reopen_menu(self) -> None:
        self.menu_panel.show_entries(self._application_menu_entries(), QtMenu.anchor_of(self.menu))

    def open_text_size_control(self) -> None:
        """Open the nested message text-size control inside `self.menu_panel` with 5% steps
        and direct numeric percentage entry (50-200%)."""
        panel = QWidget(self.menu_panel)
        row = hbox(panel, margins=(UiGap.dialog, UiGap.normal, UiGap.dialog, UiGap.normal), spacing=UiGap.normal)

        spin = QSpinBox(panel)
        spin.setRange(50, 200)
        spin.setSingleStep(5)
        spin.setSuffix("%")
        spin.setValue(self.settings.ui.message_font_scale)
        spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        spin.setMinimumHeight(40)
        spin.valueChanged.connect(self.set_message_font_scale)

        minus = QtPushButton("−", panel)
        minus.setMinimumSize(44, 40)
        minus.clicked.connect(lambda: spin.setValue(max(50, spin.value() - 5)))

        plus = QtPushButton("+", panel)
        plus.setMinimumSize(44, 40)
        plus.clicked.connect(lambda: spin.setValue(min(200, spin.value() + 5)))

        reset = QtPushButton("Reset", panel)
        reset.setMinimumSize(64, 40)
        reset.clicked.connect(lambda: spin.setValue(100))

        row.addWidget(minus)
        row.addWidget(spin, 1)
        row.addWidget(plus)
        row.addWidget(reset)
        self.menu_panel.show_panel(
            "Text size", panel, back=self._reopen_menu, anchor=QtMenu.anchor_of(self.menu)
        )

    def open_channel_sort(self, channel: str) -> None:
        if (group := self.sidebar_tree.groups.get(channel)) is not None:
            group.sort_choice.open_choices()
            return
        control = QtChannelSortControl(self, channel, self)
        control.open_choices()

    def _application_menu_entries(self) -> tuple[MenuEntry, ...]:
        """Project ``ApplicationAction.menu_tree(self)`` into compact nested ``MenuEntry``
        rows. Keys are shown from the action's declared binding; descriptions live on hover
        tooltips instead of widening every menu row."""

        def leaf_entry(command, label: str) -> MenuEntry:
            declaration = type(command)
            keys = next((bound for bound in declaration.keys.values() if bound), ())
            return MenuEntry(
                label=_strip_menu_markup_shared(label),
                run=partial(self.run_operation, MenuActionRun, partial(command.apply, self)),
                key_display=", ".join(keys[:1]),
                description=command.description(),
            )

        leaf_entry.branch = lambda title, children: MenuEntry(
            label=title, run=lambda: None, children=children
        )
        return tuple(item.to_menu_entry(leaf_entry) for item in ApplicationAction.menu_tree(self))

    def run_menu_action(self, work) -> None:
        """Schedule a menu command on this app's tracked MenuActionRun lane."""
        self.run_operation(MenuActionRun, work)

    def offer_entries(self, entries: tuple[MenuEntry, ...], anchor: QRect | None = None) -> None:
        """Rich-row API: callers that have `MenuEntry` with keybindings and descriptions
        (the hamburger menu, the row-context menu) populate the shared QtMenu directly, at
        `anchor` in this window's coordinates (where they were asked from)."""
        self.menu_panel.show_entries(entries, anchor)

    def offer_bus_connect(self, decision: BusConnectDecision) -> None:
        """Render the shared bus-connect decision through the same menu panel the hamburger
        and row-context menus use: the summary goes to the status line so the reader sees
        what happened, and each `RemediationOption` becomes a `MenuEntry` the panel draws.
        Qt owns only the paint; the decision's options own the actions."""
        self.show_warning(decision.summary, "Bus")
        if not decision.options:
            return
        entries = tuple(
            MenuEntry(label=option.label, run=option.invoke, description=option.description)
            for option in decision.options
        )
        self.offer_entries(entries)

    def paste_profile(self, submit: Callable[[str], object]) -> None:
        """Open the inline paste panel for a bus-connect profile. Bound to the
        `BusConnectDecision` "Paste a profile" option; a submit holds the pasted JSON
        through `agent_comms-connector hold-ui` and opens its bus."""
        self.navigation.show()
        self.profile_paste_panel.open_for(submit)

    def open_row(self, row: ConversationRow) -> None:
        """Open the row's target through the target's own `open(context)` — polymorphic
        so a `KnownThreadTarget` (thread row) routes through `thread_navigation.open`
        → `MailboxTab` → agent-bound view, while a `HistoryRouted` channel row routes
        through `session_navigation.history` → `CommsTab` → wire view. Previously
        this hardcoded `session_navigation.history`, which forced EVERY row (including
        CLI-inbox threads) into the wire view and made them appear bus-only."""
        self.open_target(row.target)

    def open_target(self, target: NavigationTarget) -> None:
        """Open from home with the selected view's settings parent captured now."""
        context = self.workspace_sessions.navigation_owner().navigation_context
        self.session_navigation.events.publish(
            session_requests.TargetOpen(target, context.settings_context)
        )

    @property
    def selected_mode(self) -> str:
        return self.workspace_sessions.selected.mode

    @property
    def welcome_hints(self) -> str:
        """Qt (touch) override of the gesture hint line shown under the welcome
        rows. Textual's version carries keyboard shortcuts; Qt's carries touch
        gestures since Qt-on-Android has no keyboard. Called by both Welcome
        implementations through `self.app.welcome_hints`."""
        return (
            "Tap thread to open · long-press for menu · swipe > for sidebar\n"
            "≡ for menu · ← → navigate history"
        )

    def switch(self, mode: str, visited: Callable[[CommsTab], object]) -> None:
        previous = self.selected_mode
        self.workspace_sessions.select(mode, visited)
        self.mark_current()
        if mode != previous:
            self.switch_toast.handle_session_selected(mode)

    async def select_session(self, mode: str) -> None:
        """A person's selection: its visit is recorded as its tab is shown."""
        self.switch(mode, self.tab_order.record_visit)

    def show_history_step(self, mode: str) -> UnitTask:
        """A history step, whose visit TabOrder recorded when it took the step. TabOrder
        does not wait on the switch, so it runs as its own task, as Textual's does."""
        return asyncio.ensure_future(self.step_to(mode))

    async def step_to(self, mode: str) -> None:
        self.switch(mode, lambda identity: None)

    def make_opening_view(self, request, origin, identity):
        """Qt's thread-navigation opening placeholder: a `QtOpeningSessionView` (not
        Textual's `MainScreen.opening(...)`). Lazy-import `QtOpeningSessionView` to
        keep `toad.qt.window` import-light at module load. Textual's override lives at
        `src/toad/app.ToadApp.make_opening_view`."""
        return QtOpeningSessionView(request.target, self.renderer, self.animation_clock)

    def thread_view(self, prepared):
        """The `QtMailboxView` a sidebar open swaps in, bound to the thread as Textual's
        `MainScreen.from_thread` binds its screen."""
        view = QtMailboxView(self, prepared.project, prepared.thread.incarnation, prepared.root,
                             settings_context=prepared.settings_context)
        view.bind_thread(prepared.thread.incarnation, prepared.root)
        return view

    def replace_opening_view(self, opening_view, prepared, identity):
        """Qt's opening→bound lifecycle swap. Constructs a `QtMailboxView` from
        `prepared` (thread incarnation + root + project), swaps it into
        `QtWorkspaceViews.pages` + `.views` at the opening view's mode slot, and
        returns the new instance so `ThreadOpening.mount` runs `prepared.bind`,
        `bind_opened`, `_prepare_content` and `wait_content_ready` against the
        bound-state view — the Qt analogue of Textual's MainScreen handling both
        phases on one widget.

        Uses the same prepared-thread factory as restored tabs."""
        bound = self.thread_view(prepared)
        bound.id = opening_view.id
        self.workspace_sessions.swap_page(opening_view, bound)
        if self.workspace_sessions.selected is bound:
            self.switch_toast.handle_session_selected(bound.mode)
        return bound

    def visit_index(self, index: int) -> None:
        self.switch(self.session_navigation.tabs[index].mode_name, self.tab_order.record_visit)

    def close_index(self, index: int) -> None:
        self.close_session(self.session_navigation.tabs[index].mode_name)

    def offer_tab_menu(self, point: QPoint) -> None:
        """The tab under a right-click or a held finger offers the shared tab menu."""
        index = self.tabs.tabAt(point)
        if index >= 0:
            tab = QtTabAt(self, self.session_navigation.tabs[index].mode_name)
            pressed = self.tabs.mapTo(self, point)
            asyncio.ensure_future(tab.offer_menu(QRect(pressed, pressed)))

    def move_index(self, start: int, end: int) -> None:
        """A tab dragged from one place in the bar to another: it moves past the tab it
        displaced in the shared order, which also holds saved tabs this window has not
        opened, and the bar draws that order again."""
        tabs, order = self.session_navigation.tabs, self.tab_order.names
        moved, displaced = tabs[start], tabs[end].identity
        self.session_navigation.events.publish(session_requests.SessionMove(
            moved.mode_name, order.index(displaced) - order.index(moved.identity)))

    def _handle_back_shortcut(self) -> None:
        if QApplication.activePopupWidget() is None:
            self.go_back()

    def keyPressEvent(self, event) -> None:  # type: ignore[override]
        if (event.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Back)
                and QApplication.activePopupWidget() is None):
            event.accept()
            self.go_back()
            return
        super().keyPressEvent(event)

    def go_back(self) -> None:
        """Android back: an open sidebar goes down first; then the visit history's previous
        tab; with none, the sidebar comes up; with it up and nothing behind, the app closes,
        as back does at an app's first screen. An open menu closes before any of that."""
        if self.menu_panel.isVisible():
            self.menu_panel.hide()
        elif self.pane_open(ChannelsSidebarPlacement) and self.workspace_sessions.views:
            self.hide_sidebar()
        elif self.tab_order.history_target(-1) is not None:
            self.tab_order.navigate(-1)
        elif not self.pane_open(ChannelsSidebarPlacement):
            self.show_sidebar()
        else:
            self.close()


    def fit_screen(self) -> None:
        self.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.setMaximumWidth(self.screen().availableGeometry().width())


    WAL_SETTLE_MS = 50

    def start_following_wal(self, environment: Mapping[str, str]) -> None:
        self._wal_file = (WalFile.directory(environment) / WalFile.NAME).resolve()
        self._wal_watcher = QFileSystemWatcher()
        self._wal_watcher.fileChanged.connect(self._wal_path_changed)
        self._wal_watcher.directoryChanged.connect(self._wal_path_changed)
        self._wal_settle = single_shot_timer(self._follow_wal_change, self.WAL_SETTLE_MS)
        self._sync_wal_watch()

    def _wal_watch_directory(self) -> Path:
        directory = self._wal_file.parent
        while not directory.exists():
            directory = directory.parent
        return directory

    def _sync_wal_watch(self) -> None:
        directory = str(self._wal_watch_directory())
        watched_directories = set(self._wal_watcher.directories())
        watched_files = set(self._wal_watcher.files())
        for watched in watched_directories - {directory}:
            self._wal_watcher.removePath(watched)
        if directory not in watched_directories and not self._wal_watcher.addPath(directory):
            raise OSError(f"Qt could not watch pywal's directory {directory}")

        wal_file = str(self._wal_file)
        wanted_files = {wal_file} if self._wal_file.is_file() else set()
        for watched in watched_files - wanted_files:
            self._wal_watcher.removePath(watched)
        for wanted in wanted_files - watched_files:
            if not self._wal_watcher.addPath(wanted):
                raise OSError(f"Qt could not watch pywal's palette {wanted}")

    def _wal_path_changed(self, _path: str) -> None:
        self._sync_wal_watch()
        self._wal_settle.start()

    def _follow_wal_change(self) -> None:
        self._sync_wal_watch()
        if self.follows_wal:
            self.follow_theme()


# Register Qt's ACP/Mailbox session tab as a sibling entry. Loaded at module tail so
# `toad.qt.acp_tab` can read `Page` and `QtSessionEntry` from here; module-level import
# (rather than `from … import …`) so a partially initialised acp_tab in the same thread
# of entry still resolves on the second half of its own file after window.py returns.

