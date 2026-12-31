"""A thread's branch of the conversation tree: Core's typed fields, read as one answer and drawn by
walking them. A frontend declares one line per class of node (`BranchLine`); a new field of the
branch, or a new kind of group in it, is drawn by the line that shows its class."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import fields
from itertools import chain
from typing import Self

from agent_comms.transport.tools.sidebar import ThreadBranch
from python_introspect.nominal.field_codec import ReportedError
from formbridge.forms.declared_fields import DeclaredViews

from toad.client.branch_source import BranchSource, ThreadBranchSource
from toad.session_observation import SessionObservation


class BranchObservation(SessionObservation):
    """The branch a view shows, one read at a time; a failed read keeps the last and says why."""

    errors = (*SessionObservation.errors, ReportedError)

    def source(self, view) -> BranchSource:
        return view.branch_source

    async def read(self, agent: ThreadBranchSource) -> ThreadBranch:
        return await agent.access.preparation.run_thread(agent.read)

    def publish(self, view, result: ThreadBranch) -> None:
        view.show_branch(branch_nodes(result))

    def failed(self, view, error) -> None:
        view.branch_unavailable(error)


def branch_nodes(branch: ThreadBranch) -> tuple[object, ...]:
    """What a thread's branch holds, in the order Core declares it; a field of several nodes holds
    each of them."""
    held = (getattr(branch, declared.name) for declared in fields(branch))
    return tuple(chain.from_iterable(nodes if isinstance(nodes, tuple) else (nodes,) for nodes in held))


class BranchLine(DeclaredViews):
    """One line of a drawn branch. A frontend's line declares the Core class it shows; the family
    finds it by a node's class and its parents, so a subclass of a shown class needs no line."""

    @classmethod
    def shown_in(cls, node: object, strip) -> bool:
        """Whether `node` has anything to say now."""
        return True

    @classmethod
    @abstractmethod
    def for_node(cls, node: object, strip) -> Self:
        """The line drawn for `node` in `strip`."""

    @classmethod
    def nodes(cls, node: object) -> tuple[object, ...]:
        """What is drawn under `node`."""
        return ()

    @classmethod
    def draw_nodes(cls, nodes: Iterable[object], group, strip) -> None:
        """Keep a line for each node of `nodes` in `group`, and under each what it holds."""
        for node in nodes:
            line = cls.showing(type(node).__mro__)
            if line.shown_in(node, strip):
                with group.group(line.for_node(node, strip)) as members:
                    cls.draw_nodes(line.nodes(node), members, strip)


class BranchGroupMember(BranchLine):
    """Shared group-node expansion contract for both Qt (`BranchGroupLine`) and Textual (`BranchGroupRow`)."""

    @classmethod
    def shown_in(cls, node, strip) -> bool:
        return bool(node.members())

    @classmethod
    def nodes(cls, node) -> tuple[object, ...]:
        return node.members()
