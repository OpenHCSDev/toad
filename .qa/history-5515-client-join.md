# Core5515 client join — in progress

Now: Both Core5515 commits carried; snapshot imports and frozen row keys migrated; channel subject and Comms eligibility wired into both frontends. Actual joined cold class probe EXIT0 after fixing PanelSpec import cycle by native extraction.
Uncommitted: App relationship/channel binding files plus native-created client/bus_identity.py and client/panel_spec.py, migrated PanelSpec consumer imports, and retained QA/verification. Core has two LOCAL/UNPUSHED carry commits.
Next: Exercise separate actual Qt/plain-st channel controls, selection refresh and replacement-incarnation rejection; correct any owner failures, then publish qualified joined heads.

## Exact sources

- Published App2600 baseline e14753a43bdae4f78e0b4bf2bb252eabffaf6b7a.
- Core5544 baseline3af4f20c159ff91be55391b23a7f5b9b0e2c99b8.
- Actual Core5515 OPEN head b3ceea350b0dcd72ea0be10f41febbeddd16f512. Whole PR has85554a699 and b3ceea350, eight files (+223/-36 against its merge base), not only the final six-file commit.
- Local carry85554a699 ->35f177698; b3ceea350 ->27981c329. Second carry's two import conflicts resolved by retaining existing metaclass_registry.DeclaredFamily and adding MroDispatch/handles and ThreadLookup. No other conflict. Actual 1d7cee7a EXIT0 and complete diff/stat read. Not published or qualified.

## Traced facts and edits

Core RelationshipEntry.identity defaults to display target for ordinary rows; FrozenEntryIdentity overrides with str(lookup). Groups and CommsRelationshipSnapshot.current_entry use that key, and revalidates checks identity plus kept_by/incarnation. entry.target remains presentation/navigation name.

NRA qualified cross-repo query3c3111e6 EXIT0 read actual Core declarations and all App uses; full output in history-5515-qualified-query.log. Previous bare query returned2 with READ only; explicit qualified batch with --root/--with succeeded. No blanket query capability failure is claimed.

Applied targeted product changes only where no structural move was needed:
- QtRelationshipItem key = entry.identity.
- RelationshipRows.keys_for_threads yields identity after existing names_thread_in filtering.
- ThreadCommsSidebar.member_keys and selection_for use identity.
- Existing shared open_current_relationship continues to reread via original service and call snapshot.current_entry(group, earlier), then navigates entry_target(current). No independent name lookup, fallback or incarnation bypass added.

Snapshot type rename is now applied across all four AST-discovered App consumers: CommsRelationshipSnapshot imports/annotations match carried Core. Channel wiring is source-complete but remains unqualified in the actual channel UI; do NOT claim the intermediate cohort ready. Original native rename preview a342d164 completed/native1 (operation9976eb548a564e2c976cef7959d1627d): parsed3012 modules/27.2s, then NeedsInput because carried Core no longer declares old ThreadCommsSnapshot. No apply/replay. Reported consumer-only external-rename capability gap to #nra45574; continuing targeted product migration without alias. Snapshot-use discovery f7376caf is the new bounded read-only query, not a codemod resubmission.

## Current channel join and receipts

- ChannelConversation declares Comms through ChannelSidebarPanel; DmConversation retains DmSidebarPanel members. TUI panel construction derives this roster; Qt Comms reads the view's sidebar_relationship_identity. Thread-only heads and Shadow controls stay off channel subjects.
- BoundBusIdentity owns bus binding/refresh; ThreadIdentity composes it with its existing named-thread parent and ChannelViewAddress composes it independently. No fake thread incarnation for channels.
- Cold class probe history-279-channel-probe-after-spec.log EXIT0: ThreadIdentity dataclass fields remain owner/root; thread/channel bound roots and names correct; DM panels Comms/Changes/Terminal, channel Comms only; both actual Qt/TUI panel classes resolve their source identity.
- Initial actual joined startup44d1bcc7 rendered qt-startup.png/tui-startup.png under scratch/history-279-before, then timeout180s/124. Not channel behavior or clean Quit evidence.
- NRA full extraction preview81d1319dd67647e8ab8e8f290fd33023 completed0/reaped. Second print-diff03254c53d7ef40e79298688e220a2f82 queued below memory forecast, cancelled/reaped. File-only a73a059c3d414471a9b93c52e0cf8e6f completed1/reaped asking for destination package home; zero apply.
- Documented SDK extraction under Linux RLIMIT_AS soft/hard768MiB: initial preview needed a real client→thread_identity edge; added existing session_scope.py to source/package homes. Reviewed joined preview, then APPLIED clean:1 created,1 modified,written2,EXIT0. Logs history-279-bound-sdk-joined-preview.log and history-279-bound-sdk-apply.log. No server peak/reserve/forecast changed.
- Cold import exposed conversation→thread_sidebar_declarations→sidebar_panels→session_tracker cycle. NRA query PanelSpec --include-tests found all25 refs; native extract_symbol_closure_operation moved just PanelSpec to client/panel_spec.py and retargeted8 consumers. Reviewed preview EXIT0,224628KiB RSS; actual post-apply cold probe EXIT0. Full source audit still unfinished.

## Boundaries

No new unit suite. No live install, namespace cutover or APK prerequisite. Latest-main Core activation and QA's latest-main APK work proceed independently. sol-pi-session-store requested exact final joined heads and actual Qt/plain-st channel receipt (45500); send after actual delivery, not this intermediate state.

Current e147 startup Settings screenshot and independent clean-Quit evidence are documented separately in compact-presentation.md. App2600 PR body refreshed3c3111e6 EXIT0; no full audit/NEW0 or installed claim. Full audit's earlier queued operation remains cancelled/reaped; do not resubmit it blindly.
