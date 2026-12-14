"""Contracts for the view hosting a draft or message composer."""

from __future__ import annotations

from abc import abstractmethod

from objectstate import ObjectState
from toad.client.application import ClientApplication
from toad.client.bus_submission import BusSubmissions
from toad.client.commands import ConversationCommands
from toad.client.view_settings import ViewSettingsOwner
from toad.widget_contracts import TakesInputContract


class DraftComposerHost(TakesInputContract):
    """What a draft composer asks of what it sits in: the application it draws with, the
    settings it reads, who takes its finished text (`take_input`) and where Escape goes."""

    app: ClientApplication
    configuration_state: ObjectState
    read_configuration_state: ObjectState

    @abstractmethod
    def leave_composer(self) -> None:
        """Escape left the editor (Standard, or idle Neovim Normal); the draft stays."""

    def composer_viewport_height(self, window_height: int) -> int:
        """Visible height of the region hosting this composer."""
        return window_height

    def composer_max_height(self, window_height: int) -> int:
        """Maximum total height this composer may occupy inside its host."""
        return window_height


class ComposerHost(ConversationCommands, DraftComposerHost, ViewSettingsOwner):
    """What a composer asks of the conversation view it sits in: the commands it offers
    after a /, and the submissions its sends join."""

    submissions: BusSubmissions
