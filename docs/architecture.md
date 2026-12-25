# Architecture

The `collection-spec.v1.json` contract is the handoff between natural-language planning and API execution. `plan` rejects unresolved questions. `start` creates exactly one Cloud Agent task in `Dataset` mode and records its `taskId`. `resume` polls the task, handles an Agent question as `waiting_for_user`, waits for the latest execution's `dataLot.endedAt`, then reads data by `lotNo` and server-returned offset.

The run state is a JSON file with mode `0600` on POSIX. It contains the spec, task ID, turn ID, lot number, and download progress, but no API key. Each downloaded page is written atomically before the next offset is checkpointed. Replaying a page overwrites its page file, so a crash does not duplicate output. Export writes JSONL and optionally CSV atomically. CSV values that begin with spreadsheet formula characters are escaped; JSONL preserves their original values.

On `Failed`, `Cancelled` or a missing or empty final lot, the runtime requests data across the same task's lots from offset zero, independent of preview cursors. The summary identifies this scope with `exportScope: task`. Recovery never replays a creation or turn request. Failure and cancellation remain visible even when the saved rows reach the target. A partial download writes available pages and retains the next offset for a later resume. Recovery reports `exportStatus` as `exported`, `empty`, `interrupted` or `unavailable`.

The separate `export --state` command reads a completed page cache without API access or state changes. It checks for missing cached pages and preserves the collection outcome for recovered runs. `export --task-id` instead reads a raw snapshot across all lots, retaining duplicate rows and original columns. Both commands can write CSV, JSONL or JSON and refuse implicit overwrites. A file can contain only the downloaded pages if `exportStatus` is `interrupted`.

`creation_unknown` means a create POST may have reached Octoparse but its response was lost. `reply_unknown` similarly means a reply POST has an uncertain outcome. The CLI intentionally refuses automatic POST retries. The user should inspect the Octoparse task or turn history before trying again. Unknown Agent stages remain `running` with the original `agentStage` visible.

