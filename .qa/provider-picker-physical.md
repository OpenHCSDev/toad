# Actual provider/model picker inspection — unfinished repair

Tristan request #comms46134-d76a0d4ad0fe, accepted publicly46147; same lane as viewed-context overhaul. Sources: own App e147 baseline plus unpublished channel/identity/schema join; Core local27981c329, qualified retained dependency overlays, interpreter core458. This is not installed-main acceptance.

## Actual controls

Run27654d4b launched real Qt and plain st TUI on owned displays207/209, private unpaid bus history-279-channel-pair/bus. No model prompt was submitted or credentials entered.

1. Opened #comms by double-clicking actual channel row in both; opened right sidebar via actual edge handle.
2. TUI sent `channel-history check` using real composer. Its relationships refreshed from0 to1 message; Last inbound user (shown unavailable), Last outbound menu-walkthrough. Clicking outbound row then Return selected existing menu-walkthrough tab. Frozen/replacement-incarnation rejection not exercised.
3. Qt's still-open relationships retained0 messages; no live-refresh acceptance. TUI channel still showed No thread/Shadow despite intended hidden controls. Source repair continues.
4. Hamburger → New thread in both. Both forms visibly say Could not load choices. This is a preparation failure; original error is still to be read/reproduced, not diagnosed as a rendering issue.
5. Model → actual picker. Qt: full compact-window model page, empty list, No matching models, bottom Connect a provider. TUI: short centered popup atop the large form with default captions and empty list.
6. Qt Connect changes summary to `Run provider login from a terminal to connect a provider`, launching nothing. TUI Connect suspends to terminal login surface; no login was completed. Ctrl+C later left the TUI frontend absent; no clean-Quit claim.

Screenshots under `/home/ts/.cache/agent-scratch/sol-comms-menu-ux/history-279-channel-pair/`: qt/tui-new-thread.png, qt/tui-model-picker.png, qt/tui-connect-provider.png; channel-sidebar, channel-sent, row-open and refreshed screenshots separate.

## Traced owners

NRA owners query `model picker provider connection` identifies client/model_picker_core.py ModelSelectionCore, client/model_selection.py ThreadModelSelection and qt/model_selection.py QtModelSelection. Full query retained provider-owner-query.log.

- QtCatalogField → QtModelChoiceDialog.for_catalog_field → _connect_provider (qt/model_selection.py313) only sets label. It does not connect a provider.
- TUI CatalogFieldSelection.connect_provider (widgets/comms_command_dialog.py111) suspends app then execution.login.run_login; after0 refreshes original CommandForm catalogs/choices.
- Core execution/login.py LoginInvocation.prepare owns native package/node command, stripped launch environment, no-session/no-tools/login extension; run_login consumes it.
- ThreadModelSelection/PickingSignIn is the existing thread-specific shared selection owner; ThreadModelPicking.sign_in uses Core connection.agent_processes to admit local execution, then refreshes catalogue. Must preserve remote Core ownership instead of running local credentials on the wrong host.
- Formbridge DM46255 confirms CommandDraft.refresh_catalogs/guarded editor send and CommandFormCore Apply stay; prepared catalogs never replace draft authors. No shared provider implementation exists in CatalogChoiceSelection today.

## Follow-up: native terminal and populated catalogs

After native-backends matched the original extraction as definitely unstarted and installed parser40d4, the reviewed NRA extraction applied cleanly (created1/modified2/written3). QtTerminalPanel now lives below sidebar factories in qt/terminal_surface.py. Cold import of QtToadApp and QtProviderLoginDialog passed.

Actual source-overlay pair2684776 (`provider-native-after-extract`, displays207/209) opened both catalog pickers with422 models. Qt Connect launched the existing native Pi package inside the shared PTY surface. Escape dismissed Pi's startup announcement; Enter at `/login` showed the native authentication-method chooser. Top Back closed the login dialog and returned to the same422-model picker. No credentials were entered; successful authentication is untested. Screenshots: qt-connect.png, qt-login-after-escape.png, qt-provider-chooser.png, qt-login-dismissed.png. Qt log remained empty.

