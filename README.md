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

The plugin uses the standard library at runtime. It does not install packages or collect data during installation.

The marketplace listing uses the official Octoparse icon. See [the brand asset notice](assets/NOTICE.md) for its ownership and license boundary.

## Install for local agent use

Clone this repository. For Claude Code development, run `claude --plugin-dir /path/to/octoparse-one-shot`; the skill commands include `/octoparse-one-shot:collect-once` and `/octoparse-one-shot:export-dataset`. Install from the GitHub marketplace with:

```sh
claude plugin marketplace add octoparse/octoparse-one-shot
claude plugin install octoparse-one-shot@octoparse-one-shot-marketplace
```

Codex can add the GitHub marketplace with `codex plugin marketplace add octoparse/octoparse-one-shot` and install the plugin from the plugin directory. The repository root contains the portable manifest and Codex marketplace entry.

## First use

Create a key at [Octoparse API Keys](https://www.octoparse.com/console/account-center/api-keys). In your own terminal, run:

```sh
python3 scripts/octoparse-one-shot.py auth-import
python3 scripts/octoparse-one-shot.py doctor
```

`auth-import` uses hidden input, verifies the key through a read-only request, then stores it as permission-restricted plaintext in `~/.config/octoparse-one-shot/credentials.json` (or `$XDG_CONFIG_HOME/octoparse-one-shot/credentials.json`). You can instead inject `OCTOPARSE_API_KEY` from your secret manager; that environment variable takes precedence. Do not paste keys into Agent chat, GitHub issues, or repository files.

Run `python3 scripts/octoparse-one-shot.py auth-clear` to remove the local credential file. This does not revoke the key in Octoparse.

## Example workflow

The Agent first writes a JSON request like [the example](examples/jd-iphone-reviews.json). Validate it, create a task, and resume until the data is ready:

```sh
python3 scripts/octoparse-one-shot.py plan --spec examples/jd-iphone-reviews.json
python3 scripts/octoparse-one-shot.py start --spec examples/jd-iphone-reviews.json --state run.state.json --output reviews.csv
python3 scripts/octoparse-one-shot.py resume --state run.state.json --timeout 1800
```

When the Agent asks a question, use `reply --state run.state.json --message '...'` and resume. `status` checks once; `cancel` asks Octoparse to stop the task. The CLI prints JSON for Agent callers. An output is `partial` when it contains fewer unique rows than requested. CSV output has an accompanying JSONL file.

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
