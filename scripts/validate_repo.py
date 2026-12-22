#!/usr/bin/env python3
"""Offline packaging checks shared by local development and CI."""

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from octoparse_one_shot.spec import load_spec  # noqa: E402


def main() -> int:
    portable = json.loads((ROOT / "plugin.json").read_text())
    claude = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    project = (ROOT / "pyproject.toml").read_text()
    assert portable["name"] == claude["name"] == "octoparse-one-shot"
    assert portable["version"] == claude["version"]
    assert f'version = "{portable["version"]}"' in project
    paths = list((ROOT / "skills").glob("*/SKILL.md"))
    assert {path.parent.name for path in paths} == {
        "plan-collection", "setup-octoparse", "collect-once", "export-dataset"
    }
    for path in paths:
        body = path.read_text()
        assert body.startswith("---\n"), path
        frontmatter = body.split("---\n", 2)[1]
        name = re.search(r"^name: (.+)$", frontmatter, re.MULTILINE)
        description = re.search(r"^description: (.+)$", frontmatter, re.MULTILINE)
        assert name and name.group(1) == path.parent.name, path
        assert description and description.group(1).strip(), path
    load_spec(ROOT / "examples/jd-iphone-reviews.json")
    claude_market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    codex_market = json.loads((ROOT / ".agents/plugins/marketplace.json").read_text())
    assert claude_market["plugins"][0]["name"] == portable["name"]
    assert codex_market["plugins"][0]["name"] == portable["name"]
    print("Repository validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
