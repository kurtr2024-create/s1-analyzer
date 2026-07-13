"""
run.py -- CLI pipeline for the S-1 Analyzer's LLM synthesis flow.

The analyst is an LLM session driving this CLI (e.g. Claude Code):
no API key, runs on the Max plan. The flow keeps the model OUTSIDE the trust
boundary -- its JSON must pass analyzer.load_llm_findings() (verbatim quote
anchors, enum checks, valuation sourcing) before anything renders.

Subcommands:
  dump <ticker>            Fetch latest S-1 from EDGAR, slice sections, write
                           outputs/sections-<company>.json for the analyst.
  dump --fixture           Same, from the offline synthetic fixture.
  comps [T1 T2 ...]        Print peer multiples + medians (yfinance, keyless).
                           Defaults to config comps_universe.
  brief --dump F --findings F [--merge-deterministic]
                           Validate the analyst's findings JSON against the
                           dumped filing (hard gate) and render the brief.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import analyzer as az
import filings as flg
import report as rpt

HERE = Path(__file__).resolve().parent
OUTPUTS = HERE / "outputs"


def _slug(name: str) -> str:
    return (name or "s1").lower().replace(" ", "-").replace("/", "-")


def _filing_from_dump(d: dict) -> flg.S1Filing:
    ref = flg.FilingRef(**{k: v for k, v in d["ref"].items()
                           if k != "schema_version"})
    return flg.S1Filing(ref=ref, sections=d["sections"])


def cmd_dump(args) -> int:
    if args.fixture:
        text = (HERE / "fixtures" / "synthetic_s1.txt").read_text()
        filing = flg.from_text(text, company="Northwind Robotics (SYNTHETIC)",
                               accession="0000000000-00-000000",
                               filing_date="2026-01-01")
    else:
        filing = flg.fetch_latest_s1(args.ticker)

    OUTPUTS.mkdir(exist_ok=True)
    out = OUTPUTS / f"sections-{_slug(filing.ref.company)}.json"
    out.write_text(json.dumps({
        "ref": {
            "company": filing.ref.company, "cik": filing.ref.cik,
            "accession": filing.ref.accession, "form": filing.ref.form,
            "filing_date": filing.ref.filing_date,
            "source_url": filing.ref.source_url,
        },
        "sections": filing.sections,
        "schema_version": flg.SCHEMA_VERSION,
    }, indent=2))
    sizes = {k: len(v) for k, v in filing.sections.items()}
    print(f"WROTE {out}")
    print(f"company={filing.ref.company!r} accession={filing.ref.accession}")
    print(f"sections (chars): {json.dumps(sizes)}")
    missing = filing.missing_sections()
    if missing:
        print(f"MISSING sections: {missing}")
    return 0


def cmd_comps(args) -> int:
    import market_data as md

    tickers = args.tickers or json.loads(
        (HERE / "config.json").read_text())["comps_universe"]
    rows = md.fetch_multiples(tickers)
    for r in rows:
        print(f"{r.ticker:6s} {r.metric:16s} "
              f"{r.value if r.value is not None else 'n/a'}")
    for metric in ("trailing_pe", "price_to_sales"):
        print(f"MEDIAN {metric}: {md.median_multiple(rows, metric)}")
    return 0


def cmd_brief(args) -> int:
    cfg = json.loads((HERE / "config.json").read_text())
    if not cfg.get("llm_synthesis", False):
        print("BLOCKED: config llm_synthesis=false. The LLM pass is gated off "
              "(SPEC stop-line). Flip it only once the gate is verified.")
        return 2

    filing = _filing_from_dump(json.loads(Path(args.dump).read_text()))
    payload = json.loads(Path(args.findings).read_text())
    try:
        findings = az.load_llm_findings(filing, payload)
    except az.LLMFindingsError as e:
        print("PROVENANCE GATE: FAIL")
        print(str(e))
        return 1

    if args.merge_deterministic:
        seen = {(f.source.section, f.source.note) for f in findings.findings}
        for f in az.extract_findings(filing).findings:
            if (f.source.section, f.source.note) not in seen:
                findings.findings.append(f)

    path = rpt.write(findings)
    print("PROVENANCE GATE: PASS "
          f"({len(findings.findings)} findings, all quote-anchored)")
    print(f"WROTE {path}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("dump", help="fetch + slice an S-1 for the analyst")
    d.add_argument("ticker", nargs="?", default=None)
    d.add_argument("--fixture", action="store_true")
    d.set_defaults(fn=cmd_dump)

    c = sub.add_parser("comps", help="peer multiples + medians")
    c.add_argument("tickers", nargs="*")
    c.set_defaults(fn=cmd_comps)

    b = sub.add_parser("brief", help="validate findings JSON + render brief")
    b.add_argument("--dump", required=True)
    b.add_argument("--findings", required=True)
    b.add_argument("--merge-deterministic", action="store_true")
    b.set_defaults(fn=cmd_brief)

    args = p.parse_args()
    if args.cmd == "dump" and not args.fixture and not args.ticker:
        p.error("dump needs a ticker or --fixture")
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
