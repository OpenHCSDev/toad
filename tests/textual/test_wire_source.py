"""Textual-facing: the presentation window; a wire source pages one conversation and notices when Core replaces its reading."""

import asyncio
import os
from contextlib import asynccontextmanager
from pathlib import Path

from agent_comms.execution.child_process import ProcessIdentity
from agent_comms.execution.launch_root import LaunchRoot
from agent_comms.installer.active_route import CommsRoute
from agent_comms.messaging.channel_targets import ChannelTarget, ThreadTarget
from agent_comms.messaging.historical_views import UnobservedConversation
from agent_comms.messaging.page_traversal import LiveCursor
from agent_comms.nominal.field_codec import TurnId
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.threads import NativeThread
from agent_comms.transport.core_access import LocalCoreAccess
from agent_comms.ui_model.observation_service import LocalRouteObservation
from support.agents import AppAgents
from support.roots import installed_wire

from toad.client.conversation import ChannelConversation
from toad.message_rows import IrcMessageStyle
from toad.client.prepared_pages import Unchanged
from toad.client.history_preparation import NEWER_END, OLDER_END, PageRequest
from toad.client.history import (
    AfterSequence,
    GrowingWireObservation,
    NothingRead,
    PreparedWirePage,
    ReplacedWireObservation,
    WirePage,
    WireSource,
)
from toad.widgets.wire_history import MessageFragment, WireFragment


@asynccontextmanager
async def channel_source(comms, target, project):
    project = Checkout(project)
    viewer = comms.messaging.user_identity(project).name
    process = LocalRouteObservation.awaited(CommsRoute(comms.root))
    try:
        source = WireSource(comms, ChannelConversation(ChannelTarget(target)), project, viewer, IrcMessageStyle(),
                            access=AppAgents.unrun(project.path, LaunchRoot.from_path(comms.root)).app.coordination_access,
                            fixed_core=LocalCoreAccess(comms, process), fragments=WireFragment)
        yield source
    finally:
        await process.close()


async def observed(source):
    """What a view that just drew the newest page remembers of it."""
    first = await asyncio.to_thread(source.observe, UnobservedConversation())
    assert isinstance(first, ReplacedWireObservation)
    newest = await asyncio.to_thread(source.read, PageRequest(OLDER_END, first.through), first.through)
    return first, newest


async def test_empty_first_read_keeps_its_real_identity_after_the_unread_placeholder(tmp_path: Path) -> None:
    comms = installed_wire(tmp_path / 'wire')
    comms.registry.declare(NativeThread('peer', frozenset({'team'}), Checkout(tmp_path)))
    async with channel_source(comms, '#team', tmp_path) as source:
        placeholder = PreparedWirePage.empty(WirePage.unread())
        assert placeholder.page.after.requires_read() and not placeholder.page.source.selection.has_evidence()
        initial = NothingRead()
        prepared = await asyncio.to_thread(source.read, PageRequest(OLDER_END, initial), initial)
        assert not prepared.fragments and not prepared.page.after.requires_read()
        identity = prepared.page.source.selection.notification_identity
        assert identity.viewer == comms.messaging.user_identity(Checkout(comms.root)).incarnation
        assert placeholder.page.accepts(prepared.page.source)
        placeholder.advance_empty(prepared, older=True)
        assert not placeholder.page.after.requires_read()
        assert placeholder.page.source.selection.notification_identity == identity


def test_a_turn_claim_on_the_peer_keeps_the_direct_message_page_identity(tmp_path):
    comms = installed_wire(tmp_path / "wire")
    comms.registry.declare(NativeThread("peer", frozenset(), Checkout(tmp_path), process_identity=ProcessIdentity.capture(os.getpid())))
    viewer = comms.messaging.user_identity(Checkout(tmp_path)).name
    comms.messaging.send("peer", viewer, "shown across turn claim")
    before = comms.views.dm_display_page(ThreadTarget("peer"), worktree=Checkout(tmp_path))
    comms.registry.lease_local_turn("peer", TurnId.mint())
    after = comms.views.dm_display_page(ThreadTarget("peer"), worktree=Checkout(tmp_path))
    assert after.same_display(before)


