"""Citation kinds. Each kind is an enum member plus a validator.

A kind is the relationship between a claim and what it rests on, whoever wrote it: an agent's draft and a parse
pipeline's output are checked the same way, and a policy says which kinds each writer may use (bond.policies).
A validator checks a citation as strongly as its kind honestly allows: always its structure (supports and locator
types), and for QUOTE its content. The rest are declared, never checked for meaning.

Vendor values are never copied into a citation: a vendor's label or score is a value in its own document, cited with
CLASSIFICATION or ASSESSMENT. Who wrote a citation isn't part of it: that is the host's record. A kind's meaning
never changes once added; a changed meaning is a new kind.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .locators import LocatorTarget, WholeVersionLocator, names_of
from .models import Citation, CitationKind, DraftRef, EvidenceRef, Issue, IssueCode
from .normalize import clip, normalize

# Text at a support, or at a claim given as a SelfRef; None if it addresses none.
TextAt = Callable[[EvidenceRef], str | None]

_TEXT = names_of(LocatorTarget.TEXT)  # e.g. "text, json or csv", for messages
_REGION = names_of(LocatorTarget.REGION)
_CITE_THE_TRANSCRIPTION = "cite the text transcribed from a region of a page, not the region itself"



@dataclass(frozen=True)
class _Problem:
    """A problem a kind finds with a citation; validate_citation makes it an Issue about that citation."""

    code: IssueCode
    message: str
    hint: str | None = None


@dataclass(frozen=True)
class KindSpec:
    description: str
    validate: Callable[[Citation, TextAt], list[_Problem]]


def _invalid(message: str, hint: str | None = None) -> _Problem:
    return _Problem(IssueCode.INVALID_CITATION, message, hint)


def _check_claim_is_text(c: Citation, text_at: TextAt) -> list[_Problem]:
    if c.subject.addresses is not LocatorTarget.TEXT:
        return [_invalid(f"{c.kind.value} claim must be a {_TEXT} locator, got {c.subject.type.value}")]
    if text_at(DraftRef(c.subject)) is None:
        return [_invalid(f"{c.kind.value} claim must address text, but its locator holds none",
                         "point at a string value or a range inside one")]
    return []


def _check_one_region_support(c: Citation) -> list[_Problem]:
    """Exactly one support, addressing a region of a page: what a transcription reads, or a classification labels."""
    if len(c.evidence_refs) != 1:
        return [_invalid(f"{c.kind.value} needs exactly 1 support, got {len(c.evidence_refs)}")]
    locator = c.evidence_refs[0].locator
    if locator.addresses is not LocatorTarget.REGION:
        return [_invalid(f"{c.kind.value} support must be a region of a page (a {_REGION} locator), "
                         f"got {locator.type.value}")]
    return []


def _check_supports_are_text(c: Citation, hint: str | None = None) -> list[_Problem]:
    return [
        _invalid(f"{c.kind.value} support {i} must be a {_TEXT} locator, got {s.locator.type.value}", hint)
        for i, s in enumerate(c.evidence_refs)
        if s.locator.addresses is not LocatorTarget.TEXT
    ]


def _validate_region_reading(c: Citation, text_at: TextAt) -> list[_Problem]:
    """A transcription or classification: text read from, or a label given to, a region of a page."""
    return _check_claim_is_text(c, text_at) + _check_one_region_support(c)


def _validate_quote(c: Citation, text_at: TextAt) -> list[_Problem]:
    problems = _check_claim_is_text(c, text_at)
    if len(c.evidence_refs) != 1:
        return problems + [_invalid(f"quote needs exactly 1 support, got {len(c.evidence_refs)}",
                                    "cite several sources with a paraphrase")]
    support = c.evidence_refs[0]
    if support.locator.addresses is not LocatorTarget.TEXT:
        return problems + [_invalid(f"quote support must be a {_TEXT} locator, got {support.locator.type.value}",
                                    _CITE_THE_TRANSCRIPTION)]
    support_text = text_at(support)
    if support_text is None:
        return problems + [_invalid("quote support must address text, but its locator holds none")]
    claim_text = text_at(DraftRef(c.subject))
    if problems or claim_text is None:
        return problems
    if normalize(claim_text, fold_case=False).text != normalize(support_text, fold_case=False).text:
        problems.append(_Problem(
            IssueCode.QUOTE_MISMATCH,
            f"quote claim {clip(claim_text)!r} does not match its support {clip(support_text)!r}",
            "quote verbatim (whitespace, curly quotes and line-break hyphens are forgiven), or use paraphrase",
        ))
    return problems


def _validate_paraphrase(c: Citation, text_at: TextAt) -> list[_Problem]:
    problems = _check_claim_is_text(c, text_at)
    if not c.evidence_refs:
        problems.append(_invalid("paraphrase needs at least 1 support"))
    return problems + _check_supports_are_text(c, _CITE_THE_TRANSCRIPTION)


def _validate_unsourced(c: Citation, text_at: TextAt) -> list[_Problem]:
    problems = []
    if c.evidence_refs:
        problems.append(_invalid(f"unsourced takes no supports, got {len(c.evidence_refs)}",
                                 "cite content that rests on a source with quote, paraphrase or transcription"))
    if isinstance(c.subject, WholeVersionLocator):
        problems.append(_invalid("unsourced claim cannot be the whole version",
                                 "use an explicit text or value locator for regions with no declared support"))
    return problems


def _validate_source(c: Citation, text_at: TextAt) -> list[_Problem]:
    problems = []
    if c.evidence_refs:
        problems.append(_invalid(f"source takes no supports, got {len(c.evidence_refs)}",
                                 "a source region is a declared origin of evidence; cite what rests on other versions separately"))
    return problems


def _validate_description(c: Citation, text_at: TextAt) -> list[_Problem]:
    """A description of what a region shows, such as a figure's summary: text, resting on regions of a page."""
    problems = _check_claim_is_text(c, text_at)
    if not c.evidence_refs:
        problems.append(_invalid("description needs at least 1 support: the region it describes"))
    return problems + [
        _invalid(f"description support {i} must be a region of a page (a {_REGION} locator), got "
                 f"{s.locator.type.value}", "a description says what a region shows; cite text with paraphrase")
        for i, s in enumerate(c.evidence_refs)
        if s.locator.addresses is not LocatorTarget.REGION
    ]


