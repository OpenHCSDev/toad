"""Shared command draft: the state and algorithms of an operation form.

CommandDraft owns the prepared action, its fields, choice projections, the generated
ObjectState, the arguments read from it, catalog refresh, the confirmation text and
what Apply submits. Native forms (Textual's CommandForm, Qt's) inherit it beside their
framework's form or modal and supply the native hooks.
"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Coroutine
from dataclasses import dataclass, field as dc_field, fields as draft_fields, make_dataclass
from typing import Annotated

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.cli_verbs.cli_command import TargetAction, TargetField
from agent_comms.cli_verbs.target_fields import ChoiceTargetField
from python_introspect.nominal.field_codec import compile_decoder
from agent_comms.execution.provider_account import DEFAULT_PROVIDER_ACCOUNT, ProviderAccount
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.settings_tools import CommsSetAgentSettingsTool
from agent_comms.transport.tools.sidebar import CommsPrepareTargetActionTool
from formbridge.forms.declared_fields import DeclaredField, DeclaredMetadata, Multiline
from formbridge.forms.form_following import FollowingForm
from formbridge.operations import OperationKind
from objectstate import DottedFieldPath, ObjectState
from python_introspect import FieldLabel
from python_introspect.choices import LabelledChoices
from toad.client.commands import CommandRefused
from toad.client.pending import Applying, ChoicesPreparation, awaited
from toad.client.provider_login_presentation import ProviderLoginPresentation
from toad.no_worker import NO_TASK, NoTask
from toad.client.connection import CoreConnection


@awaited(Applying)
class CommandApply(OperationKind):
    """Apply on a command form: confirm its arguments with Core, then answer the form."""


@dataclass(eq=False)
class PreparedChoices(LabelledChoices, DeclaredMetadata):
    """The catalog last prepared for a draft, not another copy of its value."""
    parameter: ChoiceTargetField
    owner: CommandFormCore

    def labelled_choices(self):
        return self.parameter.choices

    def declares(self):
        yield from self.parameter.editor_declarations
        yield from super().declares()


class CommandText(Multiline):
    """Multiline hint for command text fields. Native editors register for it."""


class FinishesForm:
    """Commits whatever is still being edited into the owned form."""

    form: FollowingForm

    def finish(self) -> None:
        """Commit whatever is being edited into the form state."""
        self.form.finish()



class CommandFormCore(FinishesForm, ProviderLoginPresentation):
    """Shared Apply state machine for native command forms.

    Textual's ``CommandForm`` and Qt's ``QtCommandForm`` inherit this: they supply the
    three native hooks (``apply_enabled``, ``set_apply_enabled``, ``handle_submission``)
    plus the hooks ``CommandDraft`` already declares; the Apply flow itself lives here
    once. Previously both frontends restated the state machine with minor variations,
    letting the two drift.
    """


    definition: TargetAction
    core: CoreAccess
    choices: dict[str, PreparedChoices]
    state: ObjectState
    target: str

    def init_draft(self, definition: TargetAction, target: str,
                   fields: tuple[TargetField, ...], core: CoreAccess) -> None:
        self.definition, self.target, self.core = definition, target, core
        self._provider_host = self.provider_host
        self._provider_task: asyncio.Task[int] | NoTask = NO_TASK
        self.choices = {}
        declarations = []
        for parameter in fields:
            hints = [FieldLabel(parameter.label), parameter.description]
            hints.extend(parameter.editor_hints(
                lambda item: self.choices.setdefault(item.name, PreparedChoices(item, self))))
            if parameter.multiline:
                hints.append(CommandText())
            declarations.append((parameter.name, Annotated[compile_decoder(parameter.plan.annotation).editor_annotation, *hints],
                                 dc_field(default=parameter.editor_default)))
        self.state = ObjectState(make_dataclass(type(self).__name__, declarations)())

    def open_draft(self) -> None:
        """The form is shown: follow its edits and prepare its choices."""
        self.state.on_resolved_changed(self.draft_changed)
        self.prepare_current()
        self.update_confirmation()

    def close_draft(self) -> None:
        self._provider_task.cancel()
        self.state.off_resolved_changed(self.draft_changed)

    def arguments(self) -> dict[str, object]:
        return {declared.name: self.state.get_resolved_value(declared.name)
                for declared in draft_fields(self.state.object_instance)}

    def validated_action(self, arguments) -> TargetAction:
        for name in self.choices:
            DeclaredField(self.state, DottedFieldPath(name)).validate(arguments[name])
        return self.definition.edited(arguments)

    def draft_changed(self, paths) -> None:
        self.prepare_current()
        self.update_confirmation()

    def prepare_current(self) -> None:
        """One preparation follows the current draft; an edit made during it is read when
        it compares its arguments again."""
        if not self.preparing():
            self.start_preparation(self.refresh_catalogs(self.arguments()))

    async def refresh_catalogs(self, arguments) -> None:
        """Refresh choice projections from Core until the arguments they were asked for
        are still the form's arguments. Core's answer only updates the choices: the action
        sent next is edited from the declared one again, never from the prepared answer,
        whose offered choices are not part of a request."""
        while self.draft_alive():
            edited = self.definition.edited(arguments)
            prepared = await self.draft_run_thread(
                lambda: self.core.call(CommsPrepareTargetActionTool(action=edited)))
            if not self.draft_alive():
                return
            current = self.arguments()
            if arguments != current:
                arguments = current
                continue
            for parameter in prepared.fields:
                if parameter.name in self.choices:
                    self.choices[parameter.name].parameter = parameter
                    self.repaint_choice(parameter.name)
            break
        if self.draft_alive():
            self.update_confirmation()

    @property
    @abstractmethod
    def provider_host(self) -> CoreConnection:
        """The Core connection that hosts this form's provider sign-in."""

    def check_provider_host(self) -> None:
        """A login never follows a form onto a different Core connection."""
        if self.provider_host is not self._provider_host:
            raise CommandRefused("The provider form's Core connection changed")

    async def connect_provider(
        self,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
        account_setting_path: str = "",
    ) -> None:
        """Use the connection's login host, then refresh choices without author edits."""
        if not self.draft_alive():
            raise CommandRefused("The provider form closed")
        self.check_provider_host()
        if action == "use":
            if account_setting_path:
                command = CommsSetAgentSettingsTool(scope="", values={account_setting_path: str(account)})
                await self.draft_run_thread(lambda: self.core.call(command))
                if self.draft_alive():
                    await self.refresh_catalogs(self.arguments())
            return
        operation = asyncio.create_task(
            self._provider_host.connect_provider(self, provider=provider, account=account, action=action)
        )
        self._provider_task = operation
        try:
            code = await operation
            if code:
                raise CommandRefused(f"Provider sign-in ended with status {code}")
            self.check_provider_host()
            if self.draft_alive():
                await self.refresh_catalogs(self.arguments())
        finally:
            self._provider_task = NO_TASK

    def preparation_failed(self, error: BaseException) -> None:
        """A catalog refresh failed; its original error is shown, the choices stay as they were."""
        self.show_confirmation("Could not load choices", False)
        self.draft_failed(error)

    def update_confirmation(self) -> None:
        self.reset_confirmed()
        if self.preparing():
            self.show_confirmation(ChoicesPreparation.label, False)
            return
        self.start_confirmation(self.read_confirmation(self.arguments()))

    async def read_confirmation(self, arguments) -> None:
        def read():
            try:
                return self.validated_action(arguments).confirmation, True
            except (TypeError, ValueError) as error:
                return str(error), False
        confirmation, valid = await self.draft_run_thread(read)
        if not self.draft_alive() or self.preparing():
            return
        if arguments != self.arguments():
            return
        self.show_confirmation(confirmation, valid and bool(confirmation))

    async def confirm_arguments(self) -> dict[str, object] | None:
        """What Apply submits, after the current preparation; None when choices failed to
        load, an editor holds a refusal, Core refuses the action, or the draft moved on."""
        if not await self.preparation_settled():
            return None
        if not self.draft_alive() or self.draft_refused():
            return None
        arguments = self.arguments()
        confirmed = self.is_confirmed()
        try:
            await self.draft_run_thread(
                lambda: self.validated_action(arguments).with_confirmation(confirmed))
        except CLI_FAILURES as error:
            self.draft_failed(error)
            self.update_confirmation()
            return None
        return arguments if self.draft_alive() and arguments == self.arguments() else None

    @abstractmethod
    def draft_alive(self) -> bool:
        """Whether the native form is still shown."""

    @abstractmethod
    async def draft_run_thread(self, work):
        """Run Core work off the native UI loop."""

    @abstractmethod
    def preparing(self) -> bool:
        """Whether a catalog refresh is running."""

    @abstractmethod
    def start_preparation(self, preparation: Coroutine) -> None:
        """Run a catalog refresh: a failure reaches ``preparation_failed``; when it ends
        the native form calls ``update_confirmation``."""

    @abstractmethod
    async def preparation_settled(self) -> bool:
        """Wait for the running refresh; False when it failed."""

    @abstractmethod
    def start_confirmation(self, reading: Coroutine) -> None:
        """Run a confirmation read, replacing one still running."""

    @abstractmethod
    def reset_confirmed(self) -> None:
        """Clear the user's confirmation; the action it confirmed may have changed."""

    @abstractmethod
    def show_confirmation(self, text: str, confirmable: bool) -> None:
        """Show the confirmation text, and the confirm control only when confirmable."""

    @abstractmethod
    def is_confirmed(self) -> bool:
        """Whether the user confirmed the operation."""


    @abstractmethod
    def draft_failed(self, error: BaseException) -> None:
        """Show an original failure through the native error owner."""

    @abstractmethod
    def repaint_choice(self, name: str) -> None:
        """Repaint the editor for a choice whose options changed."""


    def draft_refused(self) -> bool:
        return self.form.refused

    async def refresh_draft(self, definition: TargetAction, target: str,
                            fields: tuple[TargetField, ...], core: CoreAccess) -> bool:
        """Follow fresh declarations without replacing edits or an operation in progress."""
        if not self.apply_enabled() or self.preparing() or not self._provider_task.done():
            return False
        self.finish()
        if self.state.is_raw_dirty or self.draft_refused():
            return False
        defaults = {parameter.name: parameter.editor_default for parameter in fields}
        signature_defaults = {
            name: declaration.default_value
            for name, declaration in self.state.parameter_structure.declarations.items()
        }
        if defaults == signature_defaults:
            if (self.definition == definition and self.target == target
                    and self.core == core and self.arguments() == defaults):
                return True
        self.close_draft()
        self.form.leave_state()
        self.init_draft(definition, target, fields, core)
        await self.replace_draft_form()
        self.open_draft()
        return True

    @abstractmethod
    async def replace_draft_form(self) -> None:
        """Replace native controls and settle their old work before opening the new draft."""

    def preparation_completed(self) -> None:
        """The native preparation settled; confirmation can read the current draft."""
        self.update_confirmation()

    def dismiss_control(self) -> None:
        """An embedded form discards its draft without closing the containing view."""
        for path in self.state.parameters:
            self.state.reset_parameter(path)

    async def confirm(self) -> None:
        """Apply the form: finish editing, disable Apply, read arguments, submit. The button
        is re-enabled only while the form is still alive."""
        if not self.apply_enabled():
            return
        self.finish()
        self.set_apply_enabled(False)
        try:
            arguments = await self.confirm_arguments()
            if arguments is not None:
                await self.handle_submission(arguments)
        finally:
            if self.draft_alive():
                self.set_apply_enabled(True)

    @abstractmethod
    def apply_enabled(self) -> bool:
        """Whether Apply will act on a press right now. Used to short-circuit a second press
        while a confirm is already running."""

    @abstractmethod
    def set_apply_enabled(self, enabled: bool) -> None:
        """Enable or disable Apply. Called at the top and bottom of ``confirm``."""

    @abstractmethod
    async def handle_submission(self, arguments: dict[str, object]) -> None:
        """The arguments ``confirm_arguments`` cleared: forward them to the native sink —
        dismiss a modal with them on Textual, set the Qt future and accept on Qt."""
