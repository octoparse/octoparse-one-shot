---
name: export-dataset
description: Export an existing Octoparse One Shot run's cached dataset to a local CSV, JSONL, or JSON file. Use when the user wants to save or convert collected results without starting another collection.
---

# Export a collected dataset

Requires Python 3.11+ and the run's `.state.json` file. Use the bundled CLI at `../../scripts/octoparse-one-shot.py`, resolved relative to this skill's directory. This export uses cached data pages and needs no API key or network access.

1. Find the run state from the current conversation or ask for its path. If the run has not finished downloading, follow `collect-once` to resume that same task; never call `start` just to export. If the run is empty or failed, explain that there are no completed cached rows to export.
2. Choose the user's output path. Use a file under `.octoparse-one-shot/` when they do not specify one. The extension chooses the format: `.csv`, `.jsonl`, or `.json`. CSV includes the requested spec fields; JSON and JSONL preserve all source fields. CSV is encoded as UTF-8 with BOM for spreadsheet compatibility.
3. Run `python3 ../../scripts/octoparse-one-shot.py export --state <state-file> --output <output-file>`. The CLI refuses to replace an existing file. Use `--overwrite` only when the user requested replacing that file.
4. Check the returned `status`, `collectionStatus`, `savedCount`, `targetCount`, `missingFields`, and `outputPath`; confirm the file exists. Report the actual row count and any partial result. Do not describe a file with fewer rows than requested as complete.

The command does not change the original run state or create a new Octoparse task. Keep state files, cached pages, and exported records out of Git commits unless the user explicitly wants to publish the data.
