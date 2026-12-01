"""The settings screen both frontends inherit: one form per declared page over the saved
settings' state, a search across every page, edits flushed before a save, and discard.

Textual's `SettingsScreen` and Qt's `QtSettingsScreen` add only their native layout,
tabs and keys, and save the file once the screen closes (Textual awaits the save in its
worker; Qt writes synchronously, since Qt may close the dialog after its loop has stopped).
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping

from formbridge.forms.declared_fields import FormPage

from toad.client.lazy_pages import LazyPages
from toad.form_family import FieldForm
from toad.preferences import SavedSettings

class SettingsSession:
    """A screen editing the app's saved settings: while it is open a save first takes the
    edits typed on it but not yet left, and discard throws away what is not saved. Qt's
    `QtSettingsScreen` (OpenHCS's Config window) is this alone; Textual's adds its pages."""

    @property
    def edited_settings(self) -> SavedSettings:
        """The settings this screen edits: the app's saved settings."""
        return self.app.saved_settings

    def start_editing(self) -> None:
        """While open, a save first takes the edits typed here but not yet left."""
        self.edited_settings.open_edits.append(self.finish)

    def stop_editing(self) -> None:
        self.edited_settings.open_edits.remove(self.finish)

    @abstractmethod
    def finish(self) -> None:
        """Send every edit typed on the screen but not left yet."""

    def discard(self) -> None:
        """Throw away the edits not yet saved; the forms repaint from the restored state."""
        self.edited_settings.discard()


class SettingsEditing(SettingsSession, LazyPages[FormPage, FieldForm]):
    """Every setting the user may edit, one form per declared page, searched by label. A
    page's form is built the first time the page is shown (`LazyPages`); edits, search and
    discard reach the pages built so far, and a page built later starts from the search."""

    listed: Mapping[FormPage, Callable[[], FieldForm]]
    """Every declared page, in declaration order, and how to build its form."""
    term: str = ""

    @classmethod
    @abstractmethod
    def form_type(cls) -> type[FieldForm]:
        """The frontend's form class; its `pages` builds this screen's forms."""

    def build_pages(self) -> None:
        self.listed = self.form_type().pages(self.edited_settings.state)
        self.pages = {}

    def realize_page(self, page: FormPage) -> FieldForm:
        form = self.listed[page]()
        self.page_realized(form)
        if self.term:
            form.filter(self.term)
        return form

    def page_realized(self, form: FieldForm) -> None:
        """A page's form was just built: the frontend draws it in its theme and follows the
        state it edits."""

    def finish(self) -> None:
        """Send every edit typed on any page but not left yet."""
        for form in self.pages.values():
            form.finish()

    def filter_pages(self, term: str) -> None:
        self.term = term
        for form in self.pages.values():
            form.filter(term)
