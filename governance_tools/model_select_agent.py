"""Guarded Model Select CLI for an externally confined caller.

This entrypoint pins agent routing. It does not provide external confinement;
the caller must not also expose the operator CLI, a general shell or Python.
"""

from .model_select_dispatch import agent_main


if __name__ == "__main__":
    raise SystemExit(agent_main())
