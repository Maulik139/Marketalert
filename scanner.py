import os
import json
import time
import math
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

STATE_FILE = "bot_state.json"

INDICES = {
    "NIFTY": {
        "name": "NIFTY 50",
        "exchange": "NSE",
        "opt_exchange": "NFO",
        "symbol": "Nifty 50",
        "token": "99926000",
        "step": 50,
        "target": 100.0,
        "sl": 45.0,
        "trail_step": 70.0
    },
    "SENSEX": {
        "name": "SENSEX",
        "exchange": "BSE",
        "opt_exchange": "BFO",
        "symbol": "SENSEX",
        "token": "99919000",
        "step": 100,
        "target": 240.0,
        "sl": 110.0,
        "trail_step": 160.0
    }
}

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
        "active_trades": {},
        "prev_oi": {}
    }
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r") as f:
                data = json.load(f)
            if isinstance(data, dict) and data.get("date") == today_str:
                for k in ["active_trades", "prev_oi"]:
                    if not isinstance(data.get(k), dict):
                        data[k] = {}
                data["active_trades"] = {
                    k: v for k, v in data["active_trades"].items() if isinstance(v, dict)
                }
                return data
        except Exception:
            pass
    return default

def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def login_angel():
    obj = SmartConnect(api_key=API_KEY)
    totp = pyotp.TOTP(TOTP_SECRET).now()
    session = obj.generateSession(CLIENT_ID, PIN, totp)
    if not session or not session.get("status"):
        raise RuntimeError(f"Angel Login Failed: {session}")
    return obj

def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))

def calc_greeks(spot, strike, t_years, iv, opt_type):
    if t_years <= 0 or iv <= 0 or spot <= 0 or strike <= 0:
        return (0.5 if opt_type == "CE" else -0.5), 0.0
    r = 0.07
    sqrt_t = math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (r + 0.5 * iv * iv) * t_years) / (iv * sqrt_t)
    delta = norm_cdf(d1) if opt_type == "CE" else norm_cdf(d1) - 1.0
    pdf_d1 = math.exp(-0.5 * d1 * d1) / math.sqrt(2.0 * math.pi)
    gamma = pdf_d1 / (spot * iv * sqrt_t)
    return delta, gamma

def get_candles(obj, exchange, token, interval, days_back=4):
    now = ist_now()
    from_dt = (now - datetime.timedelta(days=days_back)).strftime("%Y-%m-%d 09:15")
    to_dt = now.strftime("%Y-%m-%d %H:%M")
    params = {
        "exchange": exchange,
        "symboltoken": token,
        "interval": interval,
        "fromdate": from_dt,
        "todate": to_dt
    }
    try:
        res = obj.getCandleData(params)
        return res.get("data") or []
    except Exception as e:
        print(f"Candle error {token} {interval}:", e)
        return []

def calc_ema(closes, period):
    if len(closes) < period:
        return closes[-1] if closes else 0.0
    k = 2.0 / (period + 1)
    ema = sum(closes[:period]) / period
    for price in closes[period:]:
        ema = price * k + ema * (1 - k)
    return ema

