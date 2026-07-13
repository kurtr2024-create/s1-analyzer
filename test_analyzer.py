"""
test_analyzer.py -- foundation verification for the S-1 Analyzer.

Run:  ./venv/bin/python3 test_analyzer.py
Exit 0 = all required checks pass.

Two layers:
  1. OFFLINE fixture (always runs, no network): proves extract -> source ->
     report end to end and enforces the provenance gate. This is the real gate.
  2. LIVE EDGAR smoke test (best-effort): pulls a real S-1 if edgartools +
     network are available; SKIPS cleanly otherwise (never fails the suite on
     a sandbox with no network).
"""

from __future__ import annotations

import sys
from pathlib import Path

import filings as flg
import analyzer as az
import report as rpt

HERE = Path(__file__).resolve().parent

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


print("== Layer 1: offline fixture (required) ==")
text = (HERE / "fixtures" / "synthetic_s1.txt").read_text()
filing = flg.from_text(text, company="Northwind Robotics (SYNTHETIC)",
                       accession="0000000000-00-000000",
                       filing_date="2026-01-01")

check("sections extracted", len(filing.sections) >= 5,
      f"got {list(filing.sections)}")
check("risk_factors section non-empty",
      bool(filing.section("risk_factors").strip()))
check("use_of_proceeds section non-empty",
      bool(filing.section("use_of_proceeds").strip()))

findings = az.extract_findings(filing)
check("findings surfaced from fixture", len(findings.findings) > 0,
      f"got {len(findings.findings)}")

# Known red-flag terms seeded in the fixture must be caught, each sourced.
hit_terms = {f.source.note for f in findings.findings}
for expected in ("going concern", "net losses", "dual-class", "related party",
                 "customer concentration"):
    check(f"caught term '{expected}'", expected in hit_terms)

check("PROVENANCE GATE: no unsourced findings",
      findings.unsourced() == [],
      f"{len(findings.unsourced())} unsourced")
check("every source points to a real section",
      all(f.source.section in filing.sections for f in findings.findings))

# JSON serialization must not choke on Decimal/Enum.
js = az.to_json(findings)
check("findings serialize to JSON", '"schema_version"' in js)

# Report renders and writes, and reports a PASS provenance line.
md = rpt.render(findings)
check("report renders provenance PASS",
      "PASS: all" in md and "missing a source" not in md)
out_path = rpt.write(findings)
check("report file written", out_path.exists())

print()
print("== Layer 1.5: LLM-findings provenance gate (required, offline) ==")

# A quote pulled verbatim from the fixture's risk_factors section, so the
# valid-payload check is real, not self-referential.
_rf = filing.section("risk_factors")
_anchor = " ".join(_rf.split())[60:140]  # 80 normalized chars mid-section

valid_payload = {
    "findings": [{
        "kind": "risk", "severity": "high",
        "text": "Test claim anchored to the risk factors section.",
        "section": "risk_factors", "quote": _anchor,
    }],
    "valuation": {
        "low": "1000000000", "mid": "1250000000", "high": "1500000000",
        "method": "test: peer median P/S x fixture revenue",
        "sources": [{"section": "risk_factors", "quote": _anchor}],
    },
}
try:
    llm = az.load_llm_findings(filing, valid_payload)
    check("valid LLM payload passes the gate", llm.synthesis == "llm"
          and len(llm.findings) == 1 and llm.valuation.mid is not None)
    check("LLM report renders provenance PASS",
          "PASS: all" in rpt.render(llm) and "quote-anchored" in rpt.render(llm))
except az.LLMFindingsError as e:
    check("valid LLM payload passes the gate", False, str(e))


def rejects(name: str, payload: dict) -> None:
    try:
        az.load_llm_findings(filing, payload)
        check(name, False, "gate accepted a bad payload")
    except az.LLMFindingsError:
        check(name, True)


rejects("gate rejects fabricated quote", {"findings": [{
    "kind": "risk", "severity": "high", "text": "x",
    "section": "risk_factors",
    "quote": "this sentence does not appear anywhere in the filing at all",
}]})
rejects("gate rejects unknown section", {"findings": [{
    "kind": "risk", "severity": "high", "text": "x",
    "section": "nonexistent_section", "quote": _anchor,
}]})
rejects("gate rejects short anchor", {"findings": [{
    "kind": "risk", "severity": "high", "text": "x",
    "section": "risk_factors", "quote": "the",
}]})
rejects("gate rejects bad enum", {"findings": [{
    "kind": "opinion", "severity": "high", "text": "x",
    "section": "risk_factors", "quote": _anchor,
}]})
rejects("gate rejects unsourced valuation", {
    "findings": [{"kind": "risk", "severity": "high", "text": "x",
                  "section": "risk_factors", "quote": _anchor}],
    "valuation": {"low": "1", "mid": "2", "high": "3",
                  "method": "made up", "sources": []},
})
rejects("gate rejects empty payload", {"findings": []})

print()
print("== Layer 2: live EDGAR smoke test (best-effort, skippable) ==")
try:
    flg.set_sec_identity()  # raises if SEC_IDENTITY unset
    live = flg.fetch_latest_s1("RBLX")  # a company with an S-1 on file
    ok = len(live.sections) > 0 and bool(live.ref.accession)
    check("live S-1 fetched + parsed", ok,
          f"sections={list(live.sections)} acc={live.ref.accession}")
except Exception as e:  # noqa: BLE001 -- network/deps/identity all skippable
    print(f"  SKIP  live EDGAR fetch ({type(e).__name__}: {e})")

print()
print(f"Required checks: {passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
