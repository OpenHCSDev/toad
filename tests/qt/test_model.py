"""A thread's model, in the real Qt client: its status line, its Coordination panel, /model."""

import os
import sys

from agent_comms.execution.process_identity import ProcessIdentity
from agent_comms.execution.runtime_observations import TranscriptModelUsage
from agent_comms.installer.harness_install import ClaudeCodeHarness
from agent_comms.pi_counts import ReportedCount
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_model import DeclaredModel, ThreadModel
from agent_comms.registry.threads import ExternalThread, NativeThread

from support.qt_client import drive


# Claude Code as the client finds it: its `initialize` answer lists the model the thread runs.
CLAUDE = """
import json, sys
models = [{"value": "claude-opus-4-6", "displayName": "Opus 4.6"}]
for line in sys.stdin:
    request = json.loads(line)
    print(json.dumps({"type": "control_response", "response": {
        "subtype": "success", "request_id": request["request_id"], "response": {"models": models}}}),
        flush=True)
"""


def test_status_line_panel_and_picker_name_the_model_a_thread_runs(workspace, monkeypatch, tmp_path):
    """A CLI inbox thread whose Claude Code bridge saw claude-opus-4-6 answer, and a native
    thread on anthropic/claude-opus-4-6: open each. Its status line names that model, the
    Coordination panel names the harness and model (the CLI) or the backend (native), and /model
    is offered and opens the picker with the model the thread runs marked current: the CLI
    thread's in the Claude Code group."""
    # The client's Core lists this declared catalog instead of asking Pi.
    monkeypatch.setenv("AGENT_COMMS_AGENT_MODELS", "anthropic/claude-opus-4-6,openai-codex/gpt-5.6-sol")
    comms = workspace.comms
    comms.registry.declare(ExternalThread(
        "model-cli", frozenset({"comms"}), Checkout(workspace.project),
        process_identity=ProcessIdentity.capture(os.getpid())))
    comms.agents.observe_runtime_info("model-cli", TranscriptModelUsage(
        model=ThreadModel.reported_by(ClaudeCodeHarness, "claude-opus-4-6"),
        context_used=ReportedCount(1200)))
    comms.registry.declare(NativeThread(
        "model-native", frozenset({"comms"}), Checkout(workspace.project),
        model=DeclaredModel("anthropic/claude-opus-4-6")))
    comms.messaging.send("model-cli", "model-native", "the CLI is here")
    comms.messaging.send("model-native", "model-cli", "the native thread is here")
    programs = tmp_path / "bin"
    programs.mkdir()
    claude = programs / "claude"
    claude.write_text(f"#!{sys.executable}\n{CLAUDE}")
    claude.chmod(0o755)
    drive(workspace, "model", PATH=f"{programs}{os.pathsep}{os.environ['PATH']}")
