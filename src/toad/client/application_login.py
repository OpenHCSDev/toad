"""Provider login from a native view's existing application."""

from toad.client.application import ClientApplication
from toad.client.provider_login_presentation import ProviderLoginPresentation


class ApplicationProviderLoginPresentation(ProviderLoginPresentation):
    """Application-backed views inherit their login host once."""

    app: ClientApplication

    @property
    def login_host(self) -> ClientApplication:
        return self.app
