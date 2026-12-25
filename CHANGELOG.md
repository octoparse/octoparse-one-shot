# Changelog

## 0.9.0

- Recover available rows on failure, cancellation or an empty final lot. Keep the remote outcome, target and actual saved counts visible alongside the files.
- Write downloaded pages on interrupted exports and resume from the saved offset.
- Export a task's raw records by ID without a local state file, including records from older failed runs.

## 0.8.0

- Inspect existing data by task ID or active run without changing the task or waiting for export. Explicit views work after the ten-row automatic preview freezes.
- Match unambiguous company column names in automatic samples and CSV files. Preserve original JSON keys and deduplication rules.
- Keep automatic progress quiet when the reported count has not changed.

## 0.7.2

- Offer optional proxy advice for target-site HTTP 403 responses and CAPTCHAs. Keep Octoparse service errors separate and retain the existing fee confirmation.

## 0.7.1

- Suggest an optional paid proxy for region-dependent results or explicit regional access restrictions. Keep the default network unchanged and respect a task-level opt-out.

## 0.7.0

- Send instructions to a running task, add fields and explicitly revise a target without replacing the existing monitor.
- List available proxy locations. Require country-specific consent to extra traffic charges before enabling or switching a proxy. Support disabling the proxy on a later turn.
- Track message delivery separately from execution progress and reconcile uncertain submissions without automatic POST retries.

## 0.6.1

- Keep the first 10 distinct displayable rows fixed across waits and data lots. Report only changes in the collected count after that. Export still uses the original target.

## 0.6.0

- Show small samples of public dataset rows in chat as they become available. CLI users can enable this with `resume --preview`.
- Resume previews with an independent per-lot cursor. Preserve normal status checks, final export and stdout even when live data is unavailable.

## 0.5.1

- Explain quiet periods during custom scraper development. Guide agents to keep following the same task across local timeouts until the outcome is known or input is needed.

## 0.5.0

- Follow Cloud Agent events by default during `resume`. Progress goes to stderr while stdout keeps the existing JSON result. Use `--no-stream` for polling alone.
- Resume from the last reported event ID, suppress duplicates and check task status when a turn ends or the stream drops.
- Read paginated history and text blocks from the latest execution when an agent asks a question.

## 0.4.2

- Preserve the Windows path separator before .config in chat links. Include a separate browser address for clients that open HTML in an editor or block local navigation.
- Report setup failure reasons separately from connection check results.

## 0.4.1

- Limit each credential check to a single read-only request with a five-second deadline. Collection retries are unchanged.
- Add `auth-setup` for desktop chat. Offer a recheck and an offline page if verification is interrupted. Direct page creation requires no network access.
- Keep a pending encrypted receipt until its original expiry when verification encounters a transient network or server error. Retry only at the user's request.

## 0.4.0

- Add an offline setup page and single-use encrypted receipt for desktop conversations. Check and replace credentials without starting a listener or launching a desktop application.
- Add `auth-prepare`, `auth-finish` and `auth-cancel`. Reject stale replacements and keep the old key on failed verification.
- Localize hidden terminal prompts and refuse input if the terminal cannot suppress echo. Keep existing manual browser, SSH, private-pipe and CI paths available.

## 0.3.7

- Check for a usable key before starting setup. Provide a separate prompt to replace a working key.
- Request desktop access for Windows setup. Wait for the browser to initialize before sharing a link with the user. If launch fails or the page cannot initialize within 15 seconds, offer local setup.

## 0.3.6

- Keep the authorization server attached to its agent command. Probe the link from another process and report when a browser loads the page.
- Include a Windows launcher for local setup when an agent session cannot keep the server reachable.

## 0.3.5

- Check the local authorization URL before sharing it, include the local expiry time, and support a configurable lifetime of 30 to 900 seconds. Add a background option for hosts that buffer output.

## 0.3.4

- Add direct Chrome launch with the same temporary link in chat. Keep the private path when refreshing or switching browsers during setup.

## 0.3.3

- Use browser-native paste and disable programmatic clipboard access on the setup page. Avoid login field handling in browsers supporting masked text areas.
- Send the setup link without automatically launching a browser on Windows during agent-led setup.

## 0.3.2

- Provide a temporary setup link in chat alongside automatic browser launch. Let users reopen the page until completion or expiry.
- Add a localized Paste button, keyboard paste handling and clipboard permission guidance.

## 0.3.1

- Skip the optional Codex post-install dialog. Offer API key setup as the first suggested prompt and keep first-use setup available.

## 0.3.0

- Add local browser setup, verified replacement and confirmed disconnection in eight languages. Use the request language with English fallback.
- Support private stdin for hosts forwarding a user-supplied key. Update the Octoparse API key management URL.

## 0.2.1

- Send the required Cloud Agent task title and prompt, check the prompt length before submission, and use the prompt field for follow-up turns.

## 0.2.0

- Add an `export-dataset` Skill and offline `export` command for CSV, JSONL, and JSON files from an existing run.
- Add clear marketplace listing copy and example requests; identify Octoparse as the official publisher.
- Add official Octoparse marketplace and composer icons.

## 0.1.0

- Initial portable skills and local Dataset collection CLI.