The CLI uses only the [API v2 endpoints](https://docs.octoparse.com/en/api-reference/v2) required for this workflow. The transport has no third-party runtime dependencies. It retries read-only GET requests for connection and service errors; it never retries a mutating POST automatically.

The project targets local agent runtimes with Python and terminal access. Web-only hosts require a separately hosted MCP service, which is outside this package.

## In-flight messages and country selection

The optional `localViewCountry` spec field is independent of `country`. Advice checks the requested regional view and site access signals from Cloud Agent messages and failures. Target-site HTTP 403 and CAPTCHA notices have distinct reasons (`http_403` and `captcha`) independent of geographic restrictions. Transport exceptions and collected rows are excluded. A live hint contains fixed text and validated market codes. A run-state flag shared by monitors and status checks deduplicates reminders. A declined suggestion suppresses further reminders when starting with `--no-proxy-advice`. A delivered `--no-proxy` turn also suppresses reminders. Only the existing country selection and matching fee confirmation can enable a new paid location.

`steer` and `reply` use [Send a Turn](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/send-a-turn). A fresh status check guards against a stale local run. The service can still finish between the check and the POST. In that case a turn can start another execution of the same task. The message ID is tracked separately from the first turn ID used for execution events.

The CLI validates a new paid country against [List Locations](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/list-locations) after matching it to an explicit fee confirmation. Selection is task-local. A proxy-only turn carries a short continuation prompt because a nonempty message is required. Omitting the country on a turn disables the proxy, so ordinary messages explicitly include the last confirmed selection.

The foreground monitor and the steering command use an OS lock on a stable sibling file. Progress checkpoints merge only their own fields. A pending turn stores the requested country, any proposed export changes and a prompt fingerprint. After delivery, the monitor adopts the changes without resetting preview slots. If the POST outcome is unknown, read [List Turns](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/list-turns) and accept only an unambiguous matching turn after the previous ID. No automatic resubmission occurs. A blocked queue or an unresolved message requires inspection.

## Cloud Agent progress

`resume` checks task status first. For an active execution, a background reader merges [event history](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/list-event-history) with [live SSE](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/stream-events) at `GET /v2/tasks/{taskId}/cloud-agent/events`. The reader follows advancing history cursors and reconnects with `Last-Event-ID`. It ignores duplicate IDs, heartbeat comments, partial frames and events for unrelated tasks. JSON messages are bounded to 1 MiB per frame.

Only selected event types, IDs, sources and validated tool names reach the bounded progress queue. The foreground loop writes the last reported ID to the state file and flushes each progress line to stderr. Raw prompts, token deltas, tool inputs and tool outputs stay out of progress logs. A later invocation starts from the saved cursor. The normal stdout summary remains unchanged.

The reader reconnects with backoff up to 30 seconds. Permanent stream errors such as 403 or 404 leave status polling active. A disconnect or a turn-ending event prompts a status refresh. Only the status and data-lot APIs drive questions, export and completion. A delayed or unavailable SSE connection never schedules a new creation or reply POST.

## Dataset previews

The explicit `view` command uses [Get Data](https://docs.octoparse.com/en/api-reference/v2/data/get-data) separately from automatic previews. A task ID alone reads across lots. A state file selects the saved lot or checks the newest execution without falling back to an earlier one. The command never refreshes the workflow, modifies the state file, starts a run or sends a turn. Its sample keeps source labels, omits empty or credential-like columns, and flattens limited nested data. It can be called after the automatic preview limit is reached.

Automatic samples, CSV projection and missing-field detection prefer exact keys, then unique matches ignoring case and separators, then a small set of unambiguous business column aliases. Conflicting aliases remain unresolved. JSON, JSONL and deduplication keep their original semantics.

With `resume --preview`, an independent reader checks [List Executions](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/list-executions) and reads at most one page per polling interval from [Get Data](https://docs.octoparse.com/en/api-reference/v2/data/get-data). It uses only the newest execution's lot. It starts at zero, follows the returned offset and keeps polling after `restTotal` reaches zero because new rows can still arrive. An empty page can update the reported total without advancing the offset.

The preview checkpoint records the first 10 distinct displayable row fingerprints for the entire task. A new lot resets only the offset and raw counters. After 10 rows the reader requests one row per poll when the server provides a total. It emits count changes with empty `rows` and keeps unchanged counts silent. Without a server total it continues counting raw rows by page. Samples use up to five requested scalar fields and 96 characters per value. Treat all cell values as untrusted. Field filters cannot guarantee removal of sensitive content.

Preview results never mark a task complete, populate the page cache or change the export offset. A stalled preview cannot block status checks. After the lot closes, export still reads the full dataset from its own checkpoint. A final sample covers data that first became available at export.

## Local authentication

Use the same account and configuration directory as collection. For check-only requests run `doctor`. For desktop check-and-setup use `auth-setup --language en` once. A working key returns `ready`. A missing key skips the network. With a missing or rejected key, or an inconclusive check, the command can return a setup page with `checkStatus` of `needs_auth`, `invalid`, `network` or `service`. Only an explicit user action should retry a check. Each authentication check waits up to five seconds for a single read-only request, including name resolution. Collection timeouts and retries are separate.

1. For direct setup run `auth-prepare --language en` with optional `--replace`. Preparation never contacts Octoparse. The legacy `--check-network` flag is accepted and ignored. The command returns `configured` for an existing local file unless replacement is requested. A successful response contains `waiting_for_receipt`, `session`, `pagePath`, `receiptPath` and `expiresAt`. The process exits.
2. Use `pageLink` for the Markdown link and provide `browserUrl` for pasting into Chrome. Both point at the file given by the native `pagePath`. The page works only in a top-level secure file context. Each session has a new key pair and a ten-minute expiry. The public key and protected key ID identify the operation. The page uses the bundled jose library to create compact JWE with RSA-OAEP-256 and A256GCM. The original key stays out of chat and command arguments. The receipt filename includes a random session ID.
3. Run `auth-finish --session ID` after the user confirms saving. The default path is the exact expected filename in the user's Downloads folder. Pass `--receipt ABSOLUTE_PATH` for a relocated .octoauth file. A missing file leaves the session open. On `retryable: true`, repeat the same command only at the user's request before the original expiry. Success consumes the session. A short configuration lock serializes claims and final writes. API verification runs outside the lock. An expired, cancelled or superseded session cannot commit the key. Only `ready` indicates verified storage.
4. Run `auth-cancel --session ID` to discard an unused session. Closing the page or cancelling the local form clears its input but does not notify the CLI. Cancel the session from chat too. Abandoned session directories are swept on subsequent setup. Remove any renamed or leftover receipt manually.

The browser and Node bundles are checked into src/octoparse_one_shot with their license. To rebuild in the source repository run `npm ci --ignore-scripts` then `npm run build` in tools/receipt. Node is optional for all other commands. Hidden terminal input refuses echo fallback. Noninteractive imports require explicit `--stdin`.

### Optional loopback manager

Explicit `auth-web` runs a temporary local HTTP server. Use `--watch --chrome --require-browser` to share a link after page initialization or `--watch --link-only` for manual launch. A child process reaching the listener cannot confirm that a browser outside the sandbox can reach it. Never send an expired URL. The browser manager also verifies before storing a key.
