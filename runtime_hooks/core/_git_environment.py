"""Validate host Git settings, then isolate governed Git/closeout children."""
from __future__ import annotations

import os
import re
from typing import Mapping


# These select interactive helpers, never repository/index/object/config reads.
# They are accepted in the host only, and never passed to a child.
TOLERATED_GIT_ENV = frozenset({"GIT_EDITOR", "GIT_SEQUENCE_EDITOR", "GIT_PAGER", "GIT_ASKPASS"})
_HARDENING_ENV = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",
}
# Copilot CLI 1.0.117's exact non-redirecting hardening settings, plus
# credential.interactive=true appended by VS Code Copilot alongside GIT_ASKPASS.
# In particular, fsmonitor=false disables the helper; any executable or true value
# is rejected, and isolated_git_environment() strips every GIT_* before child calls.
_HARDENING_CONFIG = frozenset({
    ("safe.barerepository", "explicit"),
    ("credential.interactive", "never"),
    ("credential.interactive", "true"),
    ("core.fsmonitor", "false"),
})


def unsupported_git_overrides(environment: Mapping[str, str]) -> list[str]:
    """Return unsupported names, including malformed/partial config bundles."""
    git_env = {key.upper(): value for key, value in environment.items()
               if key.upper().startswith("GIT_")}
    config_names = {key for key in git_env if key == "GIT_CONFIG_COUNT"
                    or key.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))}
    accepted = set(TOLERATED_GIT_ENV)
    accepted.update(key for key, value in _HARDENING_ENV.items()
                    if git_env.get(key) == value)
    if config_names:
        count = git_env.get("GIT_CONFIG_COUNT", "")
        keys = {key for key in config_names if key.startswith("GIT_CONFIG_KEY_")}
        # Compare the decimal count to the actual bundle size before iterating:
        # no signs, whitespace, leading zeros, huge-int parsing or unbounded range.
        if re.fullmatch(r"0|[1-9][0-9]*", count) and count == str(len(keys)):
            expected = {"GIT_CONFIG_COUNT"}
            for index in range(len(keys)):
                expected.update((f"GIT_CONFIG_KEY_{index}", f"GIT_CONFIG_VALUE_{index}"))
            if config_names == expected and all(
                (git_env[f"GIT_CONFIG_KEY_{index}"].lower(),
                 git_env[f"GIT_CONFIG_VALUE_{index}"].lower()) in _HARDENING_CONFIG
                for index in range(len(keys))
            ):
                accepted.update(config_names)
    # Reject case-aliased duplicates on case-sensitive hosts as ambiguous input.
    names = [key for key in environment if key.upper().startswith("GIT_")]
    duplicates = {key.upper() for key in names
                  if sum(name.upper() == key.upper() for name in names) > 1}
    return sorted(key for key in names if key.upper() not in accepted
                  or key.upper() in duplicates)


def isolated_git_environment() -> dict[str, str]:
    """Reject unsupported overrides before stripping every inherited GIT_* name."""
    environment = dict(os.environ)
    unsupported = unsupported_git_overrides(environment)
    if unsupported:
        raise ValueError("Git environment overrides unsupported: " + ", ".join(unsupported))
    return {key: value for key, value in environment.items()
            if not key.upper().startswith("GIT_")}
