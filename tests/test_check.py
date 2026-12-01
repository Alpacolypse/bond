"""Checking a write apart from keeping it: check returns the Output a host keeps, and put hands it over."""

from __future__ import annotations

import pytest

from bond import Citation, CitationKind, Format, IssueCode, Ref, TextLocator, VersionId, VersionLocator, WriteError
from bond.folder import Folder
from conftest import folder, ingest, local

TEXT = "A note."
WHOLE = [Citation(CitationKind.SOURCE, VersionLocator(), [])]


async def test_checking_stores_nothing_and_put_keeps_it(bond):
    output = await bond.check(TEXT, WHOLE, format=Format.MARKDOWN, name="note")
    assert (output.name, output.data) == ("note", TEXT.encode())
    assert await bond.listing() == []
    version = await bond.put(output)
    assert (await bond.ref("note")) == version == output.digest  # a folder's ref


async def test_check_refuses_with_every_issue_a_write_would_have(bond):
    with pytest.raises(WriteError) as checked:
        await bond.check("Uncovered words.", [], format=Format.MARKDOWN, name="note")
    with pytest.raises(WriteError) as written:
        await bond.write("Uncovered words.", [], format=Format.MARKDOWN, name="note")
    assert checked.value.codes == written.value.codes == [IssueCode.UNCOVERED_CLAIM]


async def test_putting_twice_is_harmless(bond):
    output = await bond.check(TEXT, WHOLE, format=Format.MARKDOWN, name="note")
    assert await bond.put(output) == await bond.put(output)
    assert [d.name for d in await bond.listing()] == ["note"]


async def test_an_output_its_host_wont_put_where_asked_keeps_nothing(bond):
    first = await bond.write(TEXT, WHOLE, format=Format.MARKDOWN, name="note")
    late = await bond.check("Mine.", WHOLE, format=Format.MARKDOWN, name="note", replaces=first)
    await bond.write("Theirs.", WHOLE, format=Format.MARKDOWN, name="note", replaces=first)
    with pytest.raises(WriteError) as e:
        await bond.put(late)
    assert e.value.codes == [IssueCode.STALE_BASE]
    assert await bond.corpus.records([VersionId(late.digest)]) == {}


async def test_an_output_is_put_from_another_bond_of_its_workspace(bond):
    output = await bond.check(TEXT, WHOLE, format=Format.MARKDOWN, name="note")
    other = Folder(folder(bond).root).bond()  # another engine on the same folder
    version = await other.put(output)
    assert (await bond.ref("note")) == version


async def test_a_write_may_cite_a_linked_workspace(bond):
    policies = local(folder(bond).root.parent / "policies")
    text = b"Six weeks of written notice."
    policy = await ingest(policies, "policy.md", text)
    bond.set_links([policies])
    quoted = [Citation(CitationKind.QUOTE, TextLocator(0, len(text)), [Ref(policy, TextLocator(0, len(text)))])]
    await bond.write(text, quoted, format=Format.MARKDOWN, name="summary")
    assert [d.name for d in await bond.listing()] == ["summary"]  # cited where it is, not copied
