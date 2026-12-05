# Nifty Analyst

A personal analysis dashboard for intraday Nifty option buying. It reads the
Zerodha Kite Connect feed for the **Nifty future** and the **Nifty option chain**,
runs S&R Power Channel, TPO and volume profile, and shows signals with a full
risk plan. **It never places orders.** You place them yourself in the Kite app.

![demo](docs/dashboard-demo.png)

## Sections (top to bottom)

1. **Option chain**: ATM ±10 strikes of the nearest weekly expiry. Shows OI, OI change (vs the previous day's close), volume, IV, delta, change and LTP, plus PCR and max pain in the header.
2. **Nifty future**: candles (1/3/5/15 min) with the S&R channel, own zones, POC/VAH/VAL and signal markers.
3. **S&R Power Channel**: two versions side by side:
   * **ChartPrime copy**: rebuilt from the published description of *Support and Resistance Power Channel [ChartPrime]*. The Pine source wasn't available, so two details are assumptions: zone thickness = `CP_ZONE_ATR_MULT` × ATR(200), and buy/sell power counts bullish/bearish candles across the whole `CP_LENGTH` window. Paste the Pine source in and these can be matched exactly.
   * **Own version**: zones from clustered swing pivots, scored by touches, volume and recency. Buy/sell power is the share of volume that defended or broke each zone.
4. **TPO**: 30-minute letter profile, TPO POC, value area, initial balance, single prints.
5. **POC & key levels**: today's volume profile, today's TPO and the previous day's levels.
6. **Volume profile**: session histogram built tick by tick from traded volume.
7. **Signals & risk**: checked on each closed bar from 09:30 to 14:45. A signal fires on a rejection of a cluster of levels, or a high-volume breakout, and is scored on confluence, volume, POC side and S&R power. Each one gets:
   * future entry, stop, T1 and T2
   * the suggested ATM/ITM strike, with estimated premium at stop and targets (delta + gamma + theta)
   * lots sized to your capital and risk %, ₹ risk and reward, R:R
   * warnings: wide spread, expiry day, rich IV

## Setup

```bash
cd nifty-analyst
pip install -r requirements.txt
cp .env.example .env          # edit it
python -m analyst             # open http://127.0.0.1:8000
```

* **Demo mode** (`MODE=demo`, the default) runs a synthetic market at `DEMO_SPEED`× speed, so you can try everything without API keys.
* **Live mode**:
  1. Create an app at <https://developers.kite.trade> (the Kite Connect plan includes market data). Set its redirect URL to `http://127.0.0.1:8000/kite/callback`.
  2. Put `KITE_API_KEY` and `KITE_API_SECRET` in `.env` and set `MODE=live`.
  3. Start the app and click **Login to Kite**. Kite tokens expire around 06:00 each day, so you log in once each morning; the token is cached in `data/session.json`.

Live mode also records the future's 1-minute candles to `data/candles/` each day, so you build up your own history for testing.

## Accuracy test

```bash
python -m analyst.backtest --source kite --days 45   # needs today's login
python -m analyst.backtest --source csv              # your recorded candles
python -m analyst.backtest --source demo             # synthetic, smoke test only
```

This writes `data/accuracy_report.md`. It compares:
* **Zone reaction**: when price enters a zone, does it move 1 ATR away before closing 0.25 ATR through the far side? Hold rates for the ChartPrime copy, my version, and a round-number baseline. A version only adds value if it clearly beats the baseline.
* **Signals in R**: each indicator's own signals, and the full engine's signals, traded on the future.

Use it to tune `CP_LENGTH`, `CP_ZONE_ATR_MULT`, `TIMEFRAME_MIN` and `SIGNAL_MIN_SCORE` on real data before you trust any signal.

## Notes

* Signals are decision support, not advice. Results ignore costs, slippage and changes in IV.
* Option Greeks use Black-Scholes on the spot index, with `RISK_FREE_RATE`.
* Lot size and expiries come from Kite's instruments file each day, so contract changes are picked up automatically.
* `pytest` runs the unit tests.
