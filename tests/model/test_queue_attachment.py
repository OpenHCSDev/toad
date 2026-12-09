"""A queue attachment authorizes human input only from its original bound scope."""

from agent_comms.execution.acp_extension import (
    AvailableQueueProjection,
    LiveQueueScope,
    NoQueueScope,
    PendingQueueProjection,
    QueueChangedUpdate,
)
from agent_comms.projects.checkouts import Checkout
import os

import pytest
from agent_comms.execution.child_process import ProcessIdentity
from agent_comms.nominal.field_codec import AcpSessionId
from agent_comms.registry.threads import NativeThread

from support.roots import installed_wire

from toad.acp.queue_attachment import QueueAttachment


def declared_scope(tmp_path):
    comms = installed_wire(tmp_path / "wire")
    owner = ProcessIdentity.capture(os.getpid())
    comms.registry.declare(NativeThread("source", frozenset(), Checkout(tmp_path),
                                  process_identity=owner))
    return comms, LiveQueueScope(
        session_id=AcpSessionId("source"), claimed_identity=comms.registry.snapshot().claimed_identity("source"), owner=owner,
    )


def test_capture_before_binding_is_refused():
    with pytest.raises(ValueError, match="queue"):
        QueueAttachment().input_identity(NoQueueScope())


def test_prebinding_receipt_keeps_first_observation_pending(tmp_path):
    _comms, scope = declared_scope(tmp_path)
    attachment = QueueAttachment()
    attachment.begin(AcpSessionId("source"))
    attachment.callback(QueueChangedUpdate(scope, 1, AvailableQueueProjection()), AcpSessionId("source"))
    assert isinstance(attachment.projection, PendingQueueProjection)


def test_capture_after_binding_names_the_bound_scope(tmp_path):
    comms, scope = declared_scope(tmp_path)
    attachment = QueueAttachment()
    token = attachment.begin(AcpSessionId("source"))
    attachment.bind(QueueChangedUpdate(scope, 0, AvailableQueueProjection()), AcpSessionId("source"), token)
    assert attachment.input_identity(scope) == scope.claimed_identity


def test_capture_after_a_replacement_begins_is_refused(tmp_path):
    comms, scope = declared_scope(tmp_path)
    attachment = QueueAttachment()
    token = attachment.begin(AcpSessionId("source"))
    attachment.bind(QueueChangedUpdate(scope, 0, AvailableQueueProjection()), AcpSessionId("source"), token)
    attachment.begin(AcpSessionId("source"))  # keeps the old observed scope behind a pending projection
    with pytest.raises(ValueError, match="Checking input queue"):
        attachment.input_identity(scope)


def test_input_start_members_dispatch_before_queue_revision_checks(tmp_path):
    from agent_comms.execution.acp_extension import (
        IdentifiedInputStarted,
        UnidentifiedInputStarted,
    )
    from agent_comms.nominal.field_codec import InputId

    _, scope = declared_scope(tmp_path)
    attachment = QueueAttachment()
    token = attachment.begin(AcpSessionId("source"))
    native_id, input_id = InputId.mint(), InputId.mint()
    unidentified = UnidentifiedInputStarted("routed", scope, 1, native_id)
    assert attachment.started(unidentified, AcpSessionId("source")) == ()
    identified = IdentifiedInputStarted("queued", scope, 2, native_id, input_id)
    assert attachment.started(identified, AcpSessionId("source")) == ()
    _, starts = attachment.bind(
        QueueChangedUpdate(scope, 1, AvailableQueueProjection()), AcpSessionId("source"), token,
    )
    assert starts == (identified,)
    assert attachment.started(identified, AcpSessionId("source")) == ()
    newer = IdentifiedInputStarted("queued", scope, 3, native_id, input_id)
    assert attachment.started(newer, AcpSessionId("source")) == (newer,)
