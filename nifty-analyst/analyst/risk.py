"""Turn a futures signal into an option-buying plan with position size and P&L scenarios."""
from __future__ import annotations

import math

from .indicators.greeks import Greeks, project_premium


def build_plan(sig, chain: list[dict], spot: float, fut: float, lot_size: int, capital: float,
               risk_pct: float, hold_minutes: int, dte: float, step: int = 50) -> dict:
    kind = sig.option_type
    atm = round(spot / step) * step
    cands = [atm, atm - step] if kind == "CE" else [atm, atm + step]
    best = None
    for strike in cands:
        row = next((r for r in chain if r["strike"] == strike), None)
        leg = row and row.get(kind)
        if not leg or not leg.get("ltp") or not leg.get("delta"):
            continue
        if best is None or abs(abs(leg["delta"]) - 0.55) < abs(abs(best[1]["delta"]) - 0.55):
            best = (strike, leg)
    if best is None:
        return {"error": "No option quote available for ATM/ITM strikes"}
    strike, leg = best
    g = Greeks(leg["iv"], leg["delta"], leg["gamma"], leg["theta"], leg["vega"])
    entry_prem = leg.get("ask") or leg["ltp"]

    # option delta is vs spot; a futures move maps ~1:1 to a spot move
    def at(level: float) -> float:
        return round(project_premium(entry_prem, g, level - sig.entry, hold_minutes), 2)

    sl_p, t1_p, t2_p = at(sig.stop), at(sig.t1), at(sig.t2)
    loss_unit = max(0.05, entry_prem - sl_p)
    risk_amt = capital * risk_pct / 100
    lots_by_risk = math.floor(risk_amt / (loss_unit * lot_size))
    lots_by_cap = math.floor(capital / (entry_prem * lot_size))
    lots = max(0, min(lots_by_risk, lots_by_cap))
    qty = lots * lot_size

    warnings = []
    spread = (leg.get("ask") or 0) - (leg.get("bid") or 0)
    if leg.get("ask") and leg.get("bid") and spread / entry_prem > 0.01:
        warnings.append(f"Wide spread: {spread:.2f} ({100 * spread / entry_prem:.1f}%)")
    if dte < 1:
        warnings.append("Expiry day: fast theta and gamma, tighten the stop")
    ivs = sorted(r[kind]["iv"] for r in chain if r.get(kind) and r[kind].get("iv"))
    if ivs and g.iv > ivs[len(ivs) // 2] * 1.15:
        warnings.append(f"IV {100 * g.iv:.1f}% is rich vs chain median {100 * ivs[len(ivs) // 2]:.1f}%")
    if lots == 0:
        warnings.append(f"Risk budget ₹{risk_amt:,.0f} is below one lot's risk "
                        f"(₹{loss_unit * lot_size:,.0f}); skip or widen risk")
    rr1 = (t1_p - entry_prem) / loss_unit
    return {
        "symbol": leg.get("symbol"), "strike": strike, "type": kind,
        "entry_premium": round(entry_prem, 2), "delta": round(g.delta, 2), "iv": round(100 * g.iv, 1),
        "theta_day": round(g.theta, 2),
        "sl_premium": sl_p, "t1_premium": t1_p, "t2_premium": t2_p,
        "fut_entry": sig.entry, "fut_stop": sig.stop, "fut_t1": sig.t1, "fut_t2": sig.t2,
        "lot_size": lot_size, "lots": lots, "qty": qty,
        "capital_needed": round(qty * entry_prem, 0),
        "risk_rs": round(qty * loss_unit, 0), "reward_t1_rs": round(qty * (t1_p - entry_prem), 0),
        "reward_t2_rs": round(qty * (t2_p - entry_prem), 0),
        "rr_t1": round(rr1, 2), "rr_t2": round((t2_p - entry_prem) / loss_unit, 2),
        "risk_budget": round(risk_amt, 0), "hold_minutes": hold_minutes,
        "warnings": warnings,
    }
