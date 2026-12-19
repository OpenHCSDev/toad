from __future__ import annotations

from toad.setting_declarations import Effect

from formbridge.forms.declared_fields import DeclaredField


@Effect
def list_chrome(app, field: DeclaredField) -> None:
    app.follow_list_chrome()


@Effect
def overlays(app, field: DeclaredField) -> None:
    app.follow_overlays()


@Effect
def sidebar_chrome(app, field: DeclaredField) -> None:
    app.follow_sidebar_chrome()
