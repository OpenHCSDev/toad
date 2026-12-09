from agent_comms.ui_model.message_category import MessageCategory, UserCategory
from textual import containers
from textual.app import ComposeResult

from toad.block_navigation import CategorizedBlock, ConversationBlock
from toad.client.line_blocks import MessageBody, UserRole
from toad.commit_claims import CAPTURED_CLAIM, CommitClaim, UserInputPresentation
from toad.message_rows import LiveMessageClock, MessageClock, RouteHeader
from toad.widgets.message_divider import HeadedBody


class UserInput(
    ConversationBlock,
    UserInputPresentation,
    CategorizedBlock,
    containers.VerticalGroup,
):
    @property
    def message_category(self) -> type[MessageCategory]:
        return UserCategory

    def __init__(self, content: str, *, claim: CommitClaim = CAPTURED_CLAIM,
                 headers: tuple[RouteHeader, ...] = (), clock: MessageClock = LiveMessageClock()) -> None:
        super().__init__()
        self.content = content
        self.headers = headers
        self.clock = clock
        self.claim = claim

    def compose(self) -> ComposeResult:
        # The same Gap, Divider and Body blocks committed history draws for this message.
        yield HeadedBody(self.content, headers=tuple(header.header for header in self.headers),
                         clock=self.clock, bar=UserRole, body=MessageBody)

    def get_clipboard_text(self) -> str:
        return self.content