async def test_pages_lie_between_cuts_and_a_read_never_passes_its_bound(tmp_path):
    comms = installed_wire(tmp_path / "wire")
    comms.registry.declare(NativeThread("sender", frozenset({"one", "two"}), Checkout(tmp_path)))
    for index in range(60):
        comms.messaging.send("sender", "#one", f"Message {index}")
        comms.messaging.send("sender", "#two", f"Elsewhere {index}")
    async with channel_source(comms, "#one", tmp_path) as source:
        first, newest = await observed(source)

        def bodies(prepared):
            return [fragment.message.body for fragment in prepared.fragments]

        assert bodies(newest) == [f"Message {index}" for index in range(52, 60)]
        assert newest.page.after == first.through and not newest.page.has_newer and newest.page.has_older
        assert all(isinstance(fragment, MessageFragment) and not fragment.outgoing_sources
                   for fragment in newest.fragments)
        assert all(fragment.notification_identity == newest.page.source.selection.notification_identity
                   for fragment in newest.fragments)
        earlier = await asyncio.to_thread(source.read, PageRequest(OLDER_END, newest.page.before), first.through)
        assert bodies(earlier) == [f"Message {index}" for index in range(12, 52)]
        assert earlier.page.has_newer and earlier.page.has_older
        oldest = await asyncio.to_thread(source.read, PageRequest(OLDER_END, earlier.page.before), first.through)
        assert bodies(oldest) == [f"Message {index}" for index in range(12)] and not oldest.page.has_older
        assert bodies(await asyncio.to_thread(source.read, PageRequest(NEWER_END, oldest.page.after), first.through))[:3] == [
            "Message 12", "Message 13", "Message 14"]

        comms.messaging.send("sender", "#two", "Elsewhere again")
        grown = await asyncio.to_thread(source.observe, first.revision)
        assert grown.through.cursor.sequence > first.through.cursor.sequence and isinstance(grown, GrowingWireObservation)
        nothing = await asyncio.to_thread(source.read, PageRequest(NEWER_END, first.through), grown.through)
        assert not nothing.fragments and nothing.page.after == grown.through
        comms.messaging.send("sender", "#one", "arrived later")
        comms.messaging.send("sender", "#one", "arrived after the bound")
        later = AfterSequence(LiveCursor(grown.through.cursor.sequence + 1))
        bounded = await asyncio.to_thread(source.read, PageRequest(NEWER_END, grown.through), later)
        assert bodies(bounded) == ["arrived later"] and bounded.page.after == later and not bounded.page.has_newer
        current = await asyncio.to_thread(source.observe, grown.revision)
        assert isinstance(await asyncio.to_thread(source.observe, current.revision), Unchanged)


async def test_any_mode_expansion_replaces_the_reading_without_new_bus_rows(tmp_path):
    comms = installed_wire(tmp_path / "wire")
    comms.registry.declare(NativeThread("alice", frozenset({"team"}), Checkout(tmp_path)))
    comms.registry.declare(NativeThread("carol", frozenset({"team"}), Checkout(tmp_path)))
    comms.registry.declare(NativeThread("dave", frozenset(), Checkout(tmp_path)))
    comms.messaging.send("carol", "dave", "older DM")
    comms.messaging.send("alice", "#team", "channel message")
    async with channel_source(comms, "#team", tmp_path) as source:
        first, newest = await observed(source)
        assert [fragment.message.body for fragment in newest.fragments] == ["channel message"]
        comms.channels.set_channel_any_mode("#team", True)
        assert comms.bus.bus.revision() == first.through.cursor.sequence
        expanded = await asyncio.to_thread(source.observe, first.revision)
        assert isinstance(expanded, ReplacedWireObservation) and expanded.through == first.through
        again = await asyncio.to_thread(source.read, PageRequest(OLDER_END, expanded.through), expanded.through)
        assert [fragment.message.body for fragment in again.fragments] == ["older DM", "channel message"]


async def test_attaching_or_detaching_history_replaces_the_reading_without_new_live_messages(tmp_path):
    old = installed_wire(tmp_path / "old")
    comms = installed_wire(tmp_path / "live")
    for bus in (old, comms):
        bus.registry.declare(NativeThread("alice", frozenset({"team"}), Checkout(tmp_path)))
        bus.messaging.send("alice", "#team", bus.root.name)
    async with channel_source(comms, "#team", tmp_path) as source:
        first, _newest = await observed(source)
        comms.views.attach_history(old.root)
        attached = await asyncio.to_thread(source.observe, first.revision)
        assert isinstance(attached, ReplacedWireObservation) and attached.through == first.through
        page = await asyncio.to_thread(source.read, PageRequest(OLDER_END, attached.through), attached.through)
        assert [message.body for message in page.page.events] == ["old", "live"]
        comms.bus.history.path.unlink()
        detached = await asyncio.to_thread(source.observe, attached.revision)
        assert isinstance(detached, ReplacedWireObservation)
        remaining = await asyncio.to_thread(source.read, PageRequest(OLDER_END, detached.through), detached.through)
        assert [message.body for message in remaining.page.events] == ["live"]
        assert not remaining.page.has_older
