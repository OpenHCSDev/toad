"""
This module contains constants, which may be set in environment variables.
"""

from __future__ import annotations

import os
from typing import Final

get_environ = os.environ.get


def _get_environ_bool(name: str, default: bool = False) -> bool:
    """Check an environment variable switch.

    Args:
        name: Name of environment variable.

    Returns:
        `True` if the env var is "1", otherwise `False`.
    """
    has_environ = get_environ(name, "1" if default else "0") == "1"
    return has_environ


POSIX_PLATFORM: Final[bool] = os.name == "posix"
"""Whether the current host OS is POSIX."""

ACP_INITIALIZE: Final[bool] = _get_environ_bool("TOAD_ACP_INITIALIZE", True)
"""Initialize ACP agents?"""

DEBUG: Final[bool] = _get_environ_bool("DEBUG", False)
"""Debug flag."""

ALL_COMMS_TARGET: Final[str] = "#any"
"""Virtual all-comms viewer, distinct from the #all broadcast channel."""

WELCOME: Final = "welcome"
"""The workspace view shown while no tab is open."""

