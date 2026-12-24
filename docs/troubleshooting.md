# Troubleshooting

- A `polling` progress notice means SSE is unavailable or disconnected. Keep the current resume command running. It still checks task status. If a proxy blocks streaming, use `resume --no-stream` with the same state file.
- If progress appears only at the end, check whether your client buffers stderr. Try a shorter `--timeout` and resume with the same state. Never start another task to restore the stream.

- If clicking the setup link does nothing or opens source code, paste the full `file:///` address from the same message into the Chrome address bar. Keep the dot in `.config`. Use the same computer and user account and finish before the displayed expiry.
- For `unavailable`, check the reported reason. `credential_read` and `session_storage` indicate local configuration or storage trouble. `crypto_runtime` refers to the Node.js helper, `python_version` to Windows Python support and `page_assets` to bundled HTML resources. These errors do not establish whether a saved key is valid.

- If an existing key cannot be checked, keep it and request a recheck. If you intend to change it, the offline page can be generated without API access. Reply **Retry verification** only if the previous attempt to verify a new receipt returned `retryable: true`. The original ten-minute deadline still applies.

- `missing_receipt` means the expected file is absent. Check the browser download, including redirected Downloads folders. Give the agent only the absolute path of the saved .octoauth file. Never upload the file.
- If the file opens as text, scripts are blocked, or the configuration belongs to another user, cancel the pending session and use `auth-import` from your own terminal on the collection host. Do the same for browser freezes or inaccessible localhost links.
- For `expired` or a rejected receipt, request a fresh setup if still needed. For `changed`, run `doctor` before replacing anything. A network failure may indicate host restrictions. Avoid re-entering a key until connectivity is restored.
- For `unavailable`, verify permissions and Node.js 22+ (also Python 3.13+ on Windows) or use the terminal. For `environment`, update the secret manager and restart the session.

- `creation_unknown`: a POST may have succeeded without a response. Inspect the Octoparse task list before creating another task.
- `waiting_for_user`: show the Agent's message and send a `reply` only after resolving it.
- `partial`: the task completed but fewer distinct records were saved than requested. Keep the file and report the count.
- Plan or quota error: check the current [Octoparse pricing and limits](https://www.octoparse.com/pricing). The plugin never upgrades an account.

For Cloud Agent support, record the task ID and turn ID. Never include the API key in a support ticket.
