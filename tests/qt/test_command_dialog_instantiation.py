"""Verify QtCommandForm / QtCommandDialog implement provider login presentation."""

from __future__ import annotations

from toad.qt.command_form import QtCommandDialog, QtCommandForm
from toad.qt.provider_login import QtProviderLoginPresentation


def test_qt_command_dialog_has_no_abstract_methods() -> None:
    assert issubclass(QtCommandForm, QtProviderLoginPresentation)
    assert getattr(QtCommandForm, "__abstractmethods__", frozenset()) == frozenset({"handle_submission"})
    assert not getattr(QtCommandDialog, "__abstractmethods__", frozenset())
