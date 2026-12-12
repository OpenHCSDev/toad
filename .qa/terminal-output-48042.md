# Shared terminal output: actual Qt and plain-st TUI

Run `sol-comms-menu-ux-8dd2f3e8` used the current uncommitted TerminalOutput/provider-presentation work over App b6237cb12, the owned Core source, and the source overlays recorded in its launch command. This is source-overlay evidence, not installed acceptance.

On dynamically allocated isolated X displays 4 and 5, the actual Qt application and actual TUI in plain st opened the same private `menu-walkthrough` thread. Opened its right sidebar and selected Terminal in each native panel picker. Both existing terminal widgets started their real local shells. Submitted `printf '\033[32mMENU_SHARED_OUTPUT\033[0m\n'` through each visible command input. Both rendered green `MENU_SHARED_OUTPUT` followed by the shell prompt. This exercises the extracted output owner's real local PTY, stdin, ANSI parser and native rendering path.

Frames and logs: `/home/ts/.cache/agent-scratch/sol-comms-menu-ux/terminal-output-48042/`:
- `qt-terminal-open.png`, `tui-terminal-open.png`: real terminal panels and shell prompts.
- `qt-terminal-output.png`, `tui-terminal-output.png`: rendered ANSI output from the submitted command.
- `qt-new-thread.png`, `tui-new-thread.png`: actual command forms opened with the new provider-host capture; these initial frames still show catalog loading.
- `qt-quit-menu.png`, `tui-quit-menu.png`: native Quit menu entries.

The enclosing run exited **124** at its 300-second bound. Native Quit clicks were attempted but no clean child exits were reported. This is not clean-Quit acceptance. Process inspection afterward found no processes naming this scratch directory or launcher.

No hosted provider sign-in was started. This run does not qualify the remote stream, authentication, remote input/resize/cleanup, provider outcome, model application, phone layout, or installed cohort. Those remain separate obligations.

The same Qt run independently reproduced QA's relationship-sort button overlapping the Wire summary (`qt-sidebar.png`). Its layout repair follows this run; these frames do not verify the repair.
