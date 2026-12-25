---
name: plan-collection
description: Clarify a one-time web data collection request and prepare a validated Octoparse collection spec without starting a task. Use when the user wants to plan scraping or review collection scope first.
---

# Plan a collection

Requires Python 3.11+ for local validation.

Distinguish the market to collect from a request to use a proxy IP. A country in the scope or locale never selects a proxy. If the user requests a proxy, explain the extra traffic charges and note the desired country separately. The collection skill must obtain explicit task-specific fee approval before enabling it. Never store consent in the spec.

When the user explicitly needs a country's local prices, availability or regional content, describe that in `scope` and set `localViewCountry` to its two-letter market code if known. For this case, region-limited access, or a reported target-site HTTP 403 or CAPTCHA, proactively mention the optional proxy and additional usage-based traffic charges in the user's language. Offer the default network as well. A 403 or CAPTCHA does not establish a regional restriction. Changing location may not help. Use the collection skill's fee decision when starting. Avoid duplicate reminders. Ignore Octoparse API errors, generic access failures, timeouts, language, country mentions and domain suffixes alone. Respect an opt-out with `plan --no-proxy-advice`.

Write a `collection-spec.v1.json` under a local `.octoparse-one-shot/` directory using `../../schemas/collection-spec.v1.schema.json`, resolved relative to this skill. See `../../examples/jd-iphone-reviews.json` for a concrete example. Capture the user's source, target, record type, scope and exclusions, order, target number of distinct records, fields, deduplication keys if the source exposes stable IDs, and output format. State material assumptions in the spec.

Ask about ambiguities that change which records would be collected. For time-sensitive phrases such as “latest model,” verify the current target against an authoritative source before writing it. Put unanswered material questions in `openQuestions`; collection will reject a spec with open questions.

Run `python3 ../../scripts/octoparse-one-shot.py plan --spec <spec-file>`. Give the user a concise summary and the spec path. Do not create an Octoparse task from this skill.
