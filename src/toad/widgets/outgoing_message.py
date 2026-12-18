"""A message this thread just sent on the bus, drawn live."""

from agent_comms.messaging.sent_message import PublishedSentMessage
from agent_comms.ui_model.message_category import OutboundCategory
from textual.app import ComposeResult
from textual.containers import VerticalGroup

from toad.block_navigation import CategorizedBlock, SeparatedBlock
from toad.client.history_notifications import NotificationTarget
from toad.client.notification_status import (
    CheckedNotifications,
    MessageQueueEntry,
    NotificationStatus,
)
from toad.commit_claims import CommitParticipant, OutgoingMessageClaim
from toad.message_rows import LiveMessageClock, MessageRow
from toad.response_delivery import ResponseDelivery
from toad.widgets.agent_response import AgentResponse
from toad.client.line_blocks import Divider
from toad.widgets.message_divider import HeadedBody
from toad.widgets.message_notifications import MessageNotifications
from toad.menus import MenuCommand
from toad.widgets.linked_rows import OpensLinks
from toad.menus import message_menu


class OutgoingMessage(
    NotificationTarget,
    OpensLinks,
    CommitParticipant,
    SeparatedBlock,
    CategorizedBlock,
    VerticalGroup,
):
    headed_body: HeadedBody

    def sticky_header(self, row: int) -> tuple[Divider, ...]:
        """The headers to pin over the window's top row, which is `row` of this message."""
        return self.headed_body.pinned(row)

    def __init__(self, publication: PublishedSentMessage, *, row: MessageRow, binding, request, show_header: bool = True):
        super().__init__()
        self.publication = publication
        self.message_row = row
        self.binding = binding
        self.request = request
        self.response = AgentResponse(publication.message.text,
                                      delivery=ResponseDelivery.from_route(row.route),
                                      headers=(row,) if show_header else (), clock=LiveMessageClock())
        self.headed_body = self.response.body

    @property
    def commit_claim(self):
        return OutgoingMessageClaim(self.publication)

    @property
    def message_reference(self):
        return self.publication.message.source

    def notification_targets(self):
        return (self,) if self.headed_body.headers and self.display else ()

    def queue_entries(self) -> tuple[MessageQueueEntry, ...]:
        return (MessageQueueEntry(self.message_reference, self.query_one(MessageNotifications).status),)

    @property
    def notification_references(self):
        return (self.message_reference,)

    async def show_notifications(self, results) -> bool:
        changed = False
        for status in CheckedNotifications.for_references(self.notification_references, results):
            if self.is_attached:
                changed |= self.query_one(MessageNotifications).show(status)
        return changed

    async def show_notification_status(self, status: NotificationStatus):
        """A failed read; an answer already shown stays until a new answer replaces it."""
        if self.is_attached:
            feedback = self.query_one(MessageNotifications)
            feedback.show(feedback.status.failed(status))

    @property
    def message_category(self):
        return OutboundCategory

    def compose(self) -> ComposeResult:
        yield self.response
        if self.headed_body.headers:
            yield MessageNotifications()

    def get_block_menu(self) -> tuple[MenuCommand, ...]:
        return message_menu(self.message_row)
