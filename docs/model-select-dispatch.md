# Model Select executor safety

Native dispatch uses a finite timeout (`--timeout-seconds`, default 1800 seconds).
On timeout it attempts to terminate the process tree and preserves available
partial output. If tree termination cannot be confirmed, dispatch holds instead
of launching another attempt. Standard output and standard error are read from
temporary files with a 1 MiB per-stream read limit; larger captures fail. The
temporary files themselves are not size-limited while a process is running.

`--accept-pattern` checks the final answer with a regular expression;
`--accept-cmd-json` supplies an argv array for a local acceptance command which
receives the attempt as JSON on standard input. Acceptance commands have the
same timeout and capture limits. They run with the operator's permissions and
must be trusted. If their process tree cannot be confirmed stopped, dispatch
holds. Regular expression execution itself is not time-limited.

The API validates execution requests before dispatch. Explicit `tool_grant`
requests hold without executing because this slice does not provide an isolated
transport. With no grant, historical operator dispatch remains available; it
does not imply that provider tools or credentials are isolated.
