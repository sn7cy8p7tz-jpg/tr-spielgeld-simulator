#!/usr/bin/env python3
"""Trade-Republic-Simulator fuer den Day-Trader-Skill (Spielgeld, kein Login).

Signale:     trader-scanner (Opening-Range-Breakout, US-Kurse von Yahoo)
Ausfuehrung: Live-Geld/Brief in EUR von Lang & Schwarz (ls-tc.de), dem
             Handelsplatz von Trade Republic. Nur Aktien, die dort gefunden
             werden UND deren EUR-Kurs zum umgerechneten USD-Kurs passt.
Kosten:      1 EUR Fremdkostenpauschale je Order (Kauf und Verkauf), ganze Stuecke.
Ausstieg:    Stop (Mitte der Opening Range) / Ziel 2R / glattstellen 15:55 New York.

Befehle:
  python3 tr_sim.py map     # Watchlist einmal bei L&S zuordnen (Cache)
  python3 tr_sim.py run     # laeuft dauerhaft: scannt, handelt, Dashboard auf :8765
  python3 tr_sim.py run --cloud --max-minutes 350
                            # GitHub Actions: endet nach Boersenschluss oder nach N Minuten,
                            # schreibt alle 5 Minuten docs/api.json und pusht den Stand
  python3 tr_sim.py stats   # Erfolgsquote im Terminal
"""
import json, math, os, re, subprocess, sys, threading, time, urllib.parse, urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
DIR = os.path.join(BASE, "trader", "tr_sim")
STATE = os.path.join(DIR, "state.json")
KONTO = os.path.join(DIR, "konto.json")
MAP = os.path.join(DIR, "ls_map.json")
SKILLS = os.path.join(BASE, ".claude", "skills")
SCAN = os.path.join(SKILLS, "trader-scanner", "scan.py")
TM = os.path.join(SKILLS, "trader-timemachine", "timemachine.py")
NEWS = os.path.join(SKILLS, "trader-news", "news.py")
NY, DE = ZoneInfo("America/New_York"), ZoneInfo("Europe/Berlin")
UA = {"User-Agent": "Mozilla/5.0 (Macintosh; tr-sim paper test)"}
PORT = 8765

CFG = {
    "fee_eur": 1.0,            # Trade Republic Fremdkostenpauschale je Order
    "max_position_pct": 75.0,  # Skill-Standard: max. 75 % des Kontos in einer Position
    "research_risk_eur": 50.0,         # Auswertung "alle Signale": festes Risiko je Trade,
    "research_max_position_eur": 3750.0,  # unabhaengig vom Spielgeld-Konto
    "target_r": 2.0,           # Ziel = 2 x Risiko (Skill-Standard)
    "max_trades_per_day": 15,  # alle Signale mitnehmen, Skill-Regeln werden extra ausgewertet
    "no_entries_after": "15:30", "flat_by": "15:55",   # New York
    "poll_sec": 20, "price_tolerance": 0.08,
}

WATCHLIST = """AAPL MSFT NVDA AMZN GOOGL META TSLA AVGO AMD NFLX ADBE CRM ORCL INTC QCOM MU TXN AMAT
LRCX KLAC MRVL ARM SMCI PLTR SNOW CRWD PANW ZS NET DDOG SHOP UBER LYFT ABNB DASH COIN HOOD SOFI PYPL
XYZ RBLX SNAP PINS SPOT ROKU DKNG MSTR MARA RIOT RIVN LCID NIO XPEV LI BABA JD PDD BIDU F GM BA DAL UAL
AAL CCL RCL NCLH JPM BAC WFC C GS MS SCHW V MA AXP XOM CVX OXY COP SLB HAL KO PEP MCD SBUX NKE DIS WMT
COST TGT HD LOW AMGN PFE MRK LLY JNJ ABBV UNH CVS MRNA BMY GILD TSM CAT DE GE GEV HON LMT RTX NOC IBM
CSCO DELL HPQ HPE ANET VRT CELH ENPH FSLR PLUG SOUN IONQ RGTI QBTS ASTS RKLB AFRM UPST OKLO SMR NBIS
CRWV APP TTD ZM DOCU""".split()

