import os
import json
import time
import datetime
import requests
import pyotp
from SmartApi import SmartConnect

API_KEY = os.environ["ANGEL_API_KEY"]
CLIENT_ID = os.environ["ANGEL_CLIENT_ID"]
PIN = os.environ["ANGEL_PIN"]
TOTP_SECRET = os.environ["ANGEL_TOTP_SECRET"]
TG_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
TG_CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

STATE_FILE = "crude_bot_state.json"

# Risk-Reward Settings (Crude Oil Futures Points)
SL_PTS = 22.0
TARGET_1_PTS = 48.0
TRAIL_STEP_PTS = 30.0

def ist_now():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def send_tg(msg):
    url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
    try:
        requests.post(url, json={"chat_id": TG_CHAT_ID, "text": msg}, timeout=10)
    except Exception as e:
        print("TG Error:", e)

def load_state():
    today_str = ist_now().strftime("%Y-%m-%d")
    default = {
        "date": today_str,
        "live_sent": False,
        "last_run_ts": 0,
        "active_trade": None,
        "box_high": None,
        "box_low": None,
        "trades_today": 0
    }
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("date") == today_str:
                return data
        except Exception:
            pass
    return default

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def login_angel():
    last_err = None
    for attempt in range(1, 4):
        try:
            obj = SmartConnect(api_key=API_KEY, timeout=25)
            totp = pyotp.TOTP(TOTP_SECRET).now()
            session = obj.generateSession(CLIENT_ID, PIN, totp)
            if session and session.get("status"):
                return obj
            last_err = session
        except Exception as e:
            last_err = e
            print(f"Angel Login attempt {attempt} failed: {e}")
            time.sleep(3)
    raise RuntimeError(f"Angel Login Failed after 3 retries: {last_err}")

def get_scrip_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    r = requests.get(url, timeout=30)
    return r.json()

def get_active_crude_future(scrips):
    today = ist_now().date()
    candidates = []
    for s in scrips:
        if (
            s.get("exch_seg") == "MCX"
            and s.get("name") == "CRUDEOILM"
            and s.get("instrumenttype") == "FUTCOM"
        ):
            exp_str = s.get("expiry", "")
            try:
                exp_dt = datetime.datetime.strptime(exp_str, "%d%b%Y").date()
                if exp_dt >= today:
                    candidates.append((exp_dt, s["symbol"], s["token"]))
            except Exception:
                pass
    if not candidates:
        return None, None
    candidates.sort(key=lambda x: x[0])
    _, sym, tok = candidates[0]
    return sym, tok

def get_candles(obj, token, interval, days_back=4):
    now = ist_now()
    from_dt = (now - datetime.timedelta(days=days_back)).strftime("%Y-%m-%d 09:00")
    to_dt = now.strftime("%Y-%m-%d %H:%M")
    params = {
        "exchange": "MCX",
        "symboltoken": token,
        "interval": interval,
        "fromdate": from_dt,
        "todate": to_dt
    }
    try:
        res = obj.getCandleData(params)
        return res.get("data") or []
    except Exception as e:
        print(f"Candle error {interval}:", e)
        return []

def calc_ema(closes, period):
    if len(closes) < period:
        return closes[-1] if closes else 0.0
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    for price in closes[period:]:
        ema = price * k + ema * (1 - k)
    return ema

def calc_vwap(candles_today):
    cum_pv = 0.0
    cum_vol = 0.0
    for c in candles_today:
        high, low, close, vol = float(c[2]), float(c[3]), float(c[4]), float(c[5])
        typical = (high + low + close) / 3.0
        cum_pv += typical * vol
        cum_vol += vol
    return (cum_pv / cum_vol) if cum_vol > 0 else 0.0