def calc_adx_di(candles, period=14):
    if len(candles) < period * 2:
        return 0.0, 0.0, 0.0
    tr_list, plus_dm, minus_dm = [], [], []
    for i in range(1, len(candles)):
        h, l, c_prev = float(candles[i][2]), float(candles[i][3]), float(candles[i - 1][4])
        h_prev, l_prev = float(candles[i - 1][2]), float(candles[i - 1][3])
        tr = max(h - l, abs(h - c_prev), abs(l - c_prev))
        up_move = h - h_prev
        down_move = l_prev - l
        tr_list.append(tr)
        plus_dm.append(up_move if (up_move > down_move and up_move > 0) else 0.0)
        minus_dm.append(down_move if (down_move > up_move and down_move > 0) else 0.0)

    atr = sum(tr_list[:period])
    p_di_sum = sum(plus_dm[:period])
    m_di_sum = sum(minus_dm[:period])
    dx_list = []
    last_pdi, last_mdi = 0.0, 0.0

    for i in range(period, len(tr_list)):
        atr = atr - (atr / period) + tr_list[i]
        p_di_sum = p_di_sum - (p_di_sum / period) + plus_dm[i]
        m_di_sum = m_di_sum - (m_di_sum / period) + minus_dm[i]
        if atr == 0:
            continue
        p_di = 100.0 * (p_di_sum / atr)
        m_di = 100.0 * (m_di_sum / atr)
        last_pdi, last_mdi = p_di, m_di
        denom = p_di + m_di
        dx = 100.0 * abs(p_di - m_di) / denom if denom > 0 else 0.0
        dx_list.append(dx)

    if len(dx_list) < period:
        return (dx_list[-1] if dx_list else 0.0), last_pdi, last_mdi
    adx = sum(dx_list[:period]) / period
    for dx in dx_list[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return adx, last_pdi, last_mdi

def get_scrip_master():
    url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
    r = requests.get(url, timeout=25)
    return r.json()

def get_nearest_expiry(scrips, name):
    today = ist_now().date()
    expiries = set()
    for s in scrips:
        if s.get("name") == name and s.get("instrumenttype") == "OPTIDX":
            exp_str = s.get("expiry", "")
            try:
                exp_dt = datetime.datetime.strptime(exp_str, "%d%b%Y").date()
                if exp_dt >= today:
                    expiries.add((exp_dt, exp_str))
            except Exception:
                pass
    if not expiries:
        return None, None
    return sorted(expiries, key=lambda x: x[0])[0]

def analyze_index(obj, scrips, key, cfg, vix, prev_oi_store):
    res_ltp = obj.ltpData(cfg["exchange"], cfg["symbol"], cfg["token"])
    spot = float(res_ltp["data"]["ltp"])
    step = cfg["step"]
    atm = round(spot / step) * step

    c_5m = get_candles(obj, cfg["exchange"], cfg["token"], "FIVE_MINUTE", days_back=4)
    c_15m = get_candles(obj, cfg["exchange"], cfg["token"], "FIFTEEN_MINUTE", days_back=6)

    if len(c_5m) < 25 or len(c_15m) < 30:
        return {"spot": spot, "signal": None, "rev_to": "NEUTRAL", "t_years": 0.01, "iv": 0.14}

    # 15m Trend Stack (No VWAP Volume Bug on Index!)
    closes_15m = [float(x[4]) for x in c_15m]
    ema20_15m = calc_ema(closes_15m, 20)
    ema50_15m = calc_ema(closes_15m, 50) if len(closes_15m) >= 50 else ema20_15m

    # Today's Open Price
    today_prefix = ist_now().strftime("%Y-%m-%d")
    today_5m = [c for c in c_5m if str(c[0]).startswith(today_prefix)]
    day_open = float(today_5m[0][1]) if today_5m else float(c_5m[-1][1])

    # ADX + DI Spread Chop Filter on 5m
    adx_5m, pdi_5m, mdi_5m = calc_adx_di(c_5m, 14)

    # 20-Minute (4 completed candles) Range Breakout Check
    recent_4 = c_5m[-6:-2]
    box_high = max(float(c[2]) for c in recent_4)
    box_low = min(float(c[3]) for c in recent_4)

    last_5m = c_5m[-2]
    last_open, last_high, last_low, last_close = float(last_5m[1]), float(last_5m[2]), float(last_5m[3]), float(last_5m[4])
    body_pct = abs(last_close - last_open) / max(last_high - last_low, 0.01)

    # Bullish & Bearish Trend + Breakout Confluence
    bull_trend = (spot > ema20_15m) and (ema20_15m >= ema50_15m) and (spot > day_open)
    bear_trend = (spot < ema20_15m) and (ema20_15m <= ema50_15m) and (spot < day_open)

    bull_break = bull_trend and (last_close > last_open) and (body_pct >= 0.45) and (spot > box_high) and (adx_5m >= 25.0) and ((pdi_5m - mdi_5m) >= 5.0)
    bear_break = bear_trend and (last_close < last_open) and (body_pct >= 0.45) and (spot < box_low) and (adx_5m >= 25.0) and ((mdi_5m - pdi_5m) >= 5.0)

    # Option Chain Fresh OI Flow & Greeks
    exp_dt, exp_str = get_nearest_expiry(scrips, key)
    if not exp_dt:
        return {"spot": spot, "signal": None, "rev_to": "NEUTRAL", "t_years": 0.01, "iv": 0.14}

    strikes = [atm + i * step for i in range(-2, 3)]
    target_tokens = {}
    for s in scrips:
        if s.get("name") == key and s.get("expiry") == exp_str and s.get("instrumenttype") == "OPTIDX":
            try:
                st = int(float(s.get("strike", 0)) / 100)
            except Exception:
                continue
            if st in strikes:
                sym = s.get("symbol", "")
                otype = "CE" if sym.endswith("CE") else ("PE" if sym.endswith("PE") else None)
                if otype:
                    target_tokens[s["token"]] = {"strike": st, "type": otype}

    mkt = obj.getMarketData("FULL", {cfg["opt_exchange"]: list(target_tokens.keys())})
    fetched = mkt.get("data", {}).get("fetched", [])

    prev_map = prev_oi_store.setdefault(key, {})
    new_map = {}
    ce_tot, pe_tot, fresh_ce, fresh_pe = 0.0, 0.0, 0.0, 0.0

    for item in fetched:
        tok = str(item.get("symbolToken"))
        info = target_tokens.get(tok)
        if not info:
            continue
        oi = float(item.get("opnInterest", 0) or 0)
        new_map[tok] = oi
        diff = (oi - float(prev_map[tok])) if tok in prev_map else float(item.get("netChangeOpnInterest", 0) or 0)
        if info["type"] == "CE":
            ce_tot += oi
            fresh_ce += diff
        else:
            pe_tot += oi
            fresh_pe += diff

    prev_oi_store[key] = new_map
    total_oi = max(ce_tot + pe_tot, 1.0)
    bull_oi_pct = ((fresh_pe - fresh_ce) / total_oi) * 100.0
    bear_oi_pct = ((fresh_ce - fresh_pe) / total_oi) * 100.0

    days_left = max((exp_dt - ist_now().date()).days, 0) + 0.5
    t_years = days_left / 365.0
    iv = max(vix / 100.0, 0.12)
    ce_delta = abs(calc_greeks(spot, atm, t_years, iv, "CE")[0])
    pe_delta = abs(calc_greeks(spot, atm, t_years, iv, "PE")[0])

    # Early Reversal Detection
    rev_to = "NEUTRAL"
    if spot < ema20_15m and mdi_5m > pdi_5m and bear_oi_pct > 0.3:
        rev_to = "PUT"
    elif spot > ema20_15m and pdi_5m > mdi_5m and bull_oi_pct > 0.3:
        rev_to = "CALL"

    signal = None
    reason = ""
    strike_1 = atm
    strike_2 = atm

    # Strict Final Trigger: Trend Stack + Breakout + Chop Filter (ADX>=25, DI Spread>=5) + OI Confirmation + Delta>=0.48
    if bull_break and bull_oi_pct >= 0.4 and ce_delta >= 0.48:
        signal = "CALL"
        strike_1 = atm
        strike_2 = atm - step
        reason = (
            f"Trend Breakout: >15m EMA20/50 & Day Open | ADX {round(adx_5m, 1)} (+DI>{round(pdi_5m, 0)}/-DI {round(mdi_5m, 0)}) | "
            f"Bullish OI (+{round(bull_oi_pct, 2)}%) | Delta {round(ce_delta, 2)}"
        )
    elif bear_break and bear_oi_pct >= 0.4 and pe_delta >= 0.48:
        signal = "PUT"
        strike_1 = atm
        strike_2 = atm + step
        reason = (
            f"Trend Breakdown: <15m EMA20/50 & Day Open | ADX {round(adx_5m, 1)} (-DI>{round(mdi_5m, 0)}/+DI {round(pdi_5m, 0)}) | "
            f"Bearish OI (+{round(bear_oi_pct, 2)}%) | Delta {round(pe_delta, 2)}"
        )

    return {
        "spot": spot,
        "signal": signal,
        "rev_to": rev_to,
        "t_years": t_years,
        "iv": iv,
        "strike_1": strike_1,
        "strike_2": strike_2,
        "reason": reason
    }

def main():
    now = ist_now()
    mins = now.hour * 60 + now.minute

    if mins < (9 * 60 + 20) or mins > (15 * 60 + 20):
        print("Outside active window:", now)
        return

    state = load_state()
    now_ts = time.time()
    if now_ts - float(state.get("last_run_ts", 0)) < 60:
        return
    state["last_run_ts"] = now_ts
    save_state(state)

    obj = login_angel()
    try:
        vix = float(obj.ltpData("NSE", "INDIA VIX", "99926017")["data"]["ltp"])
    except Exception:
        vix = 14.0

    scrips = get_scrip_master()
    prev_oi_store = state.setdefault("prev_oi", {})

    results = {}
    for key, cfg in INDICES.items():
        results[key] = analyze_index(obj, scrips, key, cfg, vix, prev_oi_store)

    if not state.get("live_sent"):
        send_tg(
            f"🟢 PRO TREND-BREAKOUT BOT LIVE | "
            f"NIFTY: {round(results['NIFTY']['spot'], 2)} | "
            f"SENSEX: {round(results['SENSEX']['spot'], 2)}"
        )
        state["live_sent"] = True

    active = state.setdefault("active_trades", {})

    for key in list(active.keys()):
        tr = active[key]
        cfg = INDICES[key]
        res = results[key]
        spot = res["spot"]
        side = tr["side"]
        entry = tr["entry_spot"]
        tgt = tr["target_spot"]
        sl = tr["sl_spot"]
        level = tr.get("trail_level", 0)
        strike_num = int(tr["strike_num"])
        pts = round(spot - entry if side == "CALL" else entry - spot, 1)

        opt_type = "CE" if side == "CALL" else "PE"
        live_delta = abs(calc_greeks(spot, strike_num, res["t_years"], res["iv"], opt_type)[0])

        closed = False
        if (side == "CALL" and spot <= sl) or (side == "PUT" and spot >= sl):
            label = "🛑 SL HIT" if level == 0 else "🏁 TRAILING SL HIT"
            send_tg(f"{label} — {cfg['name']} {side}\nStrike: {tr['strike']} | Spot: {round(spot, 2)} ({'+' if pts >= 0 else ''}{pts} pts)")
            closed = True
        elif res["rev_to"] != "NEUTRAL" and res["rev_to"] != side and live_delta < 0.42:
            send_tg(f"⚠️ TREND REVERSAL EXIT — {cfg['name']} {side}\nStrike: {tr['strike']} | Spot: {round(spot, 2)} ({'+' if pts >= 0 else ''}{pts} pts)\n15m EMA20, DI & OI flipped — safe exit!")
            closed = True
        elif (side == "CALL" and spot >= tgt) or (side == "PUT" and spot <= tgt):
            new_level = level + 1
            step_pts = cfg["trail_step"]
            if side == "CALL":
                new_tgt = round(spot + step_pts, 1)
                new_sl = round(entry, 1) if new_level == 1 else round(spot - step_pts, 1)
            else:
                new_tgt = round(spot - step_pts, 1)
                new_sl = round(entry, 1) if new_level == 1 else round(spot + step_pts, 1)
            tr["trail_level"] = new_level
            tr["target_spot"] = new_tgt
            tr["sl_spot"] = new_sl
            send_tg(
                f"🔥 TARGET {new_level} HIT — {cfg['name']} {side} (+{abs(pts)} pts)\n"
                f"Spot: {round(spot, 2)} | Next Target: {new_tgt} | Trailing SL: {new_sl}"
            )

        if closed:
            del active[key]

    # Stop new entries after 2:30 PM to avoid late-day trap
    if mins >= (14 * 60 + 30):
        save_state(state)
        return

    for key, cfg in INDICES.items():
        if key in active:
            continue
        res = results[key]
        sig = res["signal"]
        if not sig:
            continue

        spot = res["spot"]
        if sig == "CALL":
            tgt_spot = round(spot + cfg["target"], 1)
            sl_spot = round(spot - cfg["sl"], 1)
            strike_str = f"{res['strike_1']} CE"
            alt_str = f"{res['strike_2']} CE"
        else:
            tgt_spot = round(spot - cfg["target"], 1)
            sl_spot = round(spot + cfg["sl"], 1)
            strike_str = f"{res['strike_1']} PE"
            alt_str = f"{res['strike_2']} PE"

        send_tg(
            f"🟢 {cfg['name']} — BUY {sig}\n"
            f"Spot: {round(spot, 2)}\n"
            f"👉 Strike: {strike_str} (or {alt_str})\n"
            f"🎯 Target 1: {tgt_spot} (+{cfg['target']} pts)\n"
            f"🛑 Initial SL: {sl_spot} (-{cfg['sl']} pts)\n"
            f"💡 {res['reason']}"
        )
        active[key] = {
            "side": sig,
            "strike": strike_str,
            "strike_num": res["strike_1"],
            "entry_spot": spot,
            "target_spot": tgt_spot,
            "sl_spot": sl_spot,
            "trail_level": 0
        }

    save_state(state)

if __name__ == "__main__":
    main()
