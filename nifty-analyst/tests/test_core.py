from datetime import datetime, timedelta

import pytest

from analyst.candles import Candle, CandleBuilder, resample
from analyst.config import IST, Settings
from analyst.indicators.greeks import bs_price, greeks, implied_vol
from analyst.indicators.sr_power import cp_channel, cp_series, own_zones
from analyst.indicators.tpo import build_tpo
from analyst.indicators.volume_profile import VolumeProfile, value_area
from analyst.risk import build_plan
from analyst.signals import Signal

T0 = datetime(2026, 12, 4, 9, 15, tzinfo=IST)


def bars(prices, start=T0, step=1, vol=100):
    out = []
    for i, p in enumerate(prices):
        o, c = p
        out.append(Candle(start + timedelta(minutes=i * step), o, max(o, c) + 1, min(o, c) - 1, c, vol))
    return out


def test_builder_volume_deltas_and_bars():
    b = CandleBuilder()
    b.on_tick(T0, 100, 1000)
    dv, new = b.on_tick(T0 + timedelta(seconds=20), 102, 1300)
    assert dv == 300 and not new
    dv, new = b.on_tick(T0 + timedelta(seconds=70), 101, 1350)
    assert dv == 50 and new
    assert len(b.candles) == 2 and b.candles[0].high == 102 and b.candles[0].volume == 300


def test_resample_aligns_to_session_open():
    cs = bars([(100 + i, 101 + i) for i in range(10)])
    r = resample(cs, 5)
    assert len(r) == 2 and r[0].ts == T0 and r[1].ts == T0 + timedelta(minutes=5)
    assert r[0].open == 100 and r[0].close == 105 and r[0].volume == 500


def test_value_area_contains_70pct_and_poc():
    prices = [100, 105, 110, 115, 120, 125, 130]
    counts = [1, 2, 5, 10, 4, 2, 1]
    poc, vah, val = value_area(prices, counts)
    assert poc == 115
    inside = sum(c for p, c in zip(prices, counts) if val <= p <= vah)
    assert inside >= 0.7 * sum(counts)


def test_volume_profile_spreads_candle_volume():
    vp = VolumeProfile(5)
    vp.add_candle(Candle(T0, 100, 110, 100, 105, 300))
    assert sum(vp.vol.values()) == pytest.approx(300)
    assert set(vp.vol) == {100, 105, 110}


def test_tpo_letters_and_ib():
    cs = bars([(100, 102)] * 30 + [(110, 112)] * 30, vol=10)
    t = build_tpo(cs, 5)
    letters = "".join(s for _, s in t.rows)
    assert "A" in letters and "B" in letters
    assert t.ib_high == 113 and t.ib_low == 99


@pytest.mark.parametrize("kind", ["CE", "PE"])
def test_iv_roundtrip_and_delta_sign(kind):
    S, K, T, r = 24400, 24500, 5 / 365, 0.065
    p = bs_price(S, K, T, r, 0.13, kind)
    iv = implied_vol(p, S, K, T, r, kind)
    assert iv == pytest.approx(0.13, abs=1e-4)
    g = greeks(S, K, T, r, iv, kind)
    assert (g.delta > 0) == (kind == "CE") and g.gamma > 0 and g.theta < 0


def test_cp_channel_zones_and_power():
    up = [(100 + i, 101 + i) for i in range(80)]
    dn = [(180 - i, 179 - i) for i in range(60)]
    cs = bars(up + dn)
    ch = cp_channel(cs, length=130)
    assert ch.res_bot < ch.res_top and ch.sup_bot < ch.sup_top < ch.res_bot
    assert ch.mid == pytest.approx((ch.highest + ch.lowest) / 2)
    assert ch.buy_power + ch.sell_power <= 130


def test_cp_series_uses_only_past_bars():
    cs = bars([(100 + (i % 20), 101 + (i % 20)) for i in range(200)])
    a = cp_series(cs, 50)
    b = cp_series(cs[:150], 50)
    assert a[149].res_top == b[149].res_top and a[149].signal == b[149].signal


def test_own_zones_find_repeated_levels():
    seq = []
    for _ in range(12):  # oscillate between ~100 and ~140
        seq += [(100 + 4 * i, 104 + 4 * i) for i in range(10)] + [(140 - 4 * i, 136 - 4 * i) for i in range(10)]
    res = own_zones(bars(seq, step=5))
    assert res.zones
    assert any(z.bot <= 101 <= z.top + 2 for z in res.zones)
    assert any(z.bot - 2 <= 141 <= z.top + 2 for z in res.zones)
    assert max(z.strength for z in res.zones) == 100


def test_risk_plan_sizes_to_budget():
    S, T, r = 24400, 4 / 365, 0.065
    chain = []
    for k in (24350, 24400, 24450):
        row = {"strike": k}
        for kind in ("CE", "PE"):
            p = bs_price(S, k, T, r, 0.12, kind)
            g = greeks(S, k, T, r, 0.12, kind)
            row[kind] = {"symbol": f"N{k}{kind}", "ltp": p, "bid": p - 0.1, "ask": p + 0.1, **g.__dict__}
        chain.append(row)
    sig = Signal(T0, "LONG", "Support rejection", 80, 24420, 24390, 24480, 24530)
    plan = build_plan(sig, chain, S, 24420, 65, capital=200000, risk_pct=1, hold_minutes=30, dte=4)
    assert plan["type"] == "CE" and plan["strike"] in (24350, 24400)
    assert plan["risk_rs"] <= 2000
    assert plan["t1_premium"] > plan["entry_premium"] > plan["sl_premium"]
