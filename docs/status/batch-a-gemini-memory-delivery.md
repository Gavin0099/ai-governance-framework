# Gemini CLI memory delivery

For a trusted, installed Gemini CLI SessionStart hook, set
`AI_GOVERNANCE_ENABLE_MEMORY_DELIVERY=1` in the launch environment or add
`--enable-memory-delivery` to the existing lifecycle adapter's SessionStart
command. Launch from the registered Git worktree root. The adapter establishes
or verifies session identity before it reads working state. Fresh startup or
clear can read the latest eligible source in that worktree, including another
provider's canonical closeout. Resume is scoped to its existing session ID. The
Gemini hook puts verified working state in `hookSpecificOutput.additionalContext`.
[Gemini CLI hook reference](https://geminicli.com/docs/hooks/reference/#sessionstart)

The shared reader accepts a Gemini R2 checkpoint whose session, repository,
provider and saved candidate bytes match the existing ownership evidence. It
inspects physical file times and persisted event times independently. A file
mtime up to two seconds ahead is allowed. Both readers use exact physical age
at a positive day limit. At a zero-day limit a file within one two-second
filesystem tick of the clock counts as just written. Event times remain strict.
A checkpoint exit must also fall on or after its bound session start. If shared delivery refuses,
the hook keeps the identity status and lifecycle instructions and supplies no
working state. The legacy summary path also suppresses expired or future
checkpoints.

Gemini SessionEnd records a resumable checkpoint. Use the existing
`python -m governance_tools.gemini_formal_closeout` command for formal closeout
after the applicable Owner request or standing authorization and transcript
requirements are met. Delivery leaves checkpoint bytes and closeout ownership
untouched. Local integration tests drive the same JSON hook adapter and
explicit closeout entrypoint. Signed-in Gemini model acceptance remains
unverified.