def get_evening_box(candles_today):
    box_candles = []
    for c in candles_today:
        ts_str = str(c[0])
        try:
            # Angel format: 2026-12-28T17:00:00+05:30
            hhmm = ts_str.split("T")[1][:5]
            if "17:00" <= hhmm < "17:45":
                box_candles.append(c)
        except Exception:
            pass
    if len(box_candles) < 3:
        return None, None
    b_high = max(float(x[2]) for x in box_candles)
    b_low = min(float(x[3]) for x in box_candles)
    return b_high, b_low

def main():
    now = ist_now()
    # Skip weekends
    if now.weekday() >= 5:
        return

    mins = now.hour * 60 + now.minute

    # Active Window: 5:30 PM to 10:00 PM IST
    if mins < (17 * 60 + 30) or mins > (22 * 60):
        print("Outside MCX evening window:", now)
        return

    # Wednesday EIA Crude Inventory Data Pause (8:50 PM - 9:15 PM IST)
    is_wed = (now.weekday() == 2)
    if is_wed and (20 * 60 + 50) <= mins <= (21 * 60 + 15):
        print("Paused for Wednesday EIA Inventory Data spike.")
        return

    state = load_state()
    now_ts = time.time()
    if now_ts - float(state.get("last_run_ts", 0)) < 60:
        return
    state["last_run_ts"] = now_ts
    save_state(state)

    obj = login_angel()
    scrips = get_scrip_master()
    fut_sym, fut_tok = get_active_crude_future(scrips)
    if not fut_tok:
        print("CRUDEOILM future token not found")
        return

    ltp_res = obj.ltpData("MCX", fut_sym, fut_tok)
    spot = float(ltp_res["data"]["ltp"])

    c_5m = get_candles(obj, fut_tok, "FIVE_MINUTE", days_back=2)
    c_1h = get_candles(obj, fut_tok, "ONE_HOUR", days_back=6)

    if len(c_5m) < 15 or len(c_1h) < 20:
        print("Not enough candle data yet")
        return

    today_prefix = now.strftime("%Y-%m-%d")
    today_5m = [c for c in c_5m if str(c[0]).startswith(today_prefix)]
    if len(today_5m) < 5:
        return

    # Live startup alert
    if not state.get("live_sent"):
        send_tg(f"🟢 MCX CRUDEOILM BOT LIVE\nContract: {fut_sym}\nCurrent Price: {spot}\nWindow: 5:30 PM – 10:00 PM IST")
        state["live_sent"] = True

    # Indicators
    vwap = calc_vwap(today_5m)
    closes_1h = [float(x[4]) for x in c_1h]
    ema20_1h = calc_ema(closes_1h, 20)

    # Save Evening Range Box (5:00 PM - 5:45 PM)
    if state.get("box_high") is None:
        bh, bl = get_evening_box(today_5m)
        if bh is not None and bl is not None:
            state["box_high"] = bh
            state["box_low"] = bl
            send_tg(f"📦 EVENING RANGE LOCKED ({fut_sym})\nHigh: {bh} | Low: {bl}\nWatching for 1.5x Volume Breakout...")

    # Manage Active Trade
    active = state.get("active_trade")
    if active:
        side = active["side"]
        entry = active["entry"]
        tgt = active["target"]
        sl = active["sl"]
        level = active.get("trail_level", 0)
        pts = round(spot - entry if side == "CALL" else entry - spot, 1)

        if (side == "CALL" and spot <= sl) or (side == "PUT" and spot >= sl):
            label = "🛑 SL HIT" if level == 0 else "🏁 TRAILING SL HIT"
            send_tg(f"{label} — CRUDEOILM {side}\nPrice: {spot} ({'+' if pts >= 0 else ''}{pts} pts)")
            state["active_trade"] = None
        elif (side == "CALL" and spot >= tgt) or (side == "PUT" and spot <= tgt):
            new_level = level + 1
            if side == "CALL":
                new_tgt = round(spot + TRAIL_STEP_PTS, 1)
                new_sl = round(entry, 1) if new_level == 1 else round(spot - TRAIL_STEP_PTS, 1)
            else:
                new_tgt = round(spot - TRAIL_STEP_PTS, 1)
                new_sl = round(entry, 1) if new_level == 1 else round(spot + TRAIL_STEP_PTS, 1)
            active["trail_level"] = new_level
            active["target"] = new_tgt
            active["sl"] = new_sl
            send_tg(f"🔥 TARGET {new_level} HIT — CRUDEOILM {side} (+{abs(pts)} pts)\nPrice: {spot} | Next Target: {new_tgt} | Trailing SL: {new_sl}")
        save_state(state)
        return

    # Stop new entries after 9:30 PM IST & max 2 quality trades/day
    if mins >= (21 * 60 + 30) or state.get("trades_today", 0) >= 2:
        save_state(state)
        return

    box_high = state.get("box_high")
    box_low = state.get("box_low")
    if box_high is None or box_low is None:
        save_state(state)
        return

    # Trigger Candle (last completed 5-min candle)
    last = c_5m[-2]
    l_open, l_high, l_low, l_close, l_vol = float(last[1]), float(last[2]), float(last[3]), float(last[4]), float(last[5])
    body_pct = abs(l_close - l_open) / max(l_high - l_low, 0.01)

    prev_vols = [float(x[5]) for x in c_5m[-12:-2]]
    avg_vol = (sum(prev_vols) / len(prev_vols)) if prev_vols else 1.0
    vol_spike = (l_vol >= 1.5 * avg_vol)

    atm_strike = int(round(spot / 50.0) * 50)

    # BUY CALL: Above 1H EMA20 + Above VWAP + Breakout above Box High + Strong Green Body + 1.5x Vol
    if (
        spot > ema20_1h
        and spot > vwap
        and l_close > box_high
        and l_close > l_open
        and body_pct >= 0.45
        and vol_spike
    ):
        tgt = round(spot + TARGET_1_PTS, 1)
        sl = round(spot - SL_PTS, 1)
        send_tg(
            f"🟢 CRUDEOILM — BUY CALL\n"
            f"Futures: {spot} ({fut_sym})\n"
            f"👉 Option Strike: {atm_strike} CE\n"
            f"🎯 Target 1: {tgt} (+{TARGET_1_PTS} pts)\n"
            f"🛑 Initial SL: {sl} (-{SL_PTS} pts)\n"
            f"💡 US Box Break ({box_high}) | >1H EMA20 & VWAP | Vol {round(l_vol/max(avg_vol,1), 1)}x"
        )
        state["active_trade"] = {
            "side": "CALL",
            "entry": spot,
            "target": tgt,
            "sl": sl,
            "trail_level": 0
        }
        state["trades_today"] = state.get("trades_today", 0) + 1

    # BUY PUT: Below 1H EMA20 + Below VWAP + Breakdown below Box Low + Strong Red Body + 1.5x Vol
    elif (
        spot < ema20_1h
        and spot < vwap
        and l_close < box_low
        and l_close < l_open
        and body_pct >= 0.45
        and vol_spike
    ):
        tgt = round(spot - TARGET_1_PTS, 1)
        sl = round(spot + SL_PTS, 1)
        send_tg(
            f"🟢 CRUDEOILM — BUY PUT\n"
            f"Futures: {spot} ({fut_sym})\n"
            f"👉 Option Strike: {atm_strike} PE\n"
            f"🎯 Target 1: {tgt} (+{TARGET_1_PTS} pts)\n"
            f"🛑 Initial SL: {sl} (-{SL_PTS} pts)\n"
            f"💡 US Box Break ({box_low}) | <1H EMA20 & VWAP | Vol {round(l_vol/max(avg_vol,1), 1)}x"
        )
        state["active_trade"] = {
            "side": "PUT",
            "entry": spot,
            "target": tgt,
            "sl": sl,
            "trail_level": 0
        }
        state["trades_today"] = state.get("trades_today", 0) + 1

    save_state(state)

if __name__ == "__main__":
    main()
