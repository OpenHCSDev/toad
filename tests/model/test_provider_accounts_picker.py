from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_comms.execution.provider_account import DEFAULT_PROVIDER_ACCOUNT, ProviderAccount
from agent_comms.installer.model_listing import CliModels, ListedModels
from agent_comms.transport.provider_login_wire import OpenProviderLogin
from toad.client.model_selection import (
    PickingAccount,
    PickingModel,
    PickingSignIn,
    ThreadModelPicking,
    ThreadModelSelection,
    ThreadModelState,
)
from toad.client.provider_login import ProviderLoginHost, ProviderLoginPresentation


@dataclass
class _FakePicking:
    calls: list[tuple[str, ProviderAccount, str]] = field(default_factory=list)

    def sign_in_from(
        self,
        picker: ThreadModelSelection,
        cli: CliModels,
        *,
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> None:
        del picker
        self.calls.append((cli.provider or cli.name.lower(), account, action))


class _FakeSelection:
    def __init__(self, state: ThreadModelState, picking: _FakePicking) -> None:
        self.model_state = state
        self.picking = picking
        self.step = PickingSignIn()

    def show_step(self, step) -> None:
        self.step = step


def _make_state() -> ThreadModelState:
    agy = CliModels(
        name="Antigravity",
        provider="antigravity",
        accounts=(DEFAULT_PROVIDER_ACCOUNT, ProviderAccount("work")),
        listing=ListedModels(()),
        login=("agy", "login"),
    )
    codex = CliModels(
        name="Codex",
        provider="codex",
        accounts=(DEFAULT_PROVIDER_ACCOUNT,),
        listing=ListedModels(()),
        login=("codex", "login"),
    )
    return SimpleNamespace(
        instances=(agy, codex),
        instance=lambda name: agy if name == "Antigravity" else codex,
    )


def test_picking_sign_in_opens_account_step_for_multi_account_provider() -> None:
    picking = _FakePicking()
    selection = _FakeSelection(_make_state(), picking)

    PickingSignIn().select(selection, "Antigravity")
    assert isinstance(selection.step, PickingAccount)

    choices = {c.value: c.name for c in selection.step.choices(selection.model_state)}
    assert "login:default" in choices
    assert "logout:default" in choices
    assert "login:work" in choices
    assert "logout:work" in choices
    assert "__add_account__" in choices

    selection.step.select(selection, "login:work")
    assert isinstance(selection.step, PickingModel)
    assert picking.calls == [("antigravity", ProviderAccount("work"), "login")]


def test_picking_account_supports_logout_and_add_new_account() -> None:
    picking = _FakePicking()
    state = _make_state()
    selection = _FakeSelection(state, picking)
    step = PickingAccount(state.instance("Antigravity"))

    step.select(selection, "logout:default")
    step.select(selection, "__add_account__")
    assert picking.calls == [
        ("antigravity", DEFAULT_PROVIDER_ACCOUNT, "logout"),
        ("antigravity", ProviderAccount("account-2"), "login"),
    ]


def test_picking_sign_in_skips_account_step_for_single_account_cli() -> None:
    picking = _FakePicking()
    selection = _FakeSelection(_make_state(), picking)

    PickingSignIn().select(selection, "Codex")
    assert isinstance(selection.step, PickingModel)
    assert picking.calls == [("codex", DEFAULT_PROVIDER_ACCOUNT, "login")]


@pytest.mark.asyncio
async def test_provider_login_presentation_forwards_provider_account_and_action() -> None:
    opened: list[OpenProviderLogin] = []

    class _FakePresentation(ProviderLoginPresentation):
        async def run_provider_login(
            self,
            *,
            provider: str = "",
            account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
            action: str = "login",
        ) -> int:
            del provider, account, action
            return 0

        async def present_provider_login(self, execution) -> int:
            del execution
            return 0

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def receive(self):
            raise StopAsyncIteration

        async def write(self, text: str) -> None:
            del text

        async def resize(self, geometry) -> None:
            del geometry

    class _FakeConnector:
        @asynccontextmanager
        async def provider_login(self, opening: OpenProviderLogin):
            opened.append(opening)
            yield _FakeSession()

    presentation = _FakePresentation()
    # Patch RemoteProviderLoginOutput.close/start not needed if we inspect opening directly via monkeypatch,
    # so test ProviderLoginHost forwarding locally too:
    local_calls: list[tuple[str, ProviderAccount, str]] = []

    class _RecordingPresentation(_FakePresentation):
        async def run_provider_login(
            self,
            *,
            provider: str = "",
            account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
            action: str = "login",
        ) -> int:
            local_calls.append((provider, account, action))
            return 0

    host = ProviderLoginHost()
    rc = await host.connect_provider(
        _RecordingPresentation(),
        provider="antigravity",
        account=ProviderAccount("work"),
        action="logout",
    )
    assert rc == 0
    assert local_calls == [("antigravity", ProviderAccount("work"), "logout")]
    assert not hasattr(ThreadModelPicking, "signed_in_elsewhere")


def test_provider_login_terminal_view_reconstructs_wrapped_oauth_url() -> None:
    import asyncio
    from live_surfaces.terminal import ansi
    from toad.client.provider_login import ProviderLoginTerminalView

    class _DummyLoginView(ProviderLoginTerminalView):
        def focus_terminal_surface(self) -> None:
            pass

    view = _DummyLoginView()
    view.init_terminal_view(".")
    long_url = (
        "https://accounts.google.com/o/oauth2/auth"
        "?access_type=offline&client_id=1071006060591-test.apps.googleusercontent.com"
        "&code_challenge=abc123&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback"
        "&state=fXx_j7z-HtF10_eOxQzc5Q"
    )

    async def _feed() -> None:
        async def _noop(_s: str) -> None:
            pass

        state = ansi.TerminalState(_noop, width=36, height=20)
        await state.write(f"Open this link in a browser:\r\n  {long_url}\r\nThen paste:\r\n")
        view.set_state(state)

    asyncio.run(_feed())
    assert view.latest_url() == long_url


def test_picking_account_uses_account_labels_and_hides_unauthenticated() -> None:
    from agent_comms.execution.provider_account import AccountLabel

    cli = CliModels(
        name="Antigravity",
        listing=ListedModels(models=()),
        login=("agy", "acp", "--login"),
        provider="antigravity",
        accounts=(DEFAULT_PROVIDER_ACCOUNT,),
        account_labels=(AccountLabel(DEFAULT_PROVIDER_ACCOUNT, "tristan@example.com"),),
    )
    step = PickingAccount(cli)
    names = [choice.name for choice in step.choices(None)]  # type: ignore[arg-type]
    assert "Sign in: tristan@example.com" in names
    assert "Sign out: tristan@example.com" in names
    assert "Sign in: default" not in names

    empty_cli = CliModels(
        name="Antigravity",
        listing=ListedModels(models=()),
        login=("agy", "acp", "--login"),
        provider="antigravity",
        accounts=(),
    )
    empty_step = PickingAccount(empty_cli)
    empty_names = [choice.name for choice in empty_step.choices(None)]  # type: ignore[arg-type]
    assert empty_names == ["+ Add new account…"]
    assert empty_step._next_account_name("") == DEFAULT_PROVIDER_ACCOUNT


def test_picking_account_offers_active_and_switch_account_options() -> None:
    from agent_comms.execution.provider_account import AccountLabel

    second = ProviderAccount("account-2")
    cli = CliModels(
        name="Antigravity",
        listing=ListedModels(models=()),
        login=("agy", "acp", "--login"),
        provider="antigravity",
        accounts=(DEFAULT_PROVIDER_ACCOUNT, second),
        account_labels=(
            AccountLabel(DEFAULT_PROVIDER_ACCOUNT, "one@example.com"),
            AccountLabel(second, "two@example.com"),
        ),
        active_account=DEFAULT_PROVIDER_ACCOUNT,
        account_setting_path="antigravity.account",
    )
    step = PickingAccount(cli)
    choices = step.choices(None)  # type: ignore[arg-type]
    by_value = {c.value: c.name for c in choices}
    assert by_value["use:default"] == "✓ Active: one@example.com"
    assert by_value["use:account-2"] == "Use account: two@example.com"
