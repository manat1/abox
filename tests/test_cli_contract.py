"""Interface between scripts/abox-core (backend of the abox CLI) and the Justfiles.

scripts/abox (Python, for box users and administrators) parses the commands; scripts/abox-core (bash) does the
work, built on recipes of box/Justfile and egress/Justfile (development tools). These tests keep both sides in
step:

  * every recipe the CLI calls exists, and is marked [group("cli")] in its Justfile,
  * every recipe in the group "cli" is called by the CLI (the group is exactly the interface),
  * every recipe box/Justfile calls in egress/Justfile or in itself exists.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CLI = (ROOT / "scripts" / "abox-core").read_text(encoding="utf-8")
JUSTFILES = {"box": ROOT / "box" / "Justfile", "egress": ROOT / "egress" / "Justfile"}
RECIPE = r"([a-z_][a-z0-9_-]*)"

pytestmark = pytest.mark.skipif(shutil.which("just") is None, reason="just is not installed")


def dump(justfile: Path) -> dict:
    # --dump does not evaluate variables, so box/Justfile needs no BOX.
    out = subprocess.run(["just", "--justfile", str(justfile), "--dump", "--dump-format", "json"],
                         check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def recipes(name: str, aliases: bool = True) -> dict[str, set[str]]:
    """Recipes (and aliases, with the groups of their target) of a Justfile with their groups."""
    data = dump(JUSTFILES[name])
    result = {
        r: {a["group"] for a in spec["attributes"] if isinstance(a, dict) and "group" in a}
        for r, spec in data["recipes"].items()
    }
    for alias, spec in (data.get("aliases", {}) if aliases else {}).items():
        result[alias] = result.get(spec["target"], set())
    return result


def cli_calls() -> dict[str, set[str]]:
    """Recipes scripts/abox-core calls: through jb/je, or just --justfile "$box_just"/"$egress_just"."""
    calls: dict[str, set[str]] = {"box": set(), "egress": set()}
    for short, recipe in re.findall(rf"\b(jb|je)[ \t]+{RECIPE}", CLI):
        calls["box" if short == "jb" else "egress"].add(recipe)
    for name, recipe in re.findall(rf'just --justfile "\$(box|egress)_just"[ \t]+{RECIPE}', CLI):
        calls[name].add(recipe)
    return calls


def test_cli_calls_are_found():
    calls = cli_calls()
    assert {"up", "run", "validate"} <= calls["box"]
    assert {"ensure-running", "check", "logs"} <= calls["egress"]


@pytest.mark.parametrize("name", sorted(JUSTFILES))
def test_cli_calls_existing_recipes_of_group_cli(name):
    have = recipes(name)
    called = cli_calls()[name]
    missing = sorted(r for r in called if r not in have)
    assert not missing, f"scripts/abox-core calls recipes missing in {name}/Justfile: {missing}"
    ungrouped = sorted(r for r in called if "cli" not in have[r])
    assert not ungrouped, f'recipes called by scripts/abox-core without [group("cli")] in {name}/Justfile: {ungrouped}'


@pytest.mark.parametrize("name", sorted(JUSTFILES))
def test_group_cli_is_exactly_what_the_cli_calls(name):
    grouped = {r for r, groups in recipes(name, aliases=False).items() if "cli" in groups}
    unused = sorted(grouped - cli_calls()[name])
    assert not unused, f'[group("cli")] in {name}/Justfile but not called by scripts/abox-core: {unused}'


def test_box_justfile_calls_existing_recipes():
    text = JUSTFILES["box"].read_text(encoding="utf-8")
    egress, box = recipes("egress"), recipes("box")
    to_egress = set(re.findall(rf'just --justfile "\{{\{{egress_just\}}\}}"[ \t]+{RECIPE}', text))
    to_self = set(re.findall(rf'just --justfile "(?:\{{\{{source_file\(\)\}}\}}|\$self)"[ \t]+{RECIPE}', text))
    # Multi-recipe calls (just ... start creds skills-sync …): every word after the first recipe, too.
    for line in re.findall(r'just --justfile "(?:\{\{source_file\(\)\}\}|\$self)"[ \t]+([^\n"$<>|&;]*)', text):
        for word in line.split():
            if not re.fullmatch(RECIPE, word):
                break  # arguments of the last recipe (-v, --warn, …)
            to_self.add(word)
    assert {"add-client", "eval"} <= to_egress
    assert not sorted(to_egress - set(egress)), "box/Justfile calls missing egress recipes"
    assert not sorted(to_self - set(box)), "box/Justfile calls missing recipes of its own"
