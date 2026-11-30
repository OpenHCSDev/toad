from toad.block_navigation import CategorizedBlock, ConversationBlock

from agent_comms.ui_model.message_category import UserCategory
from textual.app import ComposeResult
from textual import containers
from toad.widgets.line_markdown import LineMarkdown

from toad.client.line_blocks import MessageBody, UserRole
from toad.message_rows import RouteHeader
from toad.message_rows import MessageClock, LiveMessageClock
from toad.widgets.message_divider import MessageDivider
from agent_comms.ui_model.message_category import MessageCategory
from toad.commit_claims import UserInputPresentation
from toad.commit_claims import CAPTURED_CLAIM, CommitClaim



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
        for header in self.headers:
            yield MessageDivider(header.header, clock=self.clock)
        # The same Body block committed history draws for this message.
        yield LineMarkdown(self.content, bar=UserRole, body=MessageBody)

    def get_clipboard_text(self) -> str:
        return self.content