# ISIN-Fallback, wenn die L&S-Namenssuche nichts findet (wird trotzdem per Kurs geprueft)
ISIN = {"META": "US30303M1027", "JPM": "US46625H1005", "AXP": "US0258161092", "XOM": "US30231G1022",
        "WMT": "US9311421039", "IBM": "US4592001014", "PDD": "US7223041028", "ROKU": "US77543R1023",
        "CELH": "US15118V2079", "SOUN": "US8361001071", "QBTS": "US26740W1099", "SMR": "US67079K1007",
        "TTD": "US88339J1051", "OKLO": "US02156V1098"}

lock = threading.Lock()


# ------------------------------------------------------------------ helpers
def now_ny():
    return datetime.now(NY)


def get(url, timeout=15):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path)


def de_num(s):
    return float(s.replace(".", "").replace(",", "."))


def log(state, msg):
    stamp = datetime.now(DE).strftime("%d.%m. %H:%M:%S")
    print(stamp, msg, flush=True)
    state.setdefault("log", []).insert(0, "%s  %s" % (stamp, msg))
    del state["log"][200:]


# ------------------------------------------------------------------ market data
def yahoo_meta(sym):
    j = json.loads(get("https://query2.finance.yahoo.com/v8/finance/chart/%s?range=1d&interval=5m"
                       % urllib.parse.quote(sym)))
    return j["chart"]["result"][0]["meta"]


def eurusd():
    return float(yahoo_meta("EURUSD=X")["regularMarketPrice"])


def ls_search(q):
    url = ("https://www.ls-tc.de/_rpc/json/.lstc/instrument/search/main?q=%s&localeId=2"
           % urllib.parse.quote(q))
    try:
        return json.loads(get(url)) or []
    except Exception:
        return []


def ls_mid(inst_id):
    j = json.loads(get("https://www.ls-tc.de/_rpc/json/instrument/chart/dataForInstrument?instrumentId=%s"
                       % inst_id))
    hist = (j.get("series") or {}).get("history", {}).get("data") or []
    return float(hist[-1][1]) if hist else None


def ls_quote(inst):
    """Live-Geld/Brief in EUR von der L&S-Seite (so fuehrt Trade Republic aus)."""
    html = get("https://www.ls-tc.de" + inst["link"])
    lsid = inst.get("ls_id", inst["id"])  # Trades speichern die L&S-Nummer als ls_id
    out = {}
    for field in ("bid", "ask", "bidTime"):
        m = re.search(r'item="%s@1" field="%s"[^>]*>([^<]+)<' % (lsid, field), html)
        if m:
            out[field] = m.group(1).strip()
    if "bid" not in out or "ask" not in out:
        raise ValueError("kein Geld/Brief fuer %s" % inst["name"])
    return {"bid": de_num(out["bid"]), "ask": de_num(out["ask"]), "time": out.get("bidTime", "")}


STOP_WORDS = {"inc", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "holdings",
              "holding", "group", "class", "the", "nv", "sa", "ag", "se", "adr", "ads", "a", "b",
              "common", "stock", "technologies", "platforms", "incorporated"}


def name_queries(name, sym):
    words = [w for w in re.split(r"[^A-Za-z0-9&]+", name or "") if w]
    core = [w for w in words if w.lower() not in STOP_WORDS]
    qs = []
    if words:
        qs.append(" ".join(words[:2]))
    if core:
        qs.append(" ".join(core[:2]))
        qs.append(core[0])
        if len(core[0]) > 6:
            qs.append(core[0][:6])
    qs.append(sym)
    if sym in ISIN:
        qs.insert(0, ISIN[sym])
    return list(dict.fromkeys(q for q in qs if len(q) >= 2))