def _validate_assessment(c: Citation, text_at: TextAt) -> list[_Problem]:
    problems = _check_claim_is_text(c, text_at)
    if not c.evidence_refs:
        problems.append(_invalid("assessment needs at least 1 support"))
    return problems + _check_supports_are_text(c, "an assessment judges text, e.g. a transcriber's confidence in the "
                                                  "text it read")


KINDS: dict[CitationKind, KindSpec] = {
    CitationKind.TRANSCRIPTION: KindSpec(
        "claim is text read from a visual region of a page, e.g. of a PDF", _validate_region_reading,
    ),
    CitationKind.QUOTE: KindSpec("claim is the supporting text, verbatim", _validate_quote),
    CitationKind.PARAPHRASE: KindSpec(
        "writer declares the text supports the claim; semantic support is not evaluated", _validate_paraphrase,
    ),
    CitationKind.UNSOURCED: KindSpec(
        "no supporting evidence is declared for the claim, e.g. a heading, id or vendor metadata", _validate_unsourced,
    ),
    CitationKind.SOURCE: KindSpec(
        "claim is a declared origin of evidence, without an assertion of authority: a whole file or a "
        "reviewer's own rationale", _validate_source,
    ),
    CitationKind.CLASSIFICATION: KindSpec(
        "claim is a label assigned to a visual region of a page, e.g. a block type", _validate_region_reading,
    ),
    CitationKind.ASSESSMENT: KindSpec(
        "claim is a judgment of the text it rests on, e.g. a transcriber's confidence in the text it read",
        _validate_assessment,
    ),
    CitationKind.DESCRIPTION: KindSpec(
        "claim describes what a visual region of a page shows, e.g. a figure's summary", _validate_description,
    ),
}


def validate_citation(c: Citation, index: int, text_at: TextAt) -> list[Issue]:
    """Every problem with citation index's supports and claim, by the rules of its kind."""
    return [Issue(p.code, p.message, citation_index=index, locator=c.subject, hint=p.hint)
            for p in KINDS[c.kind].validate(c, text_at)]

