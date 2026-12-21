---
name: plan-collection
description: Clarify a one-time web data collection request and prepare a validated Octoparse collection spec without starting a task. Use when the user wants to plan scraping or review collection scope first.
---

# Plan a collection

Requires Python 3.11+ for local validation.

Write a `collection-spec.v1.json` under a local `.octoparse-one-shot/` directory using `../../schemas/collection-spec.v1.schema.json`, resolved relative to this skill. See `../../examples/jd-iphone-reviews.json` for a concrete example. Capture the user's source, target, record type, scope and exclusions, order, target number of distinct records, fields, deduplication keys if the source exposes stable IDs, and output format. State material assumptions in the spec.

Ask about ambiguities that change which records would be collected. For time-sensitive phrases such as “latest model,” verify the current target against an authoritative source before writing it. Put unanswered material questions in `openQuestions`; collection will reject a spec with open questions.

Run `python3 ../../scripts/octoparse-one-shot.py plan --spec <spec-file>`. Give the user a concise summary and the spec path. Do not create an Octoparse task from this skill.
