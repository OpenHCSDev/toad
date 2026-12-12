# Relationship-sort layout repair

QA48137 exposed `Mixed orders` painted over the Qt Comms Wire summary on App3b/Core70. The owned current source independently reproduced it in `terminal-output-48042/qt-sidebar.png`.

`QtThreadCommsPanel.__init__` constructs the existing QtRelationshipSort; its sort logic remains the shared RelationshipOrder. The panel column now contains that existing widget after the context row. Removed the panel's sidebar_controls override, so QtPanelMenu no longer takes the same widget for its separate header. The inherited ThreadSidebarPanelBody.sidebar_controls returns no header controls. One layout owns the button; no second sort mechanism or settings writer was added.

Actual paired source-overlay run `sol-comms-menu-ux-5cd0efc6` exited **0**, with both native applications closed through their hamburger Quit actions. It used the uncommitted owned App source, owned Core source and the qualified overlay roots recorded in the original launch command; not an installed cohort.

Frames under `/home/ts/.cache/agent-scratch/sol-comms-menu-ux/relationship-layout-48137/`:
- `qt-repaired.png`: Wire/root summary is unobscured; Mixed orders has its own row above the category controls.
- `tui-reference-settled.png`: unchanged actual plain-st TUI reference with its own sort row.
- `qt-sort-settled.png`: clicking the repaired button opens the existing Sent/Created/Active choices, all fully rendered. Escape dismisses without selecting or writing an order.

The apps were explicitly sized1050x950 on isolated1100x1000 X displays2 and3. This establishes desktop layout and picker opening only. It does not establish sort mutation, phone layout, ordered settings parents, rebind/four-edge acceptance, hosted login, whole-app NEW0, or installed acceptance.