def resolve(sym, fx):
    """Sucht die Aktie bei L&S und prueft den Kurs gegen Yahoo/EURUSD."""
    meta = yahoo_meta(sym)
    usd = float(meta["regularMarketPrice"])
    name = meta.get("longName") or meta.get("shortName") or sym
    expect = usd / fx
    seen = set()
    for q in name_queries(name, sym):
        for r in ls_search(q):
            if r.get("categorySymbol") != "STK" or r["id"] in seen:
                continue
            seen.add(r["id"])
            try:
                mid = ls_mid(r["id"])
            except Exception:
                continue
            if mid and abs(mid / expect - 1) <= CFG["price_tolerance"]:
                return {"ok": True, "id": r["id"], "isin": r["isin"], "name": r["displayname"],
                        "link": r["link"], "check": "L&S %.2f EUR vs Yahoo %.2f USD / %.4f = %.2f EUR"
                        % (mid, usd, fx, expect)}
            time.sleep(0.2)
    return {"ok": False, "name": name, "reason": "bei L&S nicht gefunden oder Kurs passt nicht"}


def cmd_map(symbols=None, force=False):
    m = load(MAP, {})
    fx = eurusd()
    todo = [s for s in (symbols or WATCHLIST) if force or not m.get(s, {}).get("ok")]
    print("EUR/USD %.4f, ordne %d Aktien zu ..." % (fx, len(todo)), flush=True)
    for s in todo:
        try:
            m[s] = resolve(s, fx)
        except Exception as e:
            m[s] = {"ok": False, "reason": "Fehler: %s" % e}
        print("  %-6s %s" % (s, m[s].get("name") if m[s]["ok"] else "-- " + m[s]["reason"]), flush=True)
        save(MAP, m)
    ok = sum(1 for v in m.values() if v["ok"])
    print("%d von %d Aktien bei L&S/Trade Republic handelbar." % (ok, len(m)))
    return m


# ------------------------------------------------------------------ Spielgeld-Konten
# Mehrere Konten laufen parallel mit denselben Signalen, z. B. 500 EUR und 5.000 EUR.
KONTO_REGELN = {"risiko_pro_trade_prozent": 1.0, "max_trades_pro_tag": 3, "max_tagesverlust_prozent": 3.0}
KONTEN_DEFAULT = [dict(KONTO_REGELN, name="500 EUR", startkapital_eur=500),
                  dict(KONTO_REGELN, name="5.000 EUR", startkapital_eur=5000)]


def konten_cfg():
    raw = load(KONTO, None)
    if raw is None:
        raw = {"konten": KONTEN_DEFAULT}
        save(KONTO, raw)
    lst = raw.get("konten") if isinstance(raw, dict) and "konten" in raw else [dict(raw or {}, name="Konto")]
    out = []
    for k in lst:
        c = dict(KONTO_REGELN)
        c.update(k)
        c.setdefault("name", "%g EUR" % float(c["startkapital_eur"]))
        out.append(c)
    return out


def kd(x, name):
    """Daten eines Trades fuer ein bestimmtes Konto (oder None)."""
    d = (x.get("konten") or {}).get(name)
    return d if d and d.get("in") else None


def konto_status(trades, k):
    """Kontostand wie im Depot: Startkapital + realisierte Gewinne/Verluste, offene Positionen gebunden."""
    n = k["name"]
    kt = [x for x in trades if kd(x, n)]
    realized = sum(kd(x, n)["pnl"] for x in kt if x["status"] == "closed")
    open_ = [x for x in kt if x["status"] == "open"]
    invested = sum(x["entry"] * kd(x, n)["qty"] + CFG["fee_eur"] for x in open_)
    unreal = sum((x.get("last_bid", x["entry"]) - x["entry"]) * kd(x, n)["qty"] - 2 * CFG["fee_eur"]
                 for x in open_)
    start = float(k["startkapital_eur"])
    equity = start + realized + unreal
    return {"name": n, "start": start, "realized": round(realized, 2),
            "cash": round(start + realized - invested, 2), "invested": round(invested, 2),
            "equity": round(equity, 2), "return_pct": round(100 * (equity / start - 1), 2) if start else None,
            "risk_eur": round((start + realized) * float(k["risiko_pro_trade_prozent"]) / 100, 2),
            "open": len(open_), "cfg": k}


