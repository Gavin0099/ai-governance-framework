# Task Packet

## identity

- task_id: ba-combined-20261130-test

## routing

```json
{
  "run_state": "combined-run-state.md",
  "routes": [
    {
      "stage": "integration",
      "role": "tester",
      "provider": "openai",
      "tier": "T2",
      "budget_remaining": 0,
      "candidates": [
        {
          "id": "existing-codex-session",
          "provider": "openai",
          "model": "gpt-6.2-sol",
          "effort": null,
          "tier": "T2",
          "allowed": true,
          "available": true,
          "estimated_cost": 0
        }
      ]
    }
  ]
}
```

The owner requested Sol 6.2. This route names the requested profile for an existing session. The zero budget is for additional paid probes. The transport did not expose the effective model or cost for the follow-up.
