"""What a release relies on: one version everywhere, and a README that works on PyPI."""

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[1]


def _json(path: str) -> dict:
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def test_every_package_has_the_same_version():
    app = re.search(r'name: "Bond", version: "([^"]+)"', (ROOT / "ui/src/app/host.ts").read_text(encoding="utf-8"))
    assert app
    versions = {
        "pyproject.toml": tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"],
        "ui/src/app/host.ts": app[1],
        **{path: _json(path)["version"] for path in (
            "packaging/mcpb/manifest.json",
            "packages/manifest/package.json", "packages/manifest/package-lock.json",
            "ui/package.json", "ui/package-lock.json",
        )},
    }
    assert len(set(versions.values())) == 1, versions


def test_the_readme_installs_this_version():
    version = _json("ui/package.json")["version"]
    wheels = re.findall(r"releases/download/(\S+?\.whl)", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert wheels == [f"v{version}/bond_provenance-{version}-py3-none-any.whl"]


def test_the_npm_package_ships_the_same_license():
    assert (ROOT / "packages/manifest/LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()


def test_readme_links_are_absolute():
    """PyPI shows the README, where a relative link goes nowhere. Links into this repository name files that exist."""
    links = re.findall(r"\]\(([^)]+)\)", (ROOT / "README.md").read_text(encoding="utf-8"))
    assert [link for link in links if not link.startswith(("https://", "#"))] == []
    ours = [m[1] for link in links if (m := re.match(r"https://\S+/Alpacolypse/bond/(?:blob/)?main/([^#]+)", link))]
    assert ours and [path for path in ours if not (ROOT / path).exists()] == []
