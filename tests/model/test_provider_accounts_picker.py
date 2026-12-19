from __future__ import annotations

from dataclasses import dataclass, field
from types import SimpleNamespace


from agent_comms.execution.provider_account import DEFAULT_PROVIDER_ACCOUNT, ProviderAccount
from agent_comms.installer.model_listing import CliModels, ListedModels
from toad.client.model_selection import (
    PickingAccount,
    PickingModel,
    PickingSignIn,
    ThreadModelSelection,
    ThreadModelState,
)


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
