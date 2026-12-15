"""Shared semantic composer reuse pool owned by `WorkspaceViews` across both frontends.

Instead of constructing a brand-new composer subtree (editor, completion popups, queue
summary, delivery controls, info bar, shortcuts) for every open conversation tab, the
workspace keeps at most one live composer per semantic composer kind and rebinds it to
whichever tab is active, preserving each detached tab's lightweight `ComposerDraft`.

Both frontends inherit the exact same types:
- `PromptComposer` inherits `RebindableComposer` (so both Textual's `Prompt` and Qt's
  `Composer` own `pool_alive`, `capture_composer_draft`, and `rebind_conversation`).
- `QtConversation` (Qt) and `DeliveryFailureView` (Textual) both inherit
  `ComposerPoolHost` (sharing `on_composer`, `flush_composer_applies`, and
  `release_pooled_composer`).
- `WorkspaceViews` owns one `WorkspaceComposerPool` inherited by both
  `WorkspaceSessions` (Textual) and `QtWorkspaceViews` (Qt).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from functools import cached_property
from typing import Any


class DraftEditorState:
    """Native editor state retained while a pooled composer is lent to another tab.

    The base member represents a fresh tab with no captured editor state; its
    `restore_into` asks the composer to reset its editor from `text`, and its
    `discard` is a no-op. Toolkits with stateful editors (Textual's `TextArea`
    and embedded `NeovimEditing`) subclass this to retain and re-attach their
    captured `EditingMode` and close it when a tab is discarded."""

    def restore_into(self, composer: RebindableComposer, host: ComposerPoolHost, text: str) -> None:
        """Restore retained state into `composer` for `host`, or initialize fresh from `text`."""
        composer.reset_editor_draft(host, text)

    def discard(self) -> None:
        """Release any engine resources owned by this retained state when its tab closes."""


NO_DRAFT_EDITOR_STATE = DraftEditorState()


@dataclass(frozen=True)
class ComposerDraft:
    """Per-conversation composer state retained while its widget is lent to another tab."""

    text: str = ""
    cursor_offset: int = 0
    attached_files: tuple[object, ...] = ()
    takes_files: bool = True
    label: str = ""
    placeholder: str = ""
    read_only_reason: str = ""
    failure_text: str = ""
    mention_candidates: tuple[object, ...] = ()
    commands: tuple[object, ...] = ()
    dismissed_text: str = ""
    shell_mode: bool = False
    editor_state: DraftEditorState = NO_DRAFT_EDITOR_STATE


class RebindableComposer:
    """A composer widget that can freeze its current tab's draft and rebind to another tab
    without reconstructing its widget tree."""

    kept_delivery_preview: bool | None

    def pool_alive(self) -> bool:
        """Whether this pooled composer's underlying native widget is still alive to reuse."""
        return True

    def capture_composer_draft(self) -> ComposerDraft:
        """Capture per-tab draft state and clear transient popups/subscriptions before detach."""
        return ComposerDraft()

    def reset_editor_draft(self, host: ComposerPoolHost, text: str) -> None:
        """Initialize this composer's editor for a fresh `host` with no captured state."""

    def rebind_toolkit_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        """Toolkit-specific state rebinding before queue and prompt refresh."""

    def after_rebind_conversation(self) -> None:
        """Optional toolkit-specific post-rebind layout fit."""

    def hold(self, reason: str) -> None:
        """A read-only view holds compose and says why; an empty reason opens it."""

    def rebind_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        """Rebind this existing composer widget to `host` and restore `draft`."""
        self.kept_delivery_preview = None
        self.rebind_toolkit_conversation(host, draft)
        self.hold(draft.read_only_reason)
        self.sync_queue()
        self.update_prompt()
        self.after_rebind_conversation()


type ComposerApply = Callable[[Any], None]


class ComposerEdit:
    """A distinct queue position for one edit, even when two edits use the same callback."""


