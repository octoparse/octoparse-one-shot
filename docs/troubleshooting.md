# Troubleshooting

- `needs_auth`: create a key at [Octoparse API Keys](https://www.octoparse.com/console/account-center/api-keys), then run `auth-import` locally or set `OCTOPARSE_API_KEY` through a secret manager.
- `InvalidApiKey` or HTTP 401: replace the key and run `doctor`. The run state is preserved.
- `creation_unknown`: a POST may have succeeded without a response. Inspect the Octoparse task list before creating another task.
- `waiting_for_user`: show the Agent's message and send a `reply` only after resolving it.
- `partial`: the task completed but fewer distinct records were saved than requested. Keep the file and report the count.
- Plan or quota error: check the current [Octoparse pricing and limits](https://www.octoparse.com/pricing). The plugin never upgrades an account.

For Cloud Agent support, record the task ID and turn ID. Never include the API key in a support ticket.
