# Architecture

The `collection-spec.v1.json` contract is the handoff between natural-language planning and API execution. `plan` rejects unresolved questions. `start` creates exactly one Cloud Agent task in `Dataset` mode and records its `taskId`. `resume` polls the task, handles an Agent question as `waiting_for_user`, waits for the latest execution's `dataLot.endedAt`, then reads data by `lotNo` and server-returned offset.

The run state is a JSON file with mode `0600` on POSIX. It contains the spec, task ID, turn ID, lot number, and download progress, but no API key. Each downloaded page is written atomically before the next offset is checkpointed. Replaying a page overwrites its page file, so a crash does not duplicate output. Export writes JSONL and optionally CSV atomically. CSV values that begin with spreadsheet formula characters are escaped; JSONL preserves their original values.

The separate `export` command reads a completed page cache without API access or state changes. It can write CSV, JSONL, or a JSON array to a chosen path. It checks for missing cached pages and refuses implicit overwrites. The returned `collectionStatus` describes whether the cached rows meet the original target and fields; `status: exported` only confirms that a file was written.

`creation_unknown` means a create POST may have reached Octoparse but its response was lost. `reply_unknown` similarly means a reply POST has an uncertain outcome. The CLI intentionally refuses automatic POST retries. The user should inspect the Octoparse task or turn history before trying again. Unknown Agent stages remain `running` with the original `agentStage` visible.

The CLI uses only the [API v2 endpoints](https://docs.octoparse.com/en/api-reference/v2) required for this workflow. The transport has no third-party runtime dependencies. It retries read-only GET requests for connection and service errors; it never retries a mutating POST automatically.

The project targets local agent runtimes with Python and terminal access. Web-only hosts require a separately hosted MCP service, which is outside this package.

## Cloud Agent progress

`resume` checks task status first. For an active execution, a background reader merges [event history](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/list-event-history) with [live SSE](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/stream-events) at `GET /v2/tasks/{taskId}/cloud-agent/events`. The reader follows advancing history cursors and reconnects with `Last-Event-ID`. It ignores duplicate IDs, heartbeat comments, partial frames and events for unrelated tasks. JSON messages are bounded to 1 MiB per frame.

Only selected event types, IDs, sources and validated tool names reach the bounded progress queue. The foreground loop writes the last reported ID to the state file and flushes each progress line to stderr. Raw prompts, token deltas, tool inputs and tool outputs stay out of progress logs. A later invocation starts from the saved cursor. The normal stdout summary remains unchanged.

The reader reconnects with backoff up to 30 seconds. Permanent stream errors such as 403 or 404 leave status polling active. A disconnect or a turn-ending event prompts a status refresh. Only the status and data-lot APIs drive questions, export and completion. A delayed or unavailable SSE connection never schedules a new creation or reply POST.

## Local authentication

Use the same account and configuration directory as collection. For check-only requests run `doctor`. For desktop check-and-setup use `auth-setup --language en` once. A working key returns `ready`. A missing key skips the network. With a missing or rejected key, or an inconclusive check, the command can return a setup page with `checkStatus` of `needs_auth`, `invalid`, `network` or `service`. Only an explicit user action should retry a check. Each authentication check waits up to five seconds for a single read-only request, including name resolution. Collection timeouts and retries are separate.

1. For direct setup run `auth-prepare --language en` with optional `--replace`. Preparation never contacts Octoparse. The legacy `--check-network` flag is accepted and ignored. The command returns `configured` for an existing local file unless replacement is requested. A successful response contains `waiting_for_receipt`, `session`, `pagePath`, `receiptPath` and `expiresAt`. The process exits.
2. Use `pageLink` for the Markdown link and provide `browserUrl` for pasting into Chrome. Both point at the file given by the native `pagePath`. The page works only in a top-level secure file context. Each session has a new key pair and a ten-minute expiry. The public key and protected key ID identify the operation. The page uses the bundled jose library to create compact JWE with RSA-OAEP-256 and A256GCM. The original key stays out of chat and command arguments. The receipt filename includes a random session ID.
3. Run `auth-finish --session ID` after the user confirms saving. The default path is the exact expected filename in the user's Downloads folder. Pass `--receipt ABSOLUTE_PATH` for a relocated .octoauth file. A missing file leaves the session open. On `retryable: true`, repeat the same command only at the user's request before the original expiry. Success consumes the session. A short configuration lock serializes claims and final writes. API verification runs outside the lock. An expired, cancelled or superseded session cannot commit the key. Only `ready` indicates verified storage.
4. Run `auth-cancel --session ID` to discard an unused session. Closing the page or cancelling the local form clears its input but does not notify the CLI. Cancel the session from chat too. Abandoned session directories are swept on subsequent setup. Remove any renamed or leftover receipt manually.

The browser and Node bundles are checked into src/octoparse_one_shot with their license. To rebuild in the source repository run `npm ci --ignore-scripts` then `npm run build` in tools/receipt. Node is optional for all other commands. Hidden terminal input refuses echo fallback. Noninteractive imports require explicit `--stdin`.

### Optional loopback manager

Explicit `auth-web` runs a temporary local HTTP server. Use `--watch --chrome --require-browser` to share a link after page initialization or `--watch --link-only` for manual launch. A child process reaching the listener cannot confirm that a browser outside the sandbox can reach it. Never send an expired URL. The browser manager also verifies before storing a key.
