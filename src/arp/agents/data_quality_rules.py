"""Deterministische datakwaliteitsregels. Pure functies: geen netwerk, geen schrijfacties, geen LLM.

Overgenomen uit ai-marktdata (tools/data_quality_check.py, branch fix/obligatiebron-isin-match) en
omgezet naar `Finding`-objecten. Regels wijzigen alleen met een regressietest.
"""
from __future__ import annotations

from collections import defaultdict
from typing import Any

from ..models import Finding


def check_bonds(credit: dict, cfg: dict) -> tuple[list[Finding], int]:
    out: list[Finding] = []
    by_source: dict[str, list[dict]] = defaultdict(list)
    verified = 0
    for b in credit.get("bonds", []):
        bid, d = b.get("id"), b.get("direct") or {}
        if not d:
            continue
        exp_isin, got_isin = b.get("isin"), d.get("isin")
        src_key = d.get("isin") or d.get("tradingview_symbol")
        if src_key:
            by_source[src_key].append(b)
        if exp_isin and got_isin and got_isin != exp_isin and got_isin not in (b.get("accepted_isins") or []):
            out.append(Finding(
                "BOND-ISIN-MISMATCH", "blocker", "obligaties", bid, "bronrij hoort bij een andere obligatie",
                {"verwacht_isin": exp_isin, "ontvangen_isin": got_isin,
                 "ontvangen_emittent": d.get("issuer_name"), "ontvangen_valuta": d.get("currency")},
                "Geen uitspraken over yield of spread; herstel de bronkoppeling."))
            continue
        if not exp_isin:
            out.append(Finding("BOND-NO-ISIN", "warning", "obligaties", bid, "identiteit niet te verifiëren",
                               {"isin": None}, "ISIN toevoegen aan het universum."))
        else:
            verified += 1
        ccy = b.get("currency")
        limits = cfg["bonds"].get(ccy, {})
        y, spread = d.get("market_yield_pct"), b.get("approx_treasury_spread_bp")
        if y is not None and limits:
            lo, hi = limits.get("min_yield_pct"), limits.get("max_yield_pct")
            if (lo is not None and y < lo) or (hi is not None and y > hi):
                out.append(Finding("BOND-IMPLAUSIBLE-YIELD", "blocker", "obligaties", bid,
                                   "onrealistisch rendement voor deze valuta",
                                   {"yield_pct": y, "valuta": ccy, "grens": [lo, hi]},
                                   "Niet gebruiken voor wideners of tighteners."))
        if spread is not None and limits:
            lo, hi = limits.get("min_spread_bp"), limits.get("max_spread_bp")
            if (lo is not None and spread < lo) or (hi is not None and spread > hi):
                out.append(Finding("BOND-IMPLAUSIBLE-SPREAD", "blocker", "obligaties", bid,
                                   "onrealistische spread versus Treasury",
                                   {"spread_bp": spread, "grens": [lo, hi]},
                                   "Niet gebruiken voor wideners of tighteners."))
        if y is not None and d.get("price") is None and b.get("yield_quality") == "market":
            out.append(Finding("BOND-YIELD-WITHOUT-PRICE", "warning", "obligaties", bid,
                               "marktyield zonder prijs", {"yield_pct": y, "price": None},
                               "Yield als onbetrouwbaar behandelen tot er een prijs is."))
        if exp_isin and got_isin == exp_isin and d.get("currency") and ccy and d["currency"] != ccy:
            out.append(Finding("BOND-CURRENCY-MISMATCH", "warning", "obligaties", bid, "valuta wijkt af",
                               {"universum": ccy, "bron": d["currency"]}, "Controleer de bronkoppeling."))
    for key, rows in by_source.items():
        ids = {r["id"] for r in rows}
        isins = {r.get("isin") for r in rows}
        if len(ids) >= 2 and len(isins) >= 2:
            out.append(Finding("BOND-DUPLICATE-SOURCE", "blocker", "obligaties", f"{len(ids)} obligaties",
                               "meerdere verschillende obligaties delen dezelfde bronrij",
                               {"bronrij": key, "obligaties": sorted(ids)},
                               "Bronkoppeling is stuk; geen obligatie-uitspraken."))
    return out, verified


def evaluate(report_input: dict, credit: dict, cfg: dict) -> tuple[list[Finding], dict[str, Any]]:
    """Alle regels op één snapshot. Geeft de bevindingen en een samenvatting terug."""
    findings, verified = check_bonds(credit, cfg)
    readiness = report_input.get("readiness") or {}
    ready = readiness.get("status")
    if ready is not None and ready != "ready":
        findings.append(Finding("READINESS", "blocker", "snapshot", "readiness", "snapshot niet ready",
                                readiness, "Niet verder met deze snapshot."))
    bond_blockers = [f for f in findings if f.area == "obligaties" and f.severity == "blocker"]
    section_ok = verified >= cfg.get("min_verified_bonds_for_section", 3) and not bond_blockers
    counts = {s: sum(1 for f in findings if f.severity == s) for s in ("blocker", "warning", "info")}
    return findings, {**counts, "verified_bonds": verified, "bond_section_publishable": section_ok}


def slack_text(snapshot_id: str, run_id: str, summary: dict, findings: list[Finding]) -> str:
    kop = "BLOCKER" if summary["blocker"] else ("let op" if summary["warning"] else "ok")
    lines = [f"Data Quality {kop} | snapshot {snapshot_id} | run {run_id}",
             f"blockers {summary['blocker']}, waarschuwingen {summary['warning']}, "
             f"geverifieerde obligaties {summary['verified_bonds']}",
             f"obligatiesectie publiceerbaar: {'ja' if summary['bond_section_publishable'] else 'nee'}"]
    for f in [x for x in findings if x.severity == "blocker"][:5]:
        lines.append(f"- {f.rule}: {f.item}: {f.issue}")
    return "\n".join(lines)
