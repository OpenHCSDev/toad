# Core5515 client join — published, not merged

Now: Published Core70b58c85a72ac8bc0a565c5ff48af6c90981eee1 (Core5544) and App3b42653e86c71a50860b4f166300e28ee387dcb3 (App2600). Actual matched Qt/plain-st pairs exercised channel refresh and frozen replacement rejection below. Direct handoff sent to session-store (47466); its scoped channel-history review found no regression (47521). Provider/PTY/settings changes are outside that disposition.
Uncommitted: Separate TerminalOutput work; the relationship/channel join is committed and pushed. Core remote-login carry0e8299462 is local and is NOT the qualified Core70 dependency.
Next: Finish remaining menu/Tags and populated native-picker acceptance, complete shared terminal binding, and land the coherent dependent set. Full structural audit/NEW0 and installed acceptance remain unfinished.

## Exact sources

- Published App2600 baseline e14753a43bdae4f78e0b4bf2bb252eabffaf6b7a.
- Core5544 baseline3af4f20c159ff91be55391b23a7f5b9b0e2c99b8.
- Actual Core5515 OPEN head b3ceea350b0dcd72ea0be10f41febbeddd16f512. Whole PR has85554a699 and b3ceea350, eight files (+223/-36 against its merge base), not only the final six-file commit.
- Local carry85554a699 ->35f177698; b3ceea350 ->27981c329. Second carry's two import conflicts resolved by retaining existing metaclass_registry.DeclaredFamily and adding MroDispatch/handles and ThreadLookup. No other conflict. Actual carry1d7cee7a EXIT0 and complete diff/stat read. Both carries are now in published Core70b58c85a72ac8bc0a565c5ff48af6c90981eee1; the following extraction notes record how that head was prepared.

## Traced facts and edits

Core RelationshipEntry.identity defaults to display target for ordinary rows; FrozenEntryIdentity overrides with str(lookup). Groups and CommsRelationshipSnapshot.current_entry use that key, and revalidates checks identity plus kept_by/incarnation. entry.target remains presentation/navigation name.

NRA qualified cross-repo query3c3111e6 EXIT0 read actual Core declarations and all App uses; full output in history-5515-qualified-query.log. Previous bare query returned2 with READ only; explicit qualified batch with --root/--with succeeded. No blanket query capability failure is claimed.

Applied targeted product changes only where no structural move was needed:
- QtRelationshipItem key = entry.identity.
- RelationshipRows.keys_for_threads yields identity after existing names_thread_in filtering.
- ThreadCommsSidebar.member_keys and selection_for use identity.
- Existing shared open_current_relationship continues to reread via original service and call snapshot.current_entry(group, earlier), then navigates entry_target(current). No independent name lookup, fallback or incarnation bypass added.

Snapshot type rename is now applied across all four AST-discovered App consumers: CommsRelationshipSnapshot imports/annotations match carried Core. Channel wiring at this intermediate preparation step was source-complete; later physical qualification is recorded below, with its exact limits. Original native rename preview a342d164 completed/native1 (operation9976eb548a564e2c976cef7959d1627d): parsed3012 modules/27.2s, then NeedsInput because carried Core no longer declares old ThreadCommsSnapshot. No apply/replay. Reported consumer-only external-rename capability gap to #nra45574; continuing targeted product migration without alias. Snapshot-use discovery f7376caf is the new bounded read-only query, not a codemod resubmission.

## Current channel join and receipts

- ChannelConversation declares Comms through ChannelSidebarPanel; DmConversation retains DmSidebarPanel members. TUI panel construction derives this roster; Qt Comms reads the view's sidebar_relationship_identity. Thread-only heads and Shadow controls stay off channel subjects.
- BoundBusIdentity owns bus binding/refresh; ThreadIdentity composes it with its existing named-thread parent and ChannelViewAddress composes it independently. No fake thread incarnation for channels.
- Cold class probe history-279-channel-probe-after-spec.log EXIT0: ThreadIdentity dataclass fields remain owner/root; thread/channel bound roots and names correct; DM panels Comms/Changes/Terminal, channel Comms only; both actual Qt/TUI panel classes resolve their source identity.
- Initial actual joined startup44d1bcc7 rendered qt-startup.png/tui-startup.png under scratch/history-279-before, then timeout180s/124. Not channel behavior or clean Quit evidence.
- NRA full extraction preview81d1319dd67647e8ab8e8f290fd33023 completed0/reaped. Second print-diff03254c53d7ef40e79298688e220a2f82 queued below memory forecast, cancelled/reaped. File-only a73a059c3d414471a9b93c52e0cf8e6f completed1/reaped asking for destination package home; zero apply.
- Documented SDK extraction under Linux RLIMIT_AS soft/hard768MiB: initial preview needed a real client→thread_identity edge; added existing session_scope.py to source/package homes. Reviewed joined preview, then APPLIED clean:1 created,1 modified,written2,EXIT0. Logs history-279-bound-sdk-joined-preview.log and history-279-bound-sdk-apply.log. No server peak/reserve/forecast changed.
- Cold import exposed conversation→thread_sidebar_declarations→sidebar_panels→session_tracker cycle. NRA query PanelSpec --include-tests found all25 refs; native extract_symbol_closure_operation moved just PanelSpec to client/panel_spec.py and retargeted8 consumers. Reviewed preview EXIT0,224628KiB RSS; actual post-apply cold probe EXIT0. Full source audit still unfinished.

## Actual joined channel runs

- Matched source-overlay pair2766359: a real TUI channel message refreshed already-open Qt Comms0→1 without reopening. Both channel views hide thread-only controls; outbound navigation opens the original thread.
- Pair2808413 retained the original frozen-probe lookup after withdrawal and same-name redeclaration. Real double-clicks in Qt and TUI, plus Return in TUI, stayed on #comms with no replacement tab. Lifecycle probe printed current_entry(earlier)=None, then reached its3s timeout; this is NOT EXIT0.
- Both pairs ended at their command bounds, not clean Quit. The later Qt post-await bound-owner predicate and TUI abstract-contract dedup are in App3b, but no delayed in-flight view-switch race is physically qualified.
- Source-overlay proof is not installed qualification. Screenshots are under scratch/provider-runtime-matched/ and scratch/picker-single-identity/; the provider receipt records the matched interpreter and overlay.

## Boundaries

No new unit suite or live install by this work. Namespace cutover and latest-main Core/APK activation proceed independently. Exact published joined heads and these physical limits were handed to session-store in47466. Its47521 source disposition found no regression in carried history, identity-keyed Qt/TUI rows, ChannelViewAddress binding or the shared navigation path. Retained trace: session-store .verification/channel-frame/joined-source-review.md. Its final bare-property query was ambiguous (overall exit2), not an audit success; no full NEW0 or approval of provider/PTY/settings changes is claimed. Core5515 is carried by this join and remains accounted for even while its original PR is open.

Current e147 startup Settings screenshot and independent clean-Quit evidence are documented separately in compact-presentation.md. App2600 PR body refreshed3c3111e6 EXIT0; no full audit/NEW0 or installed claim. Full audit's earlier queued operation remains cancelled/reaped; do not resubmit it blindly.
