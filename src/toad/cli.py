from __future__ import annotations

import asyncio
import importlib.util
import sys
import time
import logging
import os
import secrets
import shlex
import signal
import socket
import stat
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from urllib.parse import quote, urlsplit

import click
import rich
import platformdirs
from agent_comms.execution import launch_root
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.projects.checkouts import Checkout

import __main__
from aiohttp import web
from textual_serve.server import Server
from toad import about, get_version
from toad.application_lifetime import TerminalApplicationLifetime
from toad.client.agent_schema import AgentDefinition
from toad.app import ToadApp
from toad.client.connection import CoreConnection
from toad.client.local_connection import ClientLaunch
from toad.launch_binding import AgentAttached, AgentBinding, LaunchAgentRefused
from toad.preferences import SavedSettings


type Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


class BrowserEndpoint(ABC):
    """Where the server listens and the origin browsers address."""

    @property
    @abstractmethod
    def url(self) -> str: ...

    @property
    @abstractmethod
    def listens_on(self) -> str: ...

    @abstractmethod
    def listening(self) -> AbstractContextManager[socket.socket]: ...

    @property
    def authority(self) -> str:
        return urlsplit(self.url).netloc

    def addresses(self, request: web.Request) -> bool:
        hosts = request.headers.getall("Host", [])
        origins = request.headers.getall("Origin", [])
        if hosts != [self.authority]:
            return False
        if request.path == "/ws" and origins != [self.url]:
            return False
        return not origins or origins == [self.url]


@dataclass(frozen=True)
class LocalBrowserEndpoint(BrowserEndpoint):
    host: str
    port: int

    def __post_init__(self) -> None:
        if self.host not in {"localhost", "127.0.0.1"} or not 1 <= self.port <= 65535:
            raise ValueError(
                "Browser serving requires a loopback host and a valid port"
            )

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    @property
    def listens_on(self) -> str:
        return self.url

    @contextmanager
    def listening(self) -> Iterator[socket.socket]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            listener.bind((self.host, self.port))
            yield listener

    @property
    def cookie_name(self) -> str:
        return f"toad_web_session_{self.port}"


@dataclass(frozen=True)
class OwnerOnlyDirectory:
    """A directory only this user can enter."""

    path: Path

    @classmethod
    def user_runtime(cls) -> OwnerOnlyDirectory:
        return cls.decode(Path(platformdirs.user_runtime_dir()))

    @classmethod
    def decode(cls, path: Path) -> OwnerOnlyDirectory:
        path.mkdir(mode=0o700, exist_ok=True)
        status = path.lstat()
        if not stat.S_ISDIR(status.st_mode):
            raise RuntimeError(f"{path} is not a directory")
        if status.st_uid != os.getuid() or status.st_mode & 0o077:
            raise RuntimeError(
                f"{path} must be owned by uid {os.getuid()} with mode 0700, "
                f"found uid {status.st_uid} mode {stat.S_IMODE(status.st_mode):o}"
            )
        return cls(path)


@dataclass(frozen=True)
class TailnetBrowserEndpoint(BrowserEndpoint):
    """A 0600 unix socket that only ``tailscale serve`` (root) and its owner can open."""

    dns_name: str
    https_port: int
    directory: OwnerOnlyDirectory

    @property
    def url(self) -> str:
        if self.https_port == 443:
            return f"https://{self.dns_name}"
        return f"https://{self.dns_name}:{self.https_port}"

    @property
    def socket_path(self) -> Path:
        return self.directory.path / f"toad-serve-{self.https_port}.sock"

    @property
    def lock_path(self) -> Path:
        return self.directory.path / f"toad-serve-{self.https_port}.lock"

    @property
    def listens_on(self) -> str:
        return (
            f"unix:{self.socket_path} "
            f"(tailscale serve --bg --https={self.https_port} unix:{self.socket_path})"
        )

    @contextmanager
    def listening(self) -> Iterator[socket.socket]:
        from agent_comms_hooks.process_claim import ProcessSingleton

        with (
            ProcessSingleton(self.lock_path).claimed(),
            socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener,
        ):
            self.socket_path.unlink(missing_ok=True)
            listener.bind(str(self.socket_path))
            try:
                self.socket_path.chmod(0o600)
                yield listener
            finally:
                self.socket_path.unlink(missing_ok=True)