TUI Connect reproduced a different failure: Textual's suspended driver received continuing UI renders while `run_provider_login` awaited `asyncio.to_thread(run_login)`, producing `Driver must be in application mode`. The hook now runs blocking login inside suspension. This source change still needs a fresh actual run; pair2724484 (`provider-suspend-fixed`) starts that verification. Prior pair was explicitly stopped and its processes/displays verified gone, not called clean Quit.

Remote login remains agy's Core-host typed session boundary; existing local AgentProcesses policy stays intact. No remote credentials operation is implemented by this client change.

## Matched-runtime follow-up

Run2766359 (`provider-runtime-matched`, actual Qt/plain-st, displays207/209) uses the configured40d4 runtime with the same owned source overlays. The previous failure was an invalid verification combination: the private bus selected40d4's pi-comms-native while clients ran458. A live ConfigOptions/RootLaunch probe confirms configured and expected owner launchers now both40d4; validation was not changed.

TUI physically opened422-model picker -> Connect -> native Pi `/login` -> Enter -> native authentication-method chooser. Escape then Ctrl+D returned to the same422-model picker. No credentials entered. No files existed in the fresh TUI error directory after return. Screenshots tui-native-login.png, tui-auth-methods.png, tui-login-return.png. This qualifies local launch/cancel/return, not successful authentication or remote transport.

Channel exercise on this same pair: Qt #comms Comms stayed open at0 messages. TUI dismissed the form, opened #comms and sent `channel refresh after matched runtime` through the real composer. Without switching/folding/reopening Qt, its panel displayed1 message plus inbound user/unavailable and outbound menu-walkthrough. Both actual channel panels hide thread-only head/Shadow. Screenshots qt-channel-before.png, qt-channel-after.png, tui-channel-panel-after.png. Frozen replacement-incarnation rejection remains untested.

## Single model identity follow-up

Run2808413 (`picker-single-identity`, fresh private bus, actual Qt/plain-st on displays207/209, matched40d4 runtime and owned source overlays) loaded422 models. TUI New thread -> Model physically opened the populated picker. Screenshot tui-picker.png shows Aion/Amazon rows without the repeated appended identity; long Anthropic names still use ordinary ellipsis. RankedModel.identity_detail now supplies the same identity-display rule to both Qt plain labels and TUI styled rows. No credentials or prompt submitted.

Separate source correction: RelationshipPanel.open_current_relationship's default liveness predicate previously returned True unconditionally. It now compares the captured source identity with the current bound owner at each existing post-await check. TUI retains its stricter generation/attachment/screen predicate. This correction was made after run2808413 started; it is source-traced, not yet physically race-qualified.

The earlier suspension-only diagnosis is superseded by the matched-runtime traceback and actual successful local launch/cancel/return above. The synchronous suspension change remains, but no isolated causal claim is made for it.

## Frozen same-name replacement follow-up

On run2808413's actual private bus, declared ExternalThread frozen-probe with NoBridgeThreadStatus, sent one real private #comms message (seq1), captured channel relationships, withdrew that declaration, then declared a new frozen-probe. No agent/model was launched. Original birth1797024643.457927, replacement1797024644.4423137. Before: FrozenPersonEntry identity9e3a9cf2fb44259a22b18977720e4855, current_entry returned that row. After: FrozenUnavailableEntry preserved the same original lookup and available=False; current_entry rejected the earlier row. The short interpreter command printed every result before its3s timeout, so this is not an EXIT0 claim.

Then physically opened #comms and its Comms pane in actual Qt and plain-st TUI. Both show frozen-probe as Unavailable while the distinct replacement is visible in the left roster. Double-clicking the unavailable relationship row in both, plus Return in TUI, left #comms selected with no replacement tab. Screenshots qt-frozen-panel.png, tui-frozen-panel.png, qt-frozen-click.png, tui-frozen-click.png under picker-single-identity. TUI fresh error-directory search returned no files. This qualifies frozen replacement rejection on the actual private-bus lifecycle plus both rendered frontends; it does not exercise a deliberately delayed in-flight view switch.

## Next

Finish picker search/selection and remaining menu/Tags controls, then join agy's original typed remote provider session. Shared CommandDraft.connect_provider already owns local catalog flow in the retained edits. Full structural audit, NEW0, coherent publication and installed activation remain unfinished.
