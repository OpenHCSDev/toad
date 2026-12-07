"""Original output evidence outlives its optional native presentation."""

from agent_comms.transcript.transcript_wire import NativeCommittedPrefix

from toad.commit_claims import CapturedClaim, CommitSource, NativeCommitSource


class SessionOutput:
    def __init__(self) -> None:
        self.assistant = CapturedClaim()
        self.committed_source: CommitSource = CommitSource()

    def assistant_committed(self, source: NativeCommittedPrefix) -> None:
        self.assistant.seal(source)
        self.assistant = CapturedClaim()

    def round_committed(self, source: NativeCommittedPrefix) -> None:
        self.committed_source = NativeCommitSource(source)