class BrowserAccess(ABC):
    async def dispatch(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        return self.secure(await self.respond(request, handler))

    @abstractmethod
    async def respond(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse: ...

    @staticmethod
    def secure(response: web.StreamResponse) -> web.StreamResponse:
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": "frame-ancestors 'none'",
                "X-Frame-Options": "DENY",
            }
        )
        return response


class RejectedBrowserAccess(BrowserAccess):
    async def respond(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        return web.Response(status=403)


class AuthenticatedBrowserAccess(BrowserAccess):
    async def respond(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        return await handler(request)


@dataclass(frozen=True)
class BootstrapBrowserAccess(BrowserAccess):
    authentication: LocalBrowserAuthentication

    async def respond(
        self, request: web.Request, handler: Handler
    ) -> web.StreamResponse:
        response = web.Response(status=303, headers={"Location": "/"})
        response.set_cookie(
            self.authentication.endpoint.cookie_name,
            self.authentication.capability,
            httponly=True,
            samesite="Strict",
            path="/",
        )
        return response


class BrowserAuthentication(ABC):
    endpoint: BrowserEndpoint

    def decode(self, request: web.Request) -> BrowserAccess:
        if not self.endpoint.addresses(request):
            return RejectedBrowserAccess()
        return self.credential(request)

    @abstractmethod
    def credential(self, request: web.Request) -> BrowserAccess: ...

    @property
    @abstractmethod
    def entry_url(self) -> str: ...


@dataclass(frozen=True)
class TailnetBrowserAuthentication(BrowserAuthentication):
    """The tailnet login ``tailscale serve`` attaches to each request is the credential."""

    endpoint: TailnetBrowserEndpoint
    owner_login: str

    @classmethod
    def from_status(cls, https_port: int) -> TailnetBrowserAuthentication:
        from agent_comms.transport.tailnet_buses import TailnetBuses

        me = TailnetBuses.this_machine()
        endpoint = TailnetBrowserEndpoint(
            me.dns_name, https_port, OwnerOnlyDirectory.user_runtime()
        )
        return cls(endpoint, me.owner_login)

    def credential(self, request: web.Request) -> BrowserAccess:
        if request.headers.getall("Tailscale-User-Login", []) == [self.owner_login]:
            return AuthenticatedBrowserAccess()
        return RejectedBrowserAccess()

    @property
    def entry_url(self) -> str:
        return f"{self.endpoint.url}/"


@dataclass(frozen=True)
class LocalBrowserAuthentication(BrowserAuthentication):
    endpoint: LocalBrowserEndpoint
    capability: str = field(
        default_factory=lambda: secrets.token_urlsafe(32), repr=False
    )

    @property
    def entry_url(self) -> str:
        return f"{self.endpoint.url}/?token={quote(self.capability)}"

    def accepts(self, candidate: str) -> bool:
        return secrets.compare_digest(
            candidate.encode("utf-8", errors="surrogatepass"),
            self.capability.encode("ascii"),
        )

    def credential(self, request: web.Request) -> BrowserAccess:
        match request.path, request.query.getall("token", []):
            case "/", [token] if request.method == "GET" and self.accepts(token):
                return BootstrapBrowserAccess(self)
            case "/", [_, *_]:
                return RejectedBrowserAccess()
        if self.accepts(request.cookies.get(self.endpoint.cookie_name, "")):
            return AuthenticatedBrowserAccess()
        return RejectedBrowserAccess()


class ToadWebServer(Server):
    """Keep the vendor server/child path; check access before every route."""

    def __init__(
        self,
        command: str,
        authentication: BrowserAuthentication,
        *,
        title: str | None = None,
    ) -> None:
        if version("textual-serve") != "1.1.3":
            raise RuntimeError("Browser serving requires reviewed textual-serve 1.1.3")
        endpoint = authentication.endpoint
        super().__init__(command, title=title, public_url=endpoint.url)
        self.authentication = authentication

    @classmethod
    def run_toad(
        cls, authentication: BrowserAuthentication, toad_args: tuple[str, ...]
    ) -> None:

        assert __package__ is not None
        command = shlex.join(
            [sys.executable, "-m", __package__, *(toad_args or (".",))]
        )
        server = cls(command, authentication, title="Agent Comms")
        TerminalApplicationLifetime.set_process_title("toad serve")
        server.serve()

    def serve(self, debug: bool = False) -> None:
        self.debug = debug
        self.initialize_logging()
        loop = asyncio.new_event_loop()
        loop.add_signal_handler(signal.SIGINT, self.request_exit)
        loop.add_signal_handler(signal.SIGTERM, self.request_exit)
        with self.authentication.endpoint.listening() as listener:
            web.run_app(
                self._make_app(),
                sock=listener,
                handle_signals=False,
                loop=loop,
                print=lambda *args: None,
            )

    def initialize_logging(self) -> None:
        super().initialize_logging()
        logging.getLogger("aiohttp.access").disabled = True

    async def on_startup(self, app: web.Application) -> None:
        self.console.print("Toad browser (keep this URL private):")
        self.console.print(self.authentication.entry_url)
        self.console.print(f"Listening on {self.authentication.endpoint.listens_on}")

    async def _make_app(self) -> web.Application:
        app = await super()._make_app()

        @web.middleware
        async def local_capability(
            request: web.Request, handler: Handler
        ) -> web.StreamResponse:
            return await self.authentication.decode(request).dispatch(request, handler)

        async def on_response_prepare(
            request: web.Request, response: web.StreamResponse
        ) -> None:
            BrowserAccess.secure(response)

        app.middlewares.append(local_capability)
        app.on_response_prepare.append(on_response_prepare)
        return app


async def get_agent_binding(connection: CoreConnection, launch_agent: str) -> AgentBinding:
    """The launch's agent, chosen by the same owner Qt's launch asks: its connection."""
    try:
        return await AgentBinding.launched(launch_agent, connection.agent_processes)
    except LaunchAgentRefused as error:
        raise click.BadParameter(str(error), param_hint="-a / --agent") from error


class DefaultCommandGroup(click.Group):
    def parse_args(self, ctx, args):
        if "--help" in args or "-h" in args:
            return super().parse_args(ctx, args)
        if "--version" in args or "-v" in args:
            return super().parse_args(ctx, args)

        # The launch's connection and the conversation it opens; apps receive this captured value.
        ctx.obj = ClientLaunch.startup(args)
        # Check if first arg is a known subcommand
        if not args or args[0] not in self.commands:
            # If not a subcommand, prepend the default command name
            args.insert(0, "run")
        return super().parse_args(ctx, args)

    def format_usage(self, ctx, formatter):
        formatter.write_usage(ctx.command_path, "[OPTIONS] PATH OR COMMAND [ARGS]...")


class AcpCommand(click.Command):
    """Decode the two raw project spellings into Click's original value slot."""

    def parse_args(self, ctx, args):
        remaining = super().parse_args(ctx, args)
        project_option = ctx.params.pop("project_option")
        if project_option is not None:
            ctx.params["project_dir"] = project_option
            ctx.set_parameter_source(
                "project_dir", ctx.get_parameter_source("project_option")
            )
        return remaining


@click.group(cls=DefaultCommandGroup, invoke_without_command=True)
@click.option("-v", "--version", is_flag=True, help="Show version and exit.")
@click.pass_context
def main(ctx, version):
    """🐸 Toad — AI for your terminal."""
    launch_root.started()
    # Toad's entry is its package __main__, whichever launcher ran it: say so, as `python -m
    # toad` does. A console script leaves __main__ without a spec, so every spawned helper
    # (render workers, the observation service) re-runs the script and imports the whole app
    # before its own work; a `.__main__` spec is the one spawn skips (multiprocessing/spawn.py).
    __main__.__spec__ = importlib.util.find_spec(".__main__", __package__)
    if version:

        click.echo(get_version())
        ctx.exit()


# @click.group(invoke_without_command=True)
# @click.pass_context
@main.command("run")
@click.argument("project_dir", metavar="PATH", required=True)
@click.option("-a", "--agent", metavar="AGENT", default="")
@click.pass_obj
def run(launch: ClientLaunch, project_dir: str, agent: str = "1"):
    """Run an installed agent. `--open NAME` (a thread, or #channel) opens that conversation
    once the saved tabs are back."""

    project = FieldCodec.decode(Checkout, project_dir).resolved(strict=True)



    binding = asyncio.run(get_agent_binding(launch.connection, agent))
    app = ToadApp(
        agent_binding=binding,
        project_dir=project,
        connection=launch.connection,
        opening=launch.opening,
    )
    app.run_terminal()


@main.command("acp", cls=AcpCommand)
@click.argument("command", metavar="COMMAND")
@click.argument("project_dir", metavar="PATH", default=None)
@click.option(
    "--session",
    "session_id",
    default=None,
    callback=lambda _context, _option, value: FieldCodec.decode(
        AcpSessionId | NoAcpSessionId, value
    ),
    help="Resume an existing ACP session instead of creating a new one.",
)
@click.option(
    "-t",
    "--title",
    metavar="TITLE",
    help="Optional title to display in the status bar",
    default=None,
)
@click.option("-d", "--project-dir", "project_option", metavar="PATH", default=None)
@click.pass_obj
def acp(
    launch: ClientLaunch,
    command: str,
    title: str | None,
    project_dir: str | None,
    session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
) -> None:
    """Run an ACP agent from a command."""


    command_name = command.split(" ", 1)[0].lower()
    identity = f"{command_name}.custom.batrachian.ai"

    agent_data = AgentDefinition.decode({
        "identity": identity,
        "name": title or command.partition(" ")[0],
        "short_name": "agent",
        "url": "https://github.com/batrachianai/toad",
        "protocol": "acp",
        "accepts_comms_root": command_name == "agent-comms-acp",
        "type": "coding",
        "author_name": "Will McGugan",
        "author_url": "https://willmcgugan.github.io/",
        "publisher_name": "Will McGugan",
        "publisher_url": "https://willmcgugan.github.io/",
        "description": "Agent launched from CLI",
        "tags": [],
        "help": "",
        "run_command": {"*": command},
        "actions": {},
    })

    app = ToadApp(
        agent_binding=AgentAttached(agent_data),
        project_dir=FieldCodec.decode(Checkout, project_dir).resolved(strict=True),
        connection=launch.connection,
        agent_session_id=session_id,
        opening=launch.opening,
    )
    app.run_terminal()

    rich.print("")
    rich.print("[bold magenta]Thanks for trying out Toad!")
    rich.print("Please head to Discussions to share your experiences (good or bad).")
    rich.print("https://github.com/batrachianai/toad/discussions")


@main.command("settings")
def settings() -> None:
    """Settings information."""
    print(f"{SavedSettings.path()}")


@main.command("replay")
@click.argument("path", metavar="FILE")
def replay(path: str) -> None:
    """Replay interaction from a log file.

    This is a debugging aid. You probably won't need it unless you are building an agent.

    Run it in place of a command line to run an ACP agent:

    toad acp "toad replay toad.log"

    This will replay the agents output, and Toad will update the conversation as it would a real agent.
    """

    stdout = sys.stdout.buffer
    with open(path, "rb") as replay_file:
        for line in replay_file.readlines():
            sender, space, json_line = line.partition(b" ")
            if sender == b"[agent]":
                stdout.write(json_line.strip() + b"\n")
            time.sleep(0.01)
            stdout.write(line)
            stdout.flush()


@main.command(
    "serve",
    context_settings={"allow_interspersed_args": False},
)
@click.option("-p", "--port", metavar="PORT", default=8000, type=click.IntRange(1, 65535))
@click.option(
    "-H",
    "--host",
    metavar="HOST",
    default="127.0.0.1",
    help="Loopback address to listen on (127.0.0.1 or localhost).",
)
@click.argument("toad_args", metavar="[TOAD ARGS]...", nargs=-1, type=click.UNPROCESSED)
def serve(port: int, host: str, toad_args: tuple[str, ...]) -> None:
    """Serve a Toad command line in a web browser on this machine.

    Each browser tab runs `toad TOAD ARGS` as its own process, for example
    `toad serve acp agent-comms-acp`.
    """

    ToadWebServer.run_toad(
        LocalBrowserAuthentication(LocalBrowserEndpoint(host, port)), toad_args
    )


@main.command(
    "serve-tailnet",
    context_settings={"allow_interspersed_args": False},
)
@click.argument("https_port", metavar="PORT", type=click.IntRange(1, 65535))
@click.argument("toad_args", metavar="[TOAD ARGS]...", nargs=-1, type=click.UNPROCESSED)
def serve_tailnet(https_port: int, toad_args: tuple[str, ...]) -> None:
    """Serve a Toad command line to this machine's tailnet owner only.

    Listens on an owner-only unix socket for `tailscale serve --https=PORT`, which
    supplies each caller's tailnet login.
    """

    ToadWebServer.run_toad(TailnetBrowserAuthentication.from_status(https_port), toad_args)


@main.command("about")
@click.pass_obj
def show_about(launch: ClientLaunch) -> None:
    """Show about information."""


    print(about.render(launch.connection.location))


if __name__ == "__main__":
    main()
