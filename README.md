# Octoparse One Shot

Need product reviews, prices, or business listings? Describe them in chat, and Octoparse One Shot collects them into a CSV or JSON file. This official open-source plugin works with Codex CLI, Claude Code, and other coding agents. It includes four Agent Skills: `plan-collection`, `setup-octoparse`, `collect-once`, and `export-dataset`.

Try asking:

- “Collect 100 recent reviews from this product page and save them as CSV.”
- “Find 50 restaurants in Shanghai and export their names, addresses, and websites.”
- “Collect product names and prices from this page and save them as JSON.”

**Development status:** the workflow and package have offline tests, but a live API smoke run has not yet verified the request and response shapes against an Octoparse account. Review the first live run with a small target before relying on larger collections.

## Requirements

- Python 3.11 or newer, with terminal access
- An Octoparse account and API key
- Network access to `openapi.octoparse.com`

Collection and terminal setup use the Python standard library. Offline HTML setup additionally needs Node.js 22+ and, on Windows, Python 3.13+ for private session directories. The ZIP already includes the JavaScript dependency. Installation does not install packages or collect data.

The marketplace listing uses the official Octoparse icon. See [the brand asset notice](assets/NOTICE.md) for its ownership and license boundary.

## Install for local agent use

Clone this repository. For Claude Code development, run `claude --plugin-dir /path/to/octoparse-one-shot`; the skill commands include `/octoparse-one-shot:collect-once` and `/octoparse-one-shot:export-dataset`. Install from the GitHub marketplace with:

```sh
claude plugin marketplace add octoparse/octoparse-one-shot
claude plugin install octoparse-one-shot@octoparse-one-shot-marketplace
```

Codex can add the GitHub marketplace with `codex plugin marketplace add octoparse/octoparse-one-shot` and install the plugin from the plugin directory. The repository root contains the portable manifest and Codex marketplace entry.

## Set up, change or disconnect an API key

Choose the first suggested prompt to check your key and get setup help. Choose the second to open offline setup directly. Claude Code exposes `/octoparse-one-shot:setup-octoparse`. Create keys at [Octoparse API Keys](https://www.octoparse.com/console/open-platform/api-keys).

### Desktop chat

The plugin checks an existing key once, waiting up to five seconds for the API. If the check times out, reply **Recheck** to try the existing key again, or use the optional setup link to change it. No key is required to create the page. If verification of a new key is interrupted, reply **Retry verification** before the original receipt expires. Your old key stays in place until verification succeeds.

On a supported local host, open the original HTML file linked in chat directly in Chrome. Enter the key and save the encrypted receipt to Downloads. Return to the same chat and reply **Saved** within ten minutes. The plugin checks the exact file and verifies the new key with Octoparse before saving. If you chose another location, provide its absolute local file path. Keep the receipt, session files and key out of chat. The page works offline and starts no server. The final check requires network access.

The page and terminal prompt follow the request language (Chinese, English, Japanese, Korean, German, French, Italian or Spanish). Unknown languages default to English. Use the page header to switch languages.

### CLI and SSH

In your own terminal on the collection host, use the plugin directory and run the following commands. On Windows substitute `py -3` for `python3`. Use a language code such as `zh` or `ja` for a translated prompt.

```sh
python3 scripts/octoparse-one-shot.py auth-import --language en
python3 scripts/octoparse-one-shot.py doctor
```

Enter the key only at the hidden prompt. This path also works when the host cannot open local files, has no Node.js or blocks browser launches. For a private input pipe, `auth-import --stdin` accepts one line and persists the verified key. Avoid putting keys in commands or shell history.

### CI and storage

Inject `OCTOPARSE_API_KEY` at runtime using your secret manager. It takes precedence over local storage. Run `doctor` before collecting. No interactive prompts or local credential writes are needed in CI.

File-based setup stores a verified key in plaintext in `~/.config/octoparse-one-shot/credentials.json` or under `$XDG_CONFIG_HOME` (0600 on POSIX). Run `python3 scripts/octoparse-one-shot.py auth-clear` to disconnect locally. Revoke compromised keys in the Octoparse console. For environment-supplied keys update or remove the variable at its source.

The original `auth-web --watch --chrome` command and Windows launcher are available for manual use on hosts where desktop loopback access works. See the [setup protocol](docs/architecture.md) for command options and security boundaries.

## Example workflow

The Agent first writes a JSON request like [the example](examples/jd-iphone-reviews.json). Validate it, create a task, and resume until the data is ready:

```sh
python3 scripts/octoparse-one-shot.py plan --spec examples/jd-iphone-reviews.json
python3 scripts/octoparse-one-shot.py start --spec examples/jd-iphone-reviews.json --state run.state.json --output reviews.csv
python3 scripts/octoparse-one-shot.py resume --state run.state.json --stream --timeout 1800
```

Cloud Agent may spend many minutes writing and testing a scraper before any rows appear. The 30-minute timeout applies to one local wait. The cloud task can continue after the command exits with code 0. If the JSON status is `running` or `waiting_for_data_lot`, repeat only the `resume` command above with the same state file. Keep one command active at a time.

When the Agent asks a question, use `reply --state run.state.json --message '...'` and resume. `status` checks once; `cancel` asks Octoparse to stop the task. The CLI prints JSON for Agent callers. An output is `partial` when it contains fewer unique rows than requested. CSV output has an accompanying JSONL file.

### Follow live progress

`resume` follows [Cloud Agent Stream Events](https://docs.octoparse.com/en/api-reference/v2/cloud-agent/stream-events) by default. It sends one JSON line per reported milestone to stderr. Stdout still contains one final JSON object. Keep the streams separate in automation. For example, a tool starting may produce this progress line:

```json
{"status":"progress","source":"stream","eventId":"1756776600000-000042","type":"ToolStarted","toolName":"browse"}
```

Events describe actions. Use the final summary for the actual saved row count. A chat client that buffers tool output may display updates later. Status checks continue every ten seconds by default, including while the event stream is silent. Use `--interval` to adjust polling and `--no-stream` to disable live progress. After an interruption, resume with the same state file.

To save an existing run in another format or location without another API request, use `export-dataset` or the CLI directly:

```sh
python3 scripts/octoparse-one-shot.py export --state run.state.json --output .octoparse-one-shot/reviews.json
```

The output extension selects CSV, JSONL, or JSON. Export uses the completed local page cache, requires no API key, and reports the saved row count. It refuses to replace an existing file unless `--overwrite` is passed. The original run state is unchanged.

One-time means this plugin starts no schedule; the Octoparse task stays in the account. API usage and row limits depend on the account. Current [plan limits](https://docs.octoparse.com/en/ai-assistant/credits-and-plans) include a 100-row single-run cap on Free.

## Development

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 scripts/validate_repo.py
```

CI uses fake API clients and no credentials. A real API smoke run is intentionally manual and should use a small target count.