class ComposerPoolHost:
    """Shared mixin for conversation views whose composer may be deferred or lent to another
    active tab (`QtConversation` on Qt; `DeliveryFailureView` / `Conversation` on Textual)."""

    composer_placeholder: str = ""

    @cached_property
    def _pending_composer_applies(self) -> dict[str | ComposerEdit, ComposerApply]:
        return {}

    @property
    def active_composer(self) -> Any | None:
        """The composer currently mounted in this view, or `None` while deferred or lent out."""
        return None

    def workspace_views(self) -> Any | None:
        """The workspace's `WorkspaceViews` owner, or `None` for a standalone view."""
        return None

    def workspace_composer_pool(self) -> WorkspaceComposerPool | None:
        """The workspace's shared composer pool, when this view belongs to a workspace."""
        views = self.workspace_views()
        return None if views is None else views.composer_pool

    def submissions_changed(self) -> None:
        """The pending sends changed: the composer redraws what is submitting."""
        self.on_composer("queue", lambda composer: composer.sync_queue())

    def restore_composer_draft(self, text: str) -> None:
        self.edit_composer(lambda composer: composer.restore_draft(text))

    def edit_composer(self, apply: ComposerApply) -> None:
        """Every edit needs its own place in arrival order, even while another tab has the editor."""
        self.on_composer(ComposerEdit(), apply)

    def on_composer(self, kind: str | ComposerEdit, apply: ComposerApply) -> None:
        """Tell the composer something: now while this view holds it, else when it attaches,
        keeping only the latest of each `kind` (label, status, mentions, commands, queue)."""
        composer = self.active_composer
        if composer is not None:
            apply(composer)
        else:
            self._pending_composer_applies[kind] = apply

    def flush_composer_applies(self, composer: Any) -> None:
        """Replay every queued `on_composer` update onto `composer` once attached."""
        queued = tuple(self._pending_composer_applies.values())
        self.clear_composer_applies()
        for apply in queued:
            apply(composer)

    def clear_composer_applies(self) -> None:
        """Discard queued updates when the view closes."""
        self._pending_composer_applies.clear()

    def release_pooled_composer(self, composer: RebindableComposer) -> ComposerDraft:
        """Detach `composer` from this view without destroying it and return its saved draft."""
        return composer.capture_composer_draft()


class WorkspaceComposerPool:
    """One reusable live composer per semantic composer kind, owned by `WorkspaceViews`."""

    def __init__(self) -> None:
        self._composers: dict[type, RebindableComposer] = {}
        self._holders: dict[type, ComposerPoolHost] = {}
        self._drafts: dict[ComposerPoolHost, ComposerDraft] = {}
        self.hits: int = 0
        self.misses: int = 0

    def has(self, kind: type) -> bool:
        """Whether a live pooled composer already exists for `kind`."""
        composer = self._composers.get(kind)
        if composer is None:
            return False
        if not composer.pool_alive():
            self._composers.pop(kind, None)
            self._holders.pop(kind, None)
            return False
        return True

    def current_holder(self, kind: type) -> ComposerPoolHost | None:
        return self._holders.get(kind)

    def saved_draft(self, host: ComposerPoolHost) -> ComposerDraft | None:
        return self._drafts.get(host)

    def register(self, kind: type, host: ComposerPoolHost, composer: RebindableComposer) -> None:
        """Record a freshly constructed composer in the pool under `kind`."""
        self._composers[kind] = composer
        self._holders[kind] = host
        self.misses += 1

    def acquire(
        self,
        kind: type,
        host: ComposerPoolHost,
        build: Callable[[], RebindableComposer],
    ) -> tuple[RebindableComposer, bool]:
        """Return `(composer, reused)` for `kind` bound to `host`.

        When a live composer of `kind` already exists in the pool, detach it from its
        previous holder (capturing that holder's `ComposerDraft`), rebind it to `host`
        with `host`'s saved draft, and return `(composer, True)` without rebuilding.
        """
        if self.has(kind):
            composer = self._composers[kind]
            previous = self.current_holder(kind)
            if previous is host:
                return composer, True
            if previous is not None:
                self._drafts[previous] = previous.release_pooled_composer(composer)
            draft = self._drafts.pop(host, ComposerDraft())
            self._holders[kind] = host
            composer.rebind_conversation(host, draft)
            self.hits += 1
            return composer, True

        composer = build()
        self.register(kind, host, composer)
        return composer, False

    def release(self, host: ComposerPoolHost, *, keep_draft: bool = False) -> None:
        """Detach every pooled composer currently held by `host` without destroying it."""
        held_kinds = [kind for kind, holder in self._holders.items() if holder is host]
        for kind in held_kinds:
            composer = self._composers.get(kind)
            self._holders.pop(kind, None)
            if composer is not None and composer.pool_alive():
                draft = host.release_pooled_composer(composer)
                if keep_draft:
                    previous_draft = self._drafts.get(host)
                    if previous_draft is not None:
                        previous_draft.editor_state.discard()
                    self._drafts[host] = draft
                else:
                    draft.editor_state.discard()
            else:
                self._composers.pop(kind, None)
        if not keep_draft:
            discarded = self._drafts.pop(host, None)
            if discarded is not None:
                discarded.editor_state.discard()

    def release_matching(self, predicate: Callable[[ComposerPoolHost], bool], *, keep_draft: bool = False) -> None:
        """Release every pooled composer held by any host matching `predicate`."""
        matched = [holder for holder in set(self._holders.values()) if predicate(holder)]
        for holder in matched:
            self.release(holder, keep_draft=keep_draft)
        if not keep_draft:
            for host in [candidate for candidate in self._drafts if predicate(candidate)]:
                discarded = self._drafts.pop(host, None)
                if discarded is not None:
                    discarded.editor_state.discard()

    def discard_all(self) -> None:
        """Drop every pooled reference on workspace shutdown."""
        for draft in self._drafts.values():
            draft.editor_state.discard()
        self._composers.clear()
        self._holders.clear()
        self._drafts.clear()
