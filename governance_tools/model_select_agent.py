"""Guarded Model Select CLI for an externally confined agent caller."""

from .model_select_dispatch import agent_main


if __name__ == "__main__":
    raise SystemExit(agent_main())
