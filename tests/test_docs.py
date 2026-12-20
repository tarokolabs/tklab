"""The documentation: English pages, a Traditional Chinese translation next to each
(<page>.zh-TW.md) with the same structure, links that resolve, every setting documented."""

import dataclasses
import re
from pathlib import Path

import pytest

from tklab import config

ROOT = Path(__file__).resolve().parents[1]
ZH = ".zh-TW.md"
PAGES = [ROOT / "README.md", ROOT / "README.zh-TW.md", *sorted((ROOT / "docs").rglob("*.md"))]
ENGLISH = [p for p in PAGES if not p.name.endswith(ZH)]
FENCE = re.compile(r"^```.*?^```$", re.MULTILINE | re.DOTALL)


def rel(p):
    return str(p.relative_to(ROOT))


def translation(p):
    return p.with_name(p.name.removesuffix(".md") + ZH)


def links(p):
    """(path, anchor) of every link to a file of the repo; the path is empty within the page."""
    found = re.findall(r"\]\(([^)\s]+)\)", FENCE.sub("", p.read_text()))
    parts = [x.partition("#") for x in found if not x.startswith("http")]
    return [(path, anchor) for path, _, anchor in parts]


def headings(p):
    prose = FENCE.sub("", p.read_text())
    return [(len(m[0]), m[1]) for m in re.findall(r"^(#+) (.+)$", prose, re.MULTILINE)]


def slug(heading):
    """The anchor GitHub gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def test_every_page_has_its_translation():
    assert {translation(p) for p in ENGLISH} == {p for p in PAGES if p.name.endswith(ZH)}


@pytest.mark.parametrize("page", ENGLISH, ids=rel)
def test_a_page_and_its_translation_match(page):
    other = translation(page)
    assert f"({other.name})" in page.read_text().split("\n## ")[0]
    assert f"({page.name})" in other.read_text().split("\n## ")[0]
    assert [n for n, _ in headings(page)] == [n for n, _ in headings(other)]
    assert len(FENCE.findall(page.read_text())) == len(FENCE.findall(other.read_text()))


@pytest.mark.parametrize("page", PAGES, ids=rel)
def test_links_resolve_and_stay_in_the_language(page):
    switch = (
        page.name.removesuffix(ZH) + ".md" if page.name.endswith(ZH) else translation(page).name
    )
    for path, anchor in links(page):
        to = (page.parent / path).resolve() if path else page
        assert to.exists(), path
        if path.endswith(".md") and path != switch:
            assert path.endswith(ZH) == page.name.endswith(ZH), path
        if anchor:
            assert anchor in {slug(h) for _, h in headings(to)}, f"{path}#{anchor}"


@pytest.mark.parametrize("name", ["README.md", "README.zh-TW.md"])
def test_readme_lists_every_page(name):
    listed = {x for x, _ in links(ROOT / name) if x.startswith("docs/")}
    chinese = name.endswith(ZH)
    assert listed == {rel(p) for p in PAGES if p.parent != ROOT and p.name.endswith(ZH) == chinese}


@pytest.mark.parametrize("name", ["configuration.md", "configuration.zh-TW.md"])
def test_every_setting_is_documented(name):
    page = (ROOT / "docs" / name).read_text()
    for section in dataclasses.fields(config.Config):
        cls = getattr(config, section.type)
        table = page.split(f"### `[{section.name}]`")[1].split("\n#")[0]
        rows = set(re.findall(r"^\| `([a-z0-9_]+)`", table, re.MULTILINE))
        assert rows == {f.name for f in dataclasses.fields(cls)}, section.name