def konto_decision(state, day, entry, risk_sh, k):
    """Haette dieses Spielgeld-Konto den Trade machen koennen? Skill-Regeln, Risiko, freies Geld."""
    n = k["name"]
    kt = [x for x in state["trades"] if kd(x, n) and x["day"] == day]
    loss = -sum(kd(x, n)["pnl"] for x in kt if x["status"] == "closed" and kd(x, n)["pnl"] < 0)
    ks = konto_status(state["trades"], k)
    no = lambda why: {"in": False, "note": why}
    if len(kt) >= int(k["max_trades_pro_tag"]):
        return no("schon %d Trades heute" % len(kt))
    if loss >= ks["start"] * float(k["max_tagesverlust_prozent"]) / 100:
        return no("Tagesverlust-Limit erreicht")
    budget = ks["risk_eur"] - 2 * CFG["fee_eur"]
    qty = int(budget // risk_sh) if budget > 0 else 0
    max_pos = (ks["start"] + ks["realized"]) * CFG["max_position_pct"] / 100
    qty = min(qty, int(max_pos // entry), int((ks["cash"] - CFG["fee_eur"]) // entry))
    if qty < 1:
        if budget <= 0:
            return no("Gebuehren (2 EUR) fressen das Risiko von %.2f EUR auf" % ks["risk_eur"])
        if int(budget // risk_sh) < 1:
            return no("%.2f EUR Risiko reichen nicht fuer 1 Stueck (%.2f EUR Risiko/Stueck)" % (ks["risk_eur"], risk_sh))
        return no("nicht genug freies Geld (%.2f EUR frei, 1 Stueck kostet %.2f EUR)" % (ks["cash"], entry))
    return {"in": True, "qty": qty, "risk": round(qty * risk_sh + 2 * CFG["fee_eur"], 2)}


# ------------------------------------------------------------------ trading
def bar_close_now(t):
    """Ende des letzten abgeschlossenen 5-Minuten-Balkens (New York)."""
    return t.replace(second=0, microsecond=0) - timedelta(minutes=t.minute % 5)


def hit_time(h, day):
    t = datetime.strptime(h["at"], "%I:%M %p")
    return datetime(day.year, day.month, day.day, t.hour, t.minute, tzinfo=NY)


def run_scan(symbols):
    cmd = [sys.executable, "-I", SCAN, "orb", "--symbols", ",".join(symbols), "--json", "--no-write",
           "--max-confirm", "0", "--min-price", "5", "--config", os.path.join(BASE, "trader", "config.json")]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=240, cwd=BASE)
    try:
        return json.loads(p.stdout)
    except ValueError:
        return {"hits": [], "note": (p.stdout or p.stderr).strip()[:200]}


def skill_json(cmd, timeout=120):
    p = subprocess.run([sys.executable, "-I"] + cmd, capture_output=True, text=True, timeout=timeout, cwd=BASE)
    try:
        return json.loads(p.stdout)
    except ValueError:
        raise RuntimeError((p.stdout or p.stderr).strip().splitlines()[-1][:160] if (p.stdout or p.stderr) else "keine Ausgabe")


def forecast(h, stop_usd, target_usd, t):
    """Prognose der Time Machine des Skills, VOR dem Kauf festgehalten."""
    try:
        j = skill_json([TM, "run", "--symbol", h["symbol"], "--date", t.strftime("%Y-%m-%d"),
                        "--entry", str(h["price"]), "--stop", str(stop_usd), "--target", str(target_usd),
                        "--entry-time", h["at"], "--setup", "orb", "--until", CFG["flat_by"],
                        "--seed", "19", "--json"])
    except Exception as e:
        return {"error": str(e)}
    mc, hist = j.get("mc") or {}, j.get("history") or {}
    return {"p_target": mc.get("p_target"), "p_stop": mc.get("p_stop"), "p_neither": mc.get("p_neither"),
            "avg_r": mc.get("avg_R"), "hist_triggered": hist.get("triggered"), "hist_target": hist.get("target"),
            "hist_stop": hist.get("stop"), "hist_avg_r": hist.get("avg_R"), "verdict": j.get("verdict")}


def news_check(sym):
    """News-Monitor des Skills: Schlagzeilen der letzten 16 Stunden mit Stichworten."""
    try:
        j = skill_json([NEWS, "--tickers", sym, "--hours", "16", "--no-sec", "--dry-run", "--json",
                        "--state", os.path.join(DIR, "news_state.json")], timeout=60)
    except Exception as e:
        return {"error": str(e)}
    items = [i for i in j.get("items", []) if i.get("kind") == "headline"]
    tags = sorted({tg for i in items for tg in i.get("tags", [])})
    return {"count": len(items), "tags": tags, "top": [i["title"] for i in items[:3]]}


def open_trade(state, h, inst, t):
    q = ls_quote(inst)
    price = float(h["price"])
    stop_usd = round((h["or_high"] + h["or_low"]) / 2, 2)
    stop_pct = (price - stop_usd) / price
    if stop_pct <= 0:
        return "Stop liegt nicht unter dem Einstieg"
    entry = q["ask"]
    stop = round(entry * (1 - stop_pct), 2)
    target = round(entry * (1 + CFG["target_r"] * stop_pct), 2)
    risk_sh = entry - stop
    spread = q["ask"] - q["bid"]
    if risk_sh < 2 * spread:
        return "Stop zu eng fuer den Spread (%.2f EUR Risiko, %.2f EUR Spread)" % (risk_sh, spread)
    risk_eur, max_pos = CFG["research_risk_eur"], CFG["research_max_position_eur"]
    qty = int((risk_eur - 2 * CFG["fee_eur"]) // risk_sh)
    qty = min(qty, int(max_pos // entry))
    if qty < 1:
        return "zu teuer fuer %.0f EUR Risiko (1 Stueck riskiert %.2f EUR)" % (risk_eur, risk_sh)
    target_usd = round(price + CFG["target_r"] * (price - stop_usd), 2)
    fc = forecast(h, stop_usd, target_usd, t)
    nw = news_check(h["symbol"])
    q = ls_quote(inst)  # frischer Kurs nach Prognose und News: so lange braucht auch ein Mensch
    entry = q["ask"]
    stop = round(entry * (1 - stop_pct), 2)
    target = round(entry * (1 + CFG["target_r"] * stop_pct), 2)
    risk_sh = entry - stop
    spread = q["ask"] - q["bid"]
    qty = min(int((risk_eur - 2 * CFG["fee_eur"]) // risk_sh), int(max_pos // entry))
    if qty < 1 or risk_sh < 2 * spread:
        return "nach Prognose nicht mehr handelbar (Risiko %.2f EUR/Stueck, Spread %.2f EUR)" % (risk_sh, spread)
    tr = {"id": "%s-%s" % (t.strftime("%Y%m%d"), h["symbol"]), "day": t.strftime("%Y-%m-%d"),
          "symbol": h["symbol"], "name": inst["name"], "isin": inst["isin"], "ls_id": inst["id"],
          "link": inst["link"], "signal_at": h["at"], "signal_usd": price,
          "or_high": h["or_high"], "or_low": h["or_low"], "qty": qty, "entry": entry,
          "entry_time": datetime.now(DE).strftime("%H:%M:%S"), "spread_entry": round(spread, 4),
          "stop": stop, "target": target, "risk_eur": round(qty * risk_sh + 2 * CFG["fee_eur"], 2),
          "status": "open", "last_bid": q["bid"], "last_time": q["time"],
          "stop_usd": stop_usd, "target_usd": target_usd, "forecast": fc, "news": nw}
    tr["konten"] = {k["name"]: konto_decision(state, tr["day"], entry, risk_sh, k) for k in konten_cfg()}
    state["trades"].append(tr)
    pt = fc.get("p_target")
    log(state, "KAUF %d %s zu %.2f EUR (Brief), Stop %.2f, Ziel %.2f, Risiko %.2f EUR, %s | Prognose: %s"
        % (qty, h["symbol"], entry, stop, target, tr["risk_eur"],
           ", ".join("%s: %s" % (n, "%d Stk" % d["qty"] if d["in"] else "nein") for n, d in tr["konten"].items()),
           "Ziel %.0f %% / Stop %.0f %%, Ø %+.2f R" % (100 * pt, 100 * fc["p_stop"], fc["avg_r"])
           if pt is not None else "keine (%s)" % fc.get("error")))
    return None


def close_trade(state, tr, bid, reason):
    tr.update(status="closed", exit=bid, exit_reason=reason, exit_time=datetime.now(DE).strftime("%H:%M:%S"))
    gross = (bid - tr["entry"]) * tr["qty"]
    tr["pnl"] = round(gross - 2 * CFG["fee_eur"], 2)
    tr["r"] = round(tr["pnl"] / tr["risk_eur"], 2) if tr["risk_eur"] else 0
    for d in (tr.get("konten") or {}).values():
        if d.get("in"):
            d["pnl"] = round((bid - tr["entry"]) * d["qty"] - 2 * CFG["fee_eur"], 2)
            d["r"] = round(d["pnl"] / d["risk"], 2) if d["risk"] else 0
    log(state, "VERKAUF %d %s zu %.2f EUR (%s): %+.2f EUR nach Gebuehren"
        % (tr["qty"], tr["symbol"], bid, reason, tr["pnl"]))


def monitor(state, t, force_flat=False):
    flat = force_flat or t.strftime("%H:%M") >= CFG["flat_by"]
    for tr in [x for x in state["trades"] if x["status"] == "open"]:
        try:
            q = ls_quote(tr)
        except Exception as e:
            log(state, "Kurs %s nicht lesbar: %s" % (tr["symbol"], e))
            continue
        tr["last_bid"], tr["last_time"] = q["bid"], q["time"]
        if q["bid"] <= tr["stop"]:
            close_trade(state, tr, q["bid"], "Stop")
        elif q["bid"] >= tr["target"]:
            close_trade(state, tr, q["bid"], "Ziel")
        elif flat or t.date().isoformat() != tr["day"]:
            close_trade(state, tr, q["bid"], "Glattstellen 15:55 NY")
        time.sleep(0.5)


def session_open(t):
    return t.weekday() < 5 and "09:30" <= t.strftime("%H:%M") < "16:00"


def publish(final=False):
    """Cloud: Stand fuer das Dashboard (GitHub Pages) schreiben und ins Repo pushen."""
    save(os.path.join(BASE, "docs", "api.json"), snapshot())
    sh = lambda *c: subprocess.run(list(c), cwd=BASE, capture_output=True, text=True, timeout=120)
    sh("git", "add", "trader/tr_sim", "docs")
    if sh("git", "diff", "--cached", "--quiet").returncode == 0:
        return
    sh("git", "commit", "-m", "Simulator-Stand %s%s" % (datetime.now(DE).strftime("%d.%m. %H:%M"),
                                                        " (Tagesende)" if final else ""))
    for _ in range(3):
        if sh("git", "push").returncode == 0:
            return
        sh("git", "pull", "--rebase", "-X", "theirs")
    print("Push fehlgeschlagen", flush=True)


def cmd_run(cloud=False, max_minutes=None):
    m = load(MAP, {}) or cmd_map()
    syms = [s for s, v in m.items() if v.get("ok")]
    state = load(STATE, {"trades": [], "log": [], "rejected": []})
    state["watchlist"] = len(syms)
    started = time.time()
    if cloud:
        log(state, "Cloud-Lauf gestartet (GitHub Actions): %d Aktien bei Trade Republic handelbar." % len(syms))
    else:
        threading.Thread(target=serve, daemon=True).start()
        log(state, "Simulator gestartet: %d Aktien bei Trade Republic handelbar. Dashboard: http://localhost:%d"
            % (len(syms), PORT))
    last_scan, last_pub = None, 0
    while True:
        t = now_ny()
        if cloud:
            over = max_minutes and time.time() - started > max_minutes * 60
            if over or t.strftime("%H:%M") >= "16:05" or t.weekday() >= 5:
                with lock:
                    if t.strftime("%H:%M") >= "16:05" and any(x["status"] == "open" for x in state["trades"]):
                        monitor(state, t, force_flat=True)
                    state["status"] = ("Cloud-Lauf pausiert, der naechste Lauf uebernimmt" if over and
                                       t.strftime("%H:%M") < "16:05" else
                                       "Boerse zu, naechster Cloud-Lauf ab 15:20 Uhr (Mo-Fr)")
                    log(state, "Cloud-Lauf beendet.")
                    save(STATE, state)
                publish(final=True)
                return
            if time.time() - last_pub > 300:
                publish()
                last_pub = time.time()
        with lock:
            state["clock_ny"] = t.strftime("%Y-%m-%d %H:%M:%S")
            if session_open(t):
                monitor(state, t)
                bc = bar_close_now(t)
                in_window = "09:50" <= bc.strftime("%H:%M") <= CFG["no_entries_after"]
                if in_window and bc != last_scan and (t - bc).total_seconds() >= 25:
                    last_scan = bc
                    state["status"] = "scannt %s ..." % bc.strftime("%H:%M")
                    save(STATE, state)
                    lock.release()
                    try:
                        res = run_scan(syms)
                    finally:
                        lock.acquire()
                    handle_hits(state, res, m, t, bc)
                state["status"] = ("Handel offen" if in_window else
                                   "keine neuen Einstiege mehr, ueberwacht offene Trades")
            else:
                if any(x["status"] == "open" for x in state["trades"]):
                    monitor(state, t, force_flat=True)
                state["status"] = "Boerse zu, wartet auf 9:50 New York (15:50 Uhr bei uns)"
            save(STATE, state)
        time.sleep(CFG["poll_sec"])


def handle_hits(state, res, m, t, bc):
    hits = res.get("hits") or []
    day = t.date()
    traded = {x["symbol"] for x in state["trades"] if x["day"] == day.isoformat()}
    n_today = len(traded)
    fresh = [h for h in hits if hit_time(h, day) >= bc - timedelta(minutes=5) and h["symbol"] not in traded]
    state["last_scan"] = {"at": bc.strftime("%H:%M"), "hits": len(hits), "fresh": len(fresh),
                          "note": res.get("note", "")}
    log(state, "Scan %s NY: %d Ausbrueche bisher, %d neu" % (bc.strftime("%H:%M"), len(hits), len(fresh)))
    for h in fresh:
        if n_today >= CFG["max_trades_per_day"]:
            break
        try:
            why = open_trade(state, h, m[h["symbol"]], t)
        except Exception as e:
            why = "Kursabruf L&S fehlgeschlagen: %s" % e
        if why:
            state["rejected"].insert(0, {"day": day.isoformat(), "symbol": h["symbol"], "at": h["at"],
                                         "reason": why})
            del state["rejected"][300:]
            log(state, "%s uebersprungen: %s" % (h["symbol"], why))
        else:
            n_today += 1
        time.sleep(0.5)


# ------------------------------------------------------------------ stats
def stats(trades):
    closed = [x for x in trades if x["status"] == "closed"]
    n = len(closed)
    wins = [x for x in closed if x["pnl"] > 0]
    gw = sum(x["pnl"] for x in wins)
    gl = -sum(x["pnl"] for x in closed if x["pnl"] <= 0)
    return {"n": n, "wins": len(wins), "winrate": round(100 * len(wins) / n, 1) if n else None,
            "targets": sum(1 for x in closed if x["exit_reason"] == "Ziel"),
            "stops": sum(1 for x in closed if x["exit_reason"] == "Stop"),
            "flat": sum(1 for x in closed if x["exit_reason"].startswith("Glatt")),
            "pnl": round(sum(x["pnl"] for x in closed), 2),
            "fees": round(2 * CFG["fee_eur"] * n, 2),
            "avg_r": round(sum(x["r"] for x in closed) / n, 2) if n else None,
            "pf": round(gw / gl, 2) if gl else None}


def forecast_eval(trades):
    """Prognose der Time Machine gegen das echte Ergebnis."""
    closed = [x for x in trades if x["status"] == "closed" and (x.get("forecast") or {}).get("p_target") is not None]
    n = len(closed)
    out = {"n": n}
    if n:
        avg = lambda xs: sum(xs) / len(xs)
        out.update(pred_target=round(100 * avg([x["forecast"]["p_target"] for x in closed]), 1),
                   real_target=round(100 * sum(x["exit_reason"] == "Ziel" for x in closed) / n, 1),
                   pred_stop=round(100 * avg([x["forecast"]["p_stop"] for x in closed]), 1),
                   real_stop=round(100 * sum(x["exit_reason"] == "Stop" for x in closed) / n, 1),
                   pred_r=round(avg([x["forecast"]["avg_r"] for x in closed]), 2),
                   real_r=round(avg([x["r"] for x in closed]), 2))
    buckets = []
    for lo, hi in ((0, .2), (.2, .3), (.3, .4), (.4, 1.01)):
        b = [x for x in closed if lo <= x["forecast"]["p_target"] < hi]
        if b:
            buckets.append({"range": "%d–%d %%" % (100 * lo, min(100, 100 * hi)), "n": len(b),
                            "pred": round(100 * sum(x["forecast"]["p_target"] for x in b) / len(b), 1),
                            "real": round(100 * sum(x["exit_reason"] == "Ziel" for x in b) / len(b), 1),
                            "pnl": round(sum(x["pnl"] for x in b), 2)})
    out["buckets"] = buckets
    pos = [x for x in trades if (x.get("forecast") or {}).get("avg_r") is not None and x["forecast"]["avg_r"] > 0]
    neg = [x for x in trades if (x.get("forecast") or {}).get("avg_r") is not None and x["forecast"]["avg_r"] <= 0]
    out["tm_pos"], out["tm_neg"] = stats(pos), stats(neg)
    return out




def snapshot():
    s = load(STATE, {"trades": [], "log": [], "rejected": []})
    s["stats_all"] = stats(s["trades"])
    s["konten"] = []
    for k in konten_cfg():
        ks = konto_status(s["trades"], k)
        ks["stats"] = stats([dict(x, qty=kd(x, k["name"])["qty"], pnl=kd(x, k["name"]).get("pnl"),
                                  r=kd(x, k["name"]).get("r")) for x in s["trades"] if kd(x, k["name"])])
        s["konten"].append(ks)
    s["forecast_eval"] = forecast_eval(s["trades"])
    s["now_de"] = datetime.now(DE).strftime("%d.%m.%Y %H:%M:%S")
    s["now_ny"] = now_ny().strftime("%H:%M:%S")
    s["cfg"] = CFG
    return s


def cmd_stats():
    s = snapshot()
    for ko in s["konten"]:
        print("Konto %-10s Start %.2f EUR, jetzt %.2f EUR (%+.2f %%), frei %.2f EUR"
              % (ko["name"], ko["start"], ko["equity"], ko["return_pct"], ko["cash"]))
    for label, v in [("Alle Signale", s["stats_all"])] + [("Konto " + k["name"], k["stats"]) for k in s["konten"]]:
        print("%-22s %d Trades, Gewinnquote %s %%, Ziel %d / Stop %d / Glatt %d, Netto %+.2f EUR, "
              "Profitfaktor %s" % (label, v["n"], v["winrate"], v["targets"], v["stops"], v["flat"],
                                   v["pnl"], v["pf"]))


# ------------------------------------------------------------------ dashboard
class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.startswith("/api"):
            body, ctype = json.dumps(snapshot()).encode(), "application/json"
        else:
            with open(os.path.join(BASE, "docs", "index.html"), "rb") as f:
                body, ctype = f.read(), "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)


def serve():
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "map":
        cmd_map(sys.argv[2].split(",") if len(sys.argv) > 2 else None, force="--force" in sys.argv)
    elif cmd == "check":
        ok = True
        for name, fn in (("Yahoo Kurs", lambda: yahoo_meta("TSLA")["regularMarketPrice"]),
                         ("L&S Geld/Brief", lambda: ls_quote(load(MAP, {})["TSLA"])),
                         ("Time Machine", lambda: forecast({"symbol": "TSLA", "at": "10:15 AM", "price": 400},
                                                           390, 420, now_ny() - timedelta(days=1))),
                         ("News", lambda: news_check("TSLA"))):
            try:
                r = fn()
                bad = isinstance(r, dict) and "error" in r
                print("%-15s %s %s" % (name, "FEHLER" if bad else "ok", str(r)[:150]), flush=True)
                ok = ok and not bad
            except Exception as e:
                print("%-15s FEHLER %s" % (name, e), flush=True)
                ok = False
        sys.exit(0 if ok else 1)
    elif cmd == "stats":
        cmd_stats()
    elif cmd == "serve":
        serve()
    else:
        mm = sys.argv[sys.argv.index("--max-minutes") + 1] if "--max-minutes" in sys.argv else None
        cmd_run(cloud="--cloud" in sys.argv, max_minutes=float(mm) if mm else None)
