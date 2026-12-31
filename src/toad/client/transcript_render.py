from __future__ import annotations

import pickle
from dataclasses import dataclass, replace
from hashlib import sha256

from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.nominal.field_codec import ContentExclude
from agent_comms.transcript.transcript_wire import TranscriptPage
from toad.client.message_file_links import PageFiles
from toad.client.prepared_page import PreparedTranscriptPage
from toad.client.transcript_fragments import FragmentClasses, transcript_fragments
from toad.render_backend import ContentAddressedRenderTask, RenderPreparation
from toad.work_preparation import PreparationRuntime, RetainedBytesStorage


@dataclass(frozen=True)
class TranscriptPageRenderTask(RetainedBytesStorage[PreparedTranscriptPage], ContentAddressedRenderTask[PreparedTranscriptPage]):
    page: TranscriptPage
    classes: FragmentClasses
    files: PageFiles

    def preparation_digest(self, work: RenderPreparation[PreparedTranscriptPage]) -> bytes:
        """Read marks and coordination activity cannot change prepared content; the files its
        messages carry do."""
        return sha256(pickle.dumps(
            (FieldCodec.project(self.page, ContentExclude), self.files), protocol=5)).digest()

    def execute(self) -> PreparedTranscriptPage:
        """Prepare and measure one whole page in the worker that owns its result."""
        fragments = transcript_fragments(
            self.page.events,
            resolve_sent=self.page.resolve_sent_messages,
            classes=self.classes,
            files=self.files,
            owner=self.page.snapshot.thread.name,
        )
        return PreparedTranscriptPage.measured(self.page, fragments)

    async def prepared(self, runtime: PreparationRuntime) -> PreparedTranscriptPage:
        """Reuse immutable suppliers, never another read's page metadata."""
        prepared = await runtime.submit(RenderPreparation(self))
        return replace(prepared, page=self.page)
