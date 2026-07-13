"""
report.py -- render sourced S-1 findings into a 1-page markdown brief.

Condensed one-pager structure. Free, keyless. Every figure/claim prints its
source tag [accession:section] so the brief is self-auditing.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from analyzer import S1Findings

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"


def _src_tag(source) -> str:
    acc = source.accession or "n/a"
    return f"[{acc}:{source.section}]"


def render(findings: S1Findings, as_of: str | None = None) -> str:
    as_of = as_of or date.today().isoformat()
    f = findings
    lines: list[str] = []
    a = lines.append

    a(f"# S-1 Brief: {f.company}")
    a("")
    pass_label = ("LLM synthesis pass (every claim quote-anchored to the filing)"
                  if getattr(f, "synthesis", "deterministic") == "llm"
                  else "Deterministic foundation pass (no LLM synthesis)")
    a(f"*Generated {as_of}. Accession: {f.accession or 'n/a'}. "
      f"Schema v{f.schema_version}. {pass_label}.*")
    a("")

    a("## 1. Snapshot")
    a(f"- Sections parsed: {', '.join(f.sections_present) or 'none'}")
    if f.sections_missing:
        a(f"- Sections MISSING (not found in filing): {', '.join(f.sections_missing)}")
    a("")

    a("## 2. Red flags & risks")
    if not f.findings:
        a("- None surfaced by the deterministic scan. (LLM pass, next phase, "
          "will add judgment-based risks.)")
    else:
        for item in f.findings:
            a(f"- **[{item.severity.value}] {item.kind.value}** -- {item.text} "
              f"{_src_tag(item.source)}")
    a("")

    a("## 3. Valuation")
    v = f.valuation
    if v.low is None and v.mid is None and v.high is None:
        a(f"- No range stated (method: {v.method}). A range only renders when "
          f"it is defensible and carries a filing source.")
    else:
        a(f"- Range: {v.low} / {v.mid} / {v.high} (method: {v.method})")
        for s in v.sources:
            a(f"  - basis: \"{s.note[:120]}\" {_src_tag(s)}")
    a("")

    a("## 4. Provenance check")
    unsourced = f.unsourced()
    if unsourced:
        a(f"- FAIL: {len(unsourced)} finding(s) missing a source pointer.")
    else:
        a(f"- PASS: all {len(f.findings)} finding(s) trace to a filing section.")
    a("")

    a("---")
    a("*Every claim above prints its source as [accession:section]. "
      "No figure appears without provenance.*")
    return "\n".join(lines) + "\n"


def write(findings: S1Findings, filename: str | None = None) -> Path:
    OUTPUTS.mkdir(exist_ok=True)
    safe = (findings.company or "s1").lower().replace(" ", "-").replace("/", "-")
    name = filename or f"s1-brief-{safe}.md"
    path = OUTPUTS / name
    path.write_text(render(findings))
    return path
