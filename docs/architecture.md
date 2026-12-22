# Architecture

The `collection-spec.v1.json` contract is the handoff between natural-language planning and API execution. `plan` rejects unresolved questions. `start` creates exactly one Cloud Agent task in `Dataset` mode and records its `taskId`. `resume` polls the task, handles an Agent question as `waiting_for_user`, waits for the latest execution's `dataLot.endedAt`, then reads data by `lotNo` and server-returned offset.

The run state is a JSON file with mode `0600` on POSIX. It contains the spec, task ID, turn ID, lot number, and download progress, but no API key. Each downloaded page is written atomically before the next offset is checkpointed. Replaying a page overwrites its page file, so a crash does not duplicate output. Export writes JSONL and optionally CSV atomically. CSV values that begin with spreadsheet formula characters are escaped; JSONL preserves their original values.

The separate `export` command reads a completed page cache without API access or state changes. It can write CSV, JSONL, or a JSON array to a chosen path. It checks for missing cached pages and refuses implicit overwrites. The returned `collectionStatus` describes whether the cached rows meet the original target and fields; `status: exported` only confirms that a file was written.

`creation_unknown` means a create POST may have reached Octoparse but its response was lost. `reply_unknown` similarly means a reply POST has an uncertain outcome. The CLI intentionally refuses automatic POST retries. The user should inspect the Octoparse task or turn history before trying again. Unknown Agent stages remain `running` with the original `agentStage` visible.

The CLI uses only the [API v2 endpoints](https://docs.octoparse.com/en/api-reference/v2) required for this workflow. The transport has no third-party runtime dependencies. It retries read-only GET requests for connection and service errors; it never retries a mutating POST automatically.

The project targets local agent runtimes with Python and terminal access. Web-only hosts require a separately hosted MCP service, which is outside this package.
