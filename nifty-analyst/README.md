# Nifty Analyst

A personal, phone-first analysis app for intraday Nifty option buying. It reads
**Zerodha (Kite Connect)** or **Dhan (DhanHQ v2)** market data for the **Nifty future**
and the **Nifty option chain**,
runs S&R Power Channel, TPO and volume profile, and shows signals with a full
risk plan. **It never places orders.** You place them yourself in the Kite app.

<img src="docs/phone-chain.png" width="300" alt="Option chain on a phone"> <img src="docs/phone-full.png" width="120" alt="Whole app on a phone">

## How it runs on your phone

Your phone can't hold the Kite connection itself, so a small Python server
does that, and the phone opens it like an app (add it to the home screen).
The server needs to run during market hours on one of these:

| Option | Works on mobile data? | Setup |
|---|---|---|
| **A. Your PC or laptop at home** | Only on the same Wi-Fi | Easiest. The PC must stay on 09:00–15:30. |
| **B. Cloud server**, e.g. **Oracle Cloud Always Free** (₹0) | Yes, anywhere | Free DuckDNS domain + one setup script. Best for real use: **[step-by-step guide](deploy/oracle/README.md)** |

Either way, set `ACCESS_PIN` in `.env`. The app refuses to open to the network
without it, and asks for the PIN once per phone (remembered for 90 days).

**A. Home PC**
```bash
python -m analyst --host 0.0.0.0        # then open http://<PC's Wi-Fi IP>:8000 on the phone
```
Set the Kite redirect URL to `http://<PC's Wi-Fi IP>:8000/kite/callback`.
Find the IP with `ipconfig` (Windows) or `ip addr` / `ifconfig` (Mac/Linux).

**B. Oracle Cloud (free)**: follow [deploy/oracle/README.md](deploy/oracle/README.md).
`deploy/oracle/setup.sh` installs the app as a service behind Caddy (automatic HTTPS)
on an Ubuntu VM. The same script works on any Ubuntu server.

**Install on the phone**: open the address in Chrome (Android) or Safari (iPhone),
then choose *Add to Home screen*. When a new signal fires while the app is open,
the phone vibrates (Android), beeps and shows a banner. Tap the screen once after
opening to allow the sound.

**Each morning**: open the app and tap **Login to Kite**. This works from the phone,
because the login redirects back to your server.


## Brokers: Zerodha or Dhan

Tap the broker button at the top right to switch between **Demo**, **Zerodha** and
**Dhan**. The choice is remembered. Both brokers need their paid market-data plan
for the live feed.

| | Zerodha (Kite Connect) | Dhan (DhanHQ v2) |
|---|---|---|
| `.env` | `KITE_API_KEY`, `KITE_API_SECRET` | `DHAN_CLIENT_ID`, plus either `DHAN_API_KEY` + `DHAN_API_SECRET`, or a token |
| Daily login | **Login to Kite** button | **Login to Dhan** button (API key), or **Paste access token** (generated on web.dhan.co, valid 24 h) |
| Redirect URL to register | `<app address>/kite/callback` | `<app address>/dhan/callback` (API key login only) |
| Previous-day OI for ΔOI | fetched per strike at startup | sent in Dhan's feed |

The Dhan connection follows Dhan's official Python SDK (v2.3): the binary feed on
`wss://api-feed.dhan.co`, `/v2/charts/intraday` and the scrip master CSV. It is
tested against a simulated Dhan server, not yet against a live Dhan account.

## Sections (top to bottom, with quick-jump buttons at the top)

1. **Option chain**: ATM ±5/±10 strikes of the nearest weekly expiry. The CE and PE LTPs sit either side of the strike, with one switchable column per side (OI, OI change vs yesterday, volume, IV or delta). Tap a strike to see bid/ask, OI, IV and the Greeks. PCR and max pain are in the header.
2. **Nifty future**: candles (1/3/5/15 min, touch for OHLC) with the S&R channel, own zones, POC/VAH/VAL and signal markers.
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
python -m analyst             # this computer only: http://127.0.0.1:8000
python -m analyst --host 0.0.0.0   # reachable from your phone (needs ACCESS_PIN)
```

* **Demo** (the default) runs a synthetic market at `DEMO_SPEED`× speed, so you can try everything without API keys.
* **Zerodha**: create an app at <https://developers.kite.trade> (the Kite Connect plan includes market data), put the key and secret in `.env`, pick Zerodha in the app and tap **Login to Kite**.
* **Dhan**: put `DHAN_CLIENT_ID` in `.env` (plus the API key and secret if you want the login button), pick Dhan in the app, then log in or paste a token.

Tokens are cached in `data/session_<broker>.json` until they expire. A live broker also records the future's 1-minute candles to `data/candles/` each day, so you build up your own history for testing.

## Accuracy test

```bash
python -m analyst.backtest --source kite --days 45   # needs today's Zerodha login
python -m analyst.backtest --source dhan --days 30   # needs today's Dhan login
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
