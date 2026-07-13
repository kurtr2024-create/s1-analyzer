"""
filings.py -- SEC S-1 fetch + section extraction (the data-access boundary).

Keyless. Uses EdgarTools (pip install edgartools). SEC requires an identity
(User-Agent) string on every request; set it from .env before any fetch.

LOCKED foundation schema (architecture-review 2026-07-12, FIX-FIRST #3):
this module RETAINS raw section text (source events), not just derived findings,
so every figure in the final brief is traceable back to (accession + section).
Nothing downstream may emit a claim without a SourceRef pointing here.

Section extraction is heading-based and works on any S-1 text -- including the
offline synthetic fixture the test suite uses -- so the pipeline is verifiable
without a network round-trip.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCHEMA_VERSION = 1

# Canonical S-1 sections we slice out, in the order they typically appear.
# key -> list of header regex fragments that mark the start of that section.
_SECTION_HEADERS: dict[str, list[str]] = {
    "prospectus_summary": [r"prospectus summary", r"summary of the prospectus"],
    "risk_factors": [r"risk factors"],
    "use_of_proceeds": [r"use of proceeds"],
    "capitalization": [r"capitalization"],
    "mdna": [
        # Real EDGAR text uses the curly apostrophe (U+2019), not ASCII '
        "management[’']?s discussion and analysis",
        r"md&a",
    ],
    "business": [r"^\s*business\b", r"our business"],
    "financial_statements": [
        r"financial statements",
        r"index to financial statements",
        r"consolidated statements of operations",
    ],
}


@dataclass
class FilingRef:
    """Provenance handle for one filing. Everything downstream cites this."""

    company: str
    cik: str | None
    accession: str | None
    form: str
    filing_date: str | None  # ISO 8601 date string
    source_url: str | None
    schema_version: int = SCHEMA_VERSION


@dataclass
class S1Filing:
    """A parsed S-1: its provenance handle plus raw text per section.

    `sections` maps a canonical section key (see _SECTION_HEADERS) to the raw
    extracted text. Missing sections map to "" and are surfaced, not hidden.
    """

    ref: FilingRef
    sections: dict[str, str] = field(default_factory=dict)
    full_text: str = ""
    schema_version: int = SCHEMA_VERSION

    def section(self, key: str) -> str:
        return self.sections.get(key, "")

    def missing_sections(self) -> list[str]:
        return [k for k in _SECTION_HEADERS if not self.sections.get(k, "").strip()]


def set_sec_identity(identity: str | None = None) -> str:
    """Set the SEC User-Agent identity. Reads .env SEC_IDENTITY if not passed.

    Returns the identity used. Raises if none is available -- SEC rejects
    anonymous requests, so we fail loud rather than get silently throttled.
    """
    if not identity and not os.environ.get("SEC_IDENTITY"):
        try:
            from dotenv import load_dotenv

            load_dotenv(HERE / ".env")
        except ImportError:
            pass
    ident = identity or os.environ.get("SEC_IDENTITY", "").strip().strip('"')
    if not ident:
        raise RuntimeError(
            "No SEC identity. Set SEC_IDENTITY in .env (\"Name email@domain\") "
            "or pass identity=. SEC requires it on every request."
        )
    try:
        from edgar import set_identity  # type: ignore

        set_identity(ident)
    except ImportError:
        # edgartools not installed yet -- fine for offline-fixture code paths.
        pass
    return ident


def extract_sections(text: str) -> dict[str, str]:
    """Slice raw S-1 text into canonical sections by heading.

    Deterministic and network-free: the same logic runs on a live EDGAR pull
    and on the offline test fixture. A section runs until the next recognized
    header. Unknown / missing sections are simply absent (caller checks
    S1Filing.missing_sections()).
    """
    if not text:
        return {}

    # Build one combined header pattern with a named group per section key.
    marks: list[tuple[int, str]] = []
    for key, fragments in _SECTION_HEADERS.items():
        for frag in fragments:
            for m in re.finditer(frag, text, flags=re.IGNORECASE | re.MULTILINE):
                marks.append((m.start(), key))
    if not marks:
        return {}

    marks.sort()
    # Dedupe marks at the same position, then slice between consecutive marks.
    # A header repeats (table of contents, cross-references) -- TOC hits yield
    # tiny slices, the real section yields a big one, so per key we keep the
    # LARGEST slice rather than the first occurrence.
    dedup: list[tuple[int, str]] = []
    for pos, key in marks:
        if dedup and dedup[-1][0] == pos:
            continue
        dedup.append((pos, key))

    sections: dict[str, str] = {}
    for i, (pos, key) in enumerate(dedup):
        end = dedup[i + 1][0] if i + 1 < len(dedup) else len(text)
        chunk = text[pos:end].strip()
        if len(chunk) > len(sections.get(key, "")):
            sections[key] = chunk
    return sections


def from_text(text: str, *, company: str, accession: str | None = None,
              filing_date: str | None = None, source_url: str | None = None,
              cik: str | None = None) -> S1Filing:
    """Build an S1Filing from raw text (used by the offline fixture path)."""
    ref = FilingRef(
        company=company, cik=cik, accession=accession, form="S-1",
        filing_date=filing_date, source_url=source_url,
    )
    return S1Filing(ref=ref, sections=extract_sections(text), full_text=text)


def fetch_latest_s1(ticker_or_cik: str, *, identity: str | None = None) -> S1Filing:
    """Fetch the most recent S-1 for a company from SEC EDGAR (live, keyless).

    Requires edgartools installed and network access. Raises on either so the
    caller can fall back / skip; the offline fixture path (from_text) does not
    depend on this.
    """
    set_sec_identity(identity)
    from edgar import Company  # type: ignore

    company = Company(ticker_or_cik)
    filings = company.get_filings(form="S-1")
    if filings is None or len(filings) == 0:
        raise LookupError(f"No S-1 filings found for {ticker_or_cik!r}")
    latest = filings.latest()
    text = latest.text()
    return S1Filing(
        ref=FilingRef(
            company=getattr(company, "name", str(ticker_or_cik)),
            cik=str(getattr(company, "cik", "") or ""),
            accession=getattr(latest, "accession_no", None),
            form="S-1",
            filing_date=str(getattr(latest, "filing_date", "") or "") or None,
            source_url=getattr(latest, "filing_url", None),
        ),
        sections=extract_sections(text),
        full_text=text,
    )
