"""Preserve legacy I/O field gaps before G4's numeric normalization."""


def legacy_missing_io_fields(record: dict) -> set[str]:
    """Return invalid I/O fields; an absent/null cumulative object is no event."""
    payload = record.get("payload")
    if (record.get("type") != "event_msg" or not isinstance(payload, dict)
            or payload.get("type") != "token_count"):
        return set()
    info = payload.get("info")
    usage = info.get("total_token_usage") if isinstance(info, dict) else None
    if not isinstance(usage, dict):
        return set()
    return {key for key in ("input_tokens", "output_tokens")
            if type(usage.get(key)) is not int or usage[key] < 0}
