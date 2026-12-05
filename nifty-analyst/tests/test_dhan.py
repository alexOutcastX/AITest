import struct
from datetime import date, datetime, timezone

from analyst.brokers.dhan import dhan_time, parse_packets, universe_from_master
from analyst.config import IST


def full_packet(sid, ltp, vol, oi, bid, ask, ltt):
    body = struct.pack("<fHIfIIIIIIffff", ltp, 75, ltt, ltp, vol, 1000, 2000, oi, oi + 5, oi - 5,
                       ltp - 10, 0.0, ltp + 5, ltp - 15)
    depth = struct.pack("<IIHHff", 650, 1300, 3, 4, bid, ask) + b"\0" * 80
    pkt = body + depth
    return struct.pack("<BHBI", 8, 8 + len(pkt), 2, sid) + pkt


def test_full_packet_layout_matches_sdk():
    raw = full_packet(58875, 24480.5, 123456, 9_870_000, 24480.0, 24481.0, 1796380200)
    assert len(raw) == 162  # SDK unpacks data[0:162]
    (p,) = parse_packets(raw)
    assert p["code"] == 8 and p["sid"] == 58875 and p["seg"] == 2
    assert abs(p["ltp"] - 24480.5) < 0.01 and p["volume"] == 123456 and p["oi"] == 9_870_000
    assert p["bid"] == 24480.0 and p["ask"] == 24481.0


def test_ticker_prevclose_and_concatenated_packets():
    tick = struct.pack("<BHBIfI", 2, 16, 0, 13, 24370.25, 1796380200)
    prev = struct.pack("<BHBIfI", 6, 16, 2, 35180, 101.5, 4_500_000)
    oi = struct.pack("<BHBII", 5, 12, 2, 35180, 4_600_000)
    ps = parse_packets(tick + prev + oi)
    assert [p["code"] for p in ps] == [2, 6, 5]
    assert ps[0]["sid"] == 13 and abs(ps[0]["ltp"] - 24370.25) < 0.01
    assert abs(ps[1]["prev_close"] - 101.5) < 0.01 and ps[1]["prev_oi"] == 4_500_000
    assert ps[2]["oi"] == 4_600_000


def test_disconnect_packet():
    (p,) = parse_packets(struct.pack("<BHBIH", 50, 10, 0, 0, 807))
    assert p["code"] == 50 and p["reason"] == 807


def test_dhan_time_handles_both_epoch_styles():
    real = datetime(2026, 12, 4, 10, 30, tzinfo=IST)
    true_epoch = int(real.timestamp())
    ist_as_utc = int(real.replace(tzinfo=timezone.utc).timestamp())
    assert dhan_time(true_epoch) == real
    assert dhan_time(ist_as_utc) == real


def row(sid, inst, sym, exp, strike="-0.01000", opt="XX", custom=""):
    return {"SEM_EXM_EXCH_ID": "NSE", "SEM_SEGMENT": "D", "SEM_SMST_SECURITY_ID": str(sid),
            "SEM_INSTRUMENT_NAME": inst, "SEM_TRADING_SYMBOL": sym, "SEM_LOT_UNITS": "65.0",
            "SEM_CUSTOM_SYMBOL": custom, "SEM_EXPIRY_DATE": f"{exp} 14:30:00", "SEM_STRIKE_PRICE": strike,
            "SEM_OPTION_TYPE": opt}


def test_universe_from_scrip_master_rows():
    rows = [row(54749, "FUTIDX", "NIFTY-Jan2027-FUT", "2027-01-25"),
            row(58875, "FUTIDX", "NIFTY-Dec2026-FUT", "2026-12-29"),
            row(1, "OPTIDX", "NIFTY-Dec2026-24400-CE", "2026-12-08", "24400.0", "CE", "NIFTY 08 DEC 24400 CALL"),
            row(2, "OPTIDX", "NIFTY-Dec2026-24400-PE", "2026-12-08", "24400.0", "PE", "NIFTY 08 DEC 24400 PUT"),
            row(3, "OPTIDX", "NIFTY-Dec2026-24400-CE", "2026-12-15", "24400.0", "CE")]
    u = universe_from_master(rows, today=date(2026, 12, 5))
    assert u.fut.token == 58875 and u.lot_size == 65
    assert u.opt_expiry == date(2026, 12, 8) and len(u.options) == 2
    assert u.option(24400.0, "PE").token == 2
