"""
analyzer.py -- turn a parsed S-1 into structured, SOURCED findings.

Foundation scope: the FINDINGS SCHEMA + a DETERMINISTIC extraction stub
(keyword scan with per-finding provenance). The LLM synthesis pass that
replaces/augments this is the NEXT phase and is gated behind config
llm_synthesis=false.

Non-negotiable (architecture-review 2026-07-12, FIX-FIRST #3): every Finding
carries a SourceRef (accession + section). No sourceless claims. Money uses
Decimal (FIX-FIRST #2). Severity/kind are controlled enums (fix-soon: no free
text).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from enum import Enum
from pathlib import Path

import filings as flg

HERE = Path(__file__).resolve().parent
SCHEMA_VERSION = 2  # v2: adds `synthesis` marker ("deterministic" | "llm")
MIN_QUOTE_ANCHOR = 20  # chars; an LLM claim's quote must be a real anchor, not a stopword


class Kind(str, Enum):
    RED_FLAG = "red_flag"
    RISK = "risk"
    STRENGTH = "strength"


class Severity(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class SourceRef:
    """Provenance for a single claim. Points back into the filing."""

    accession: str | None
    section: str            # canonical section key from filings._SECTION_HEADERS
    note: str = ""          # e.g. the matched term or a short quote anchor


@dataclass
class Finding:
    kind: Kind
    severity: Severity
    text: str
    source: SourceRef


@dataclass
class ValuationRange:
    """Money as Decimal. `method` states how the range was derived."""

    low: Decimal | None
    mid: Decimal | None
    high: Decimal | None
    method: str
    sources: list[SourceRef] = field(default_factory=list)


@dataclass
class S1Findings:
    company: str
    accession: str | None
    findings: list[Finding]
    valuation: ValuationRange
    sections_present: list[str]
    sections_missing: list[str]
    synthesis: str = "deterministic"  # "deterministic" | "llm"
    schema_version: int = SCHEMA_VERSION

    # ---- provenance gate -------------------------------------------------
    def unsourced(self) -> list[Finding]:
        """Findings missing a section pointer. Must be empty to pass verify."""
        return [f for f in self.findings if not (f.source and f.source.section)]


def _load_red_flag_terms() -> list[str]:
    cfg = json.loads((HERE / "config.json").read_text())
    return [t.lower() for t in cfg.get("red_flag_terms", [])]


def extract_findings(filing: "flg.S1Filing", terms: list[str] | None = None) -> S1Findings:
    """DETERMINISTIC foundation stub: scan raw section text for red-flag terms,
    emitting one sourced Finding per hit. Proves the extract -> source ->
    report pipeline end to end without an LLM. Replaced/augmented next phase.
    """
    terms = terms if terms is not None else _load_red_flag_terms()
    acc = filing.ref.accession
    findings: list[Finding] = []

    for section_key, raw in filing.sections.items():
        low = raw.lower()
        for term in terms:
            if term in low:
                findings.append(
                    Finding(
                        kind=Kind.RED_FLAG,
                        severity=Severity.MEDIUM,
                        text=f"S-1 language matches '{term}' in the {section_key} section.",
                        source=SourceRef(accession=acc, section=section_key, note=term),
                    )
                )

    valuation = ValuationRange(
        low=None, mid=None, high=None,
        method="not_computed_in_foundation",
        sources=[],
    )
    return S1Findings(
        company=filing.ref.company,
        accession=acc,
        findings=findings,
        valuation=valuation,
        sections_present=[k for k, v in filing.sections.items() if v.strip()],
        sections_missing=filing.missing_sections(),
    )


def _norm(s: str) -> str:
    """Whitespace-normalize for quote anchoring (S-1 text is hard-wrapped)."""
    return " ".join(s.split())


class LLMFindingsError(ValueError):
    """Raised when an LLM-authored findings payload fails the provenance gate.

    Carries every violation, not just the first, so the analyst can fix the
    payload in one pass.
    """

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__(
            f"{len(problems)} provenance-gate violation(s):\n  - "
            + "\n  - ".join(problems)
        )


def load_llm_findings(filing: "flg.S1Filing", payload: dict | str) -> S1Findings:
    """Validate an LLM-authored findings payload against the filing itself.

    This is the gate that makes `llm_synthesis` safe to enable (DESIGN-DECISIONS
    #2): the model writing the analysis never touches the report directly. Its
    JSON must pass here first, and every claim needs a verbatim quote from the
    section it cites (whitespace-normalized match). A claim the filing doesn't
    contain cannot render.

    Payload shape (all strings; money values are Decimal-parsable strings):
      {
        "findings": [
          {"kind": "red_flag|risk|strength", "severity": "high|medium|low",
           "text": "the claim", "section": "<canonical section key>",
           "quote": "verbatim excerpt >= 20 chars from that section"}
        ],
        "valuation": {                       # optional; omit if not defensible
          "low": "...", "mid": "...", "high": "...",
          "method": "how the range was derived",
          "sources": [{"section": "...", "quote": "..."}]
        }
      }
    """
    if isinstance(payload, str):
        payload = json.loads(payload)

    problems: list[str] = []
    normed_sections = {k: _norm(v) for k, v in filing.sections.items()}
    acc = filing.ref.accession

    def _check_anchor(where: str, section: str, quote: str) -> SourceRef | None:
        if section not in filing.sections or not filing.sections[section].strip():
            problems.append(f"{where}: section {section!r} not present in filing "
                            f"(have: {sorted(k for k, v in filing.sections.items() if v.strip())})")
            return None
        q = _norm(quote or "")
        if len(q) < MIN_QUOTE_ANCHOR:
            problems.append(f"{where}: quote anchor too short "
                            f"({len(q)} < {MIN_QUOTE_ANCHOR} chars): {quote!r}")
            return None
        if q not in normed_sections[section]:
            problems.append(f"{where}: quote not found verbatim in {section!r}: "
                            f"{quote[:80]!r}")
            return None
        return SourceRef(accession=acc, section=section, note=quote.strip())

    findings: list[Finding] = []
    raw_findings = payload.get("findings", [])
    if not raw_findings:
        problems.append("payload has no findings")
    for i, rf in enumerate(raw_findings):
        where = f"findings[{i}]"
        try:
            kind = Kind(rf.get("kind", ""))
            severity = Severity(rf.get("severity", ""))
        except ValueError:
            problems.append(f"{where}: kind/severity not in enums "
                            f"(got {rf.get('kind')!r}/{rf.get('severity')!r})")
            continue
        text = (rf.get("text") or "").strip()
        if not text:
            problems.append(f"{where}: empty claim text")
            continue
        src = _check_anchor(where, rf.get("section", ""), rf.get("quote", ""))
        if src is None:
            continue
        findings.append(Finding(kind=kind, severity=severity, text=text, source=src))

    val = payload.get("valuation") or {}
    v_sources: list[SourceRef] = []
    low = mid = high = None
    method = "not_computed"
    if any(val.get(k) for k in ("low", "mid", "high")):
        method = (val.get("method") or "").strip()
        if not method:
            problems.append("valuation: range given without a method")
        try:
            low = Decimal(str(val["low"])) if val.get("low") else None
            mid = Decimal(str(val["mid"])) if val.get("mid") else None
            high = Decimal(str(val["high"])) if val.get("high") else None
        except Exception:
            problems.append(f"valuation: non-Decimal value in "
                            f"{ {k: val.get(k) for k in ('low', 'mid', 'high')} }")
        raw_srcs = val.get("sources", [])
        if not raw_srcs:
            problems.append("valuation: range given without a filing source")
        for j, rs in enumerate(raw_srcs):
            src = _check_anchor(f"valuation.sources[{j}]",
                                rs.get("section", ""), rs.get("quote", ""))
            if src is not None:
                v_sources.append(src)
        if raw_srcs and not v_sources:
            problems.append("valuation: no valuation source survived the anchor check")

    if problems:
        raise LLMFindingsError(problems)

    result = S1Findings(
        company=filing.ref.company,
        accession=acc,
        findings=findings,
        valuation=ValuationRange(low=low, mid=mid, high=high,
                                 method=method, sources=v_sources),
        sections_present=[k for k, v in filing.sections.items() if v.strip()],
        sections_missing=filing.missing_sections(),
        synthesis="llm",
    )
    assert result.unsourced() == [], "gate bug: unsourced finding passed validation"
    return result


def to_json(findings: S1Findings) -> str:
    """Serialize findings, Decimals rendered as strings (never float in JSON)."""

    def _default(o):
        if isinstance(o, Decimal):
            return str(o)
        if isinstance(o, Enum):
            return o.value
        raise TypeError(type(o))

    return json.dumps(asdict(findings), indent=2, default=_default)
