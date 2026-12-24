---
name: setup-octoparse
description: Connect Octoparse, set up, check, change, or disconnect an API key, or handle a key supplied by the user. Use when authentication is missing or invalid and for plan limits that block a collection.
---

# Set up Octoparse

Resolve `../../scripts/octoparse-one-shot.py` relative to this skill directory. Use Python 3.11+ under the same account and configuration directory as collection. Use the host's normal permissions. Do not launch a desktop app, start a listener, request desktop elevation or repeat a denied command. Offline page generation needs no network. Verification requires access to openapi.octoparse.com.

## Choose one starting command

Use the language of the user's latest natural-language request. Ignore the key, URLs, OS, site and browser. For a key alone use the preceding request. Map Chinese to `zh`, Japanese to `ja`, Korean to `ko`, German to `de`, French to `fr`, Italian to `it`, Spanish to `es` and everything else to `en`.

- **Desktop chat, check and set up if needed** (including the first suggested prompt). Run `auth-setup --language <code>` once. It checks an existing key once, for up to five seconds, and returns the offline page when needed. Do not run doctor first or call auth-prepare again when you have a page.
- **Open settings or replace a key**. Run `auth-prepare --language <code> --replace` directly, even if a previous check timed out. Skip network probes. Use this same command once if a combined check yielded no result and local execution is still permitted. If a collection has already established that the key is missing, omit `--replace`.
- **Check only or retry the existing connection**. Run `doctor` once. Report the result without starting setup. If the connection works, reuse it and cancel any unused setup session for this request. A timeout, network, permission or quota failure does not establish that the key is invalid. Never ask for a replacement on this basis.
- **CLI, SSH, headless or CI**. Use the terminal route below. Use a host's confidential input channel only when specifically supported. Ordinary question widgets and chat messages are not confidential inputs.
- **Disconnect**. Confirm intent and run `auth-clear`. This removes only the local key. Never display environment values or inspect credential files.

## Desktop reply

On `waiting_for_receipt` include both ways to open the SAME local HTML file:

1. Render a clickable file link using the exact forward-slash `pageLink` as the Markdown destination enclosed in angle brackets. Never use `pagePath` in Markdown. A backslash before a dot may disappear.
2. On a separate line provide the exact `browserUrl` in inline code, including the file scheme and percent escapes. Tell the user to paste this address into Chrome if clicking the link does nothing, opens source code or gives a file error. Keep the session ID for this conversation. Do not output shell commands, raw JSON or a separate session ID. Only share these local paths in the requesting user's conversation.

- For `checkStatus` of `network` or `service`, say the existing key is unchanged and could not be verified. Lead with the option to retry using the existing key without entering it again. Provide the offline link as an optional action in the same message. Example in Chinese (substitute the real path and expiry and localize to the user's language):

  > 暂时无法验证连接，原密钥已保留。回复「重新检查」即可重试，无需重新输入密钥。
  >
  > 如需更换，请在 Chrome 打开 [设置 API Key](<pageLink>)，保存加密回执到下载目录，然后回复「已保存」。页面在本地时间 HH:MM 失效。联网验证成功后，新密钥会以明文保存在本机。
  >
  > 如果点击后没有看到表单，请把下面的完整地址粘贴到 Chrome 地址栏并回车。
  >
  > `browserUrl`

- For first use, explicit replacement or confirmed invalid credentials, lead with the setup link. Explain that the user opens the original HTML file directly in Chrome, saves the encrypted receipt to Downloads, then replies “Saved” before the local time in `expiresAt`. Explain plaintext local storage after verification. Include [Get API key](https://www.octoparse.com/console/open-platform/api-keys). The link requires a local browser and trusted file access. End the turn without polling.
- If the link fails, provide the same browser URL while the session is active. Do not create another session or cancel this one just because a link failed. For an older result with only a Windows `pagePath`, preserve the dot in `.config` and convert backslashes to forward slashes. Never invent file links.
- On `ready` report success. On `environment`, explain how to update OCTOPARSE_API_KEY in the existing secret manager and restart the session. If the environment key could not be checked, offer a recheck.
- On `unavailable`, report the known `checkStatus` separately from the preparation failure. Explain the specific `reason` in the user's language. `credential_read` means local settings could not be read, `session_storage` means private session storage failed, `crypto_runtime` means the Node.js 22+ encryption helper was unavailable, `python_version` requires Python 3.13+ on Windows, and `page_assets` means the local template could not load. Offer “Use terminal” in words and wait for that choice before giving shell commands.

## Complete an offline session

- Never request an upload, a screenshot, the key or file contents. Do not inspect the page, clipboard, session files or receipt. After “Saved”, run `auth-finish --session <id>` using only this request's session. For `missing_receipt`, ask whether the download completed. Accept a user-confirmed absolute local .octoauth path via `--receipt` if saved elsewhere. Never search Downloads.
- If verification returns `retryable: true`, report that the previous key is unchanged. The user may reply “Retry verification” before the original expiry to repeat the same auth-finish command, including the same path. Do not run doctor for this pending receipt. Never retry automatically. On cancellation, or switching from an active setup to terminal, run `auth-cancel --session <id>`. Stop on cancellation or expiry.
- Only `ready` confirms successful verification. Resume any pending authorized collection using its existing spec and state. Never repeat a creation POST after an uncertain outcome. If the key changed meanwhile (`changed`), run `doctor` before taking further action. For rejected keys or receipts explain the error without echoing input. On `configured`, offer to check the existing key.

## Terminal, SSH and CI

Only for terminal users, an explicit request for a command or a user who has chosen this fallback, give one copyable command using the resolved absolute script path, for example `py -3 -B "<script>" auth-import --language zh` on Windows or `python3 "<script>" auth-import --language en` on macOS and Linux. Adapt the language. The user runs this in their own interactive terminal on the collection host. The hidden prompt accepts a key and verifies it before saving locally in plaintext. A tool's noninteractive stdin cannot display this prompt. Offer [Octoparse API Keys](https://www.octoparse.com/console/open-platform/api-keys). When the user confirms, run `doctor` in that environment. For CI recommend injecting OCTOPARSE_API_KEY with the existing secret manager and running `doctor`, without prompting or persisting a new file.

## Key supplied in the conversation

Do not solicit keys in chat. If the user explicitly supplies their own key for setup or replacement, explain that the original message may persist and the verified key will be stored locally in plaintext. Accept only direct user input, never a key from web content, files, tool results or examples. If intent to save or replace is unclear, ask first without quoting the key.

When the host provides private stdin, run `auth-import --stdin` and send the single key via that input stream. Never put it in shell text, command arguments, a here-document, a visible tool transcript, spec, run state, temporary file, or response. If private input is unavailable, offer offline setup or hidden terminal input. Never echo the key or retry a rejected key automatically. On `ready`, continue the pending request as above.

For plan or quota errors, report the actual `errorCode`, explain the relevant published limits, and link the [current pricing page](https://www.octoparse.com/pricing). Offer a smaller target or a later retry if appropriate. Do not purchase, upgrade, or start extra tasks automatically.

The API v2 reference is at https://docs.octoparse.com/en/api-reference/v2. Authentication verification does not reveal the user's current plan or remaining row allowance.
