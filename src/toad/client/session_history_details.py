"""Saved transcript availability and bus-input proof have separate owners."""
from __future__ import annotations


class SessionHistoryDetails:
    def __init__(self, transcript, native):
        self.transcript = transcript
        self.native = native

    @property
    def summary(self):
        parts = []
        if self.transcript is not None:
            parts.append(self.transcript.coverage.summary)
        status = self.native.status
        if status.summary:
            parts.append(status.summary)
        return parts

    def overview(self, activity_lines: tuple[str, ...]):
        return "\n\n".join([
            *self.summary,
            *activity_lines,
            *(str(item.render()) for item in (self.native,)
              if item.display),
        ])
