"""Extract model and effort from source-specific native event records."""

from governance_tools.orchestrator_client_observations import client_observation, concrete_model


def native_observation(record, invocation):
    """Return a matched native model and effort when this carrier exposes them."""
    if record.get("platform") != invocation.get("platform"):
        return None, None
    if invocation.get("platform") != "codex_app_server":
        return client_observation(record, invocation)
    event = record.get("event", {})
    params = event.get("params", {})
    requested = invocation.get("requested_model")
    source, destination = params.get("fromModel"), params.get("toModel")
    if (
        event.get("method") == "model/rerouted"
        and params.get("threadId") == invocation["thread_id"]
        and isinstance(invocation.get("turn_id"), str)
        and invocation["turn_id"]
        and params.get("turnId") == invocation["turn_id"]
        and isinstance(source, str) and source.strip()
        and concrete_model(destination) is not None
        and source.casefold() != destination.casefold()
        and (requested in (None, "", "UNKNOWN") or requested.casefold() == source.casefold())
    ):
        return destination, None
    return None, None
