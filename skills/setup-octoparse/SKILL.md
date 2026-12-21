---
name: setup-octoparse
description: Help a user configure and verify an Octoparse API key locally, and explain plan limits when they block a collection. Use when authentication is missing, invalid, or the requested row count may exceed plan limits.
---

# Set up Octoparse

Requires Python 3.11+ and network access to `openapi.octoparse.com`.

1. Direct the user to [Octoparse API Keys](https://www.octoparse.com/console/account-center/api-keys) to create a key. Never ask them to paste it into chat or a repository file.
2. Have the user run `python3 ../../scripts/octoparse-one-shot.py auth-import` in their own terminal. This prompts without echo, verifies the key using a read-only API call, and stores it in a user-private local file. Alternatively, the user can provide `OCTOPARSE_API_KEY` from their own secret manager; that environment variable takes precedence. Explain that the local file is permission-restricted plaintext and can be removed with `auth-clear`.
3. Run `doctor` after setup. On `401`, direct the user to replace the key. Keep the existing collection spec and state file so they can resume.
4. For plan or quota errors, report the actual `errorCode`, explain the relevant published limits, and link the [current pricing page](https://www.octoparse.com/pricing). Offer a smaller target or a later retry if appropriate. Do not purchase, upgrade, or start extra tasks automatically.

The API v2 reference is at https://docs.octoparse.com/en/api-reference/v2. Authentication verification does not reveal the user's current plan or remaining row allowance.
