#!/usr/bin/env python3
"""Offline packaging checks shared by local development and CI."""

import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from octoparse_one_shot import __version__  # noqa: E402
from octoparse_one_shot.auth_web import _page  # noqa: E402
from octoparse_one_shot.credentials import API_KEYS_URL  # noqa: E402
from octoparse_one_shot.spec import load_spec  # noqa: E402


def main() -> int:
    portable = json.loads((ROOT / "plugin.json").read_text())
    claude = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    project = (ROOT / "pyproject.toml").read_text()
    assert portable["name"] == claude["name"] == "octoparse-one-shot"
    assert portable["version"] == claude["version"] == __version__
    # Keep setup available through normal prompts without blocking the install dialog.
    assert "onboardingSkill" not in portable["extensions"]["com.openai"]
    assert API_KEYS_URL.encode() in _page("zh")
    assert (ROOT / "src/octoparse_one_shot/auth_probe.py").is_file()
    setup = (ROOT / "skills/setup-octoparse/SKILL.md").read_text(encoding="utf-8")
    assert "auth-setup --language" in setup and "--check-network" not in setup
    assert "checkStatus" in setup and "retryable" in setup
    assert "(<pageLink>)" in setup and "`browserUrl`" in setup and "(<pagePath>)" not in setup
    assert "auth-prepare --language" in setup and "auth-finish --session" in setup
    assert "auth-cancel --session" in setup and "auth-import --language" in setup
    assert "require_escalated" not in setup
    collect = (ROOT / "skills/collect-once/SKILL.md").read_text(encoding="utf-8")
    assert "resume --state <state-file> --stream --preview" in collect
    assert "--no-stream" in collect and "stderr" in collect
    assert "--confirm-proxy-fees" in collect and "--no-proxy" in collect
    assert "steer --state" in collect and "turns --state" in collect
    assert "proxy_advice" in collect and "--no-proxy-advice" in collect
    export = (ROOT / "skills/export-dataset/SKILL.md").read_text(encoding="utf-8")
    for body in (collect, export):
        assert "view --task-id" in body and "view --state" in body
        assert "export --task-id" in body and "exportStatus" in body
    for file in ("events.py", "progress.py", "preview.py", "turns.py", "advice.py"):
        assert (ROOT / "src" / "octoparse_one_shot" / file).is_file()
    offline = _page("zh", offline={"expires": 0})
    assert b"connect-src 'none'" in offline and b"fetch(" not in offline
    assert b"encryptReceipt" in offline and b"{{" not in offline
    for file in ("auth_receiver.mjs", "JOSE-LICENSE.md"):
        assert (ROOT / "src" / "octoparse_one_shot" / file).is_file()
    assert "auth-web --background" not in setup
    assert "auth-web --chrome --watch" in (ROOT / "scripts/setup-windows.cmd").read_text()
    assert f'version = "{portable["version"]}"' in project
    paths = list((ROOT / "skills").glob("*/SKILL.md"))
    assert {path.parent.name for path in paths} == {
        "plan-collection", "setup-octoparse", "collect-once", "export-dataset"
    }
    for path in paths:
        body = path.read_text(encoding="utf-8")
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
    assert portable["description"] == claude["description"] == claude_market["description"]
    listing = portable["extensions"]["com.openai"]["interface"]
    assert listing["displayName"] == codex_market["interface"]["displayName"]
    assert listing["developerName"] == portable["author"]["name"]
    assert 0 < len(listing["shortDescription"]) <= 30
    assert 0 < len(listing["longDescription"]) <= 4000
    prompts = listing["defaultPrompt"]
    assert 1 <= len(prompts) <= 3 and len(set(prompts)) == len(prompts)
    assert "api key" in prompts[0].lower() and "check" in prompts[0].lower()
    assert any("replace" in prompt.lower() for prompt in prompts)
    assert all(0 < len(prompt) <= 128 for prompt in prompts)
    for key in ("logo", "composerIcon"):
        path = (ROOT / listing[key]).resolve()
        assert path.is_relative_to(ROOT) and path.is_file(), path
        data = path.read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) <= 5 * 1024 * 1024, path
        width = int.from_bytes(data[16:20], "big")
        height = int.from_bytes(data[20:24], "big")
        assert width == height and 48 <= width <= 4096, path
    print("Repository validation passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
