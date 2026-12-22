#!/usr/bin/env python3
"""虚拟投资组合快照库 + 四线看板（Nodaroo 免费服务器，标准库 only）

- 每 5 分钟拉一次行情，交易时段内写入快照 CSV；同时起 HTTP 服务。
- A 股 + 基金：腾讯行情（qt.gtimg.cn，免 Key），A 股交易时段轮询。
- 币线：CoinGecko 公开 API（免 Key），24 小时轮询。
- 美股：Yahoo Finance v8 chart（免 Key），美股交易时段（北京时间 22:00–05:30）轮询。
- 配置在 config.json（GitHub 公开托管，60 秒缓存，拉不到回退本地）：
  顶层为 A 股线（holdings/watch/cash/benchmark）；lines.funds / lines.crypto /
  lines.us 为基金线、币线、美股线（持仓 + 现金 + 本金 + 基准）。
  看板每次渲染都重读配置，调仓后只改 config.json，不用改代码。
- / 看板，/health 健康检查，/data/ 快照文件，/latest.json 最新价。
"""
import csv
import json
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
SNAP_DIR = os.path.join(DATA_DIR, "snapshots")
LATEST_FILE = os.path.join(DATA_DIR, "latest.json")
CONFIG_FILE = os.path.join(BASE, "config.json")

# 自动同步源：config.json 的公开托管地址（GitHub 公开仓库 nxy1983/1，
# 2022 年旧仓库，只放这一个配置文件；内容只有虚拟持仓，无密码、无真钱信息）。
CONFIG_URL = "https://raw.githubusercontent.com/nxy1983/1/main/config.json"
_CONFIG_CACHE = {"cfg": None, "at": 0.0}


def _valid_config(cfg):
    if not (isinstance(cfg, dict)
            and isinstance(cfg.get("holdings"), list)
            and isinstance(cfg.get("watch"), list)
            and isinstance(cfg.get("cash"), (int, float))):
        return False
    lines = cfg.get("lines")
    if lines is not None and not isinstance(lines, dict):
        return False
    return True


BJ = timezone(timedelta(hours=8))
POLL_SECONDS = 300

# 面板分配的端口（Network 页上的值；2026-11-26 新服务器 SE5 已确认为 26473，旧 se4 的 25601 已失效）。
PANEL_PORT = 26473

CG_IDS = ["bitcoin", "ethereum", "binancecoin", "ripple", "solana"]
CG_SYMBOL = {"bitcoin": "BTC", "ethereum": "ETH", "binancecoin": "BNB",
             "ripple": "XRP", "solana": "SOL"}


def log(*a):
    print(datetime.now(BJ).strftime("[%H:%M:%S]"), *a, flush=True)


def load_config():
    now = time.time()
    if _CONFIG_CACHE["cfg"] is not None and now - _CONFIG_CACHE["at"] < 60:
        return _CONFIG_CACHE["cfg"]
    try:
        req = urllib.request.Request(CONFIG_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as r:
            cfg = json.loads(r.read().decode("utf-8"))
        if _valid_config(cfg):
            _CONFIG_CACHE["cfg"] = cfg
            _CONFIG_CACHE["at"] = now
            return cfg
        log("remote config invalid, fallback to local")
    except Exception as e:  # noqa: BLE001 - 远端不可用时静默回退本地
        log("remote config fetch failed, fallback to local:", repr(e))
    try:
        with open(CONFIG_FILE, encoding="utf-8") as f:
            cfg = json.load(f)
        if _valid_config(cfg):
            _CONFIG_CACHE["cfg"] = cfg
            _CONFIG_CACHE["at"] = now
            return cfg
        log("local config invalid")
    except Exception as e:  # noqa: BLE001
        log("local config load failed:", repr(e))
    if _CONFIG_CACHE["cfg"] is not None:
        return _CONFIG_CACHE["cfg"]  # 过期缓存也比崩好
    # 最后一档：最小空配置，看板降级显示，绝不 500（2026-12-15 容错补强）
    return {"holdings": [], "watch": [], "cash": 0.0,
            "benchmark": {"code": "510300", "name": "沪深300ETF"},
            "benchmark_base": 4.054, "lines": {}}


def market_prefix(code):
    return "sh" if code[0] in ("6", "9", "5") else "sz"


def all_codes(cfg):
    codes = [h["code"] for h in cfg["holdings"]]
    codes += [w["code"] for w in cfg["watch"]]
    codes.append(cfg["benchmark"]["code"])
    lines = cfg.get("lines") or {}
    funds = lines.get("funds") or {}
    for h in funds.get("holdings") or []:
        if h.get("code") and h["code"] not in codes:
            codes.append(h["code"])
    return codes


def fetch_quotes(codes):
    """腾讯行情：v_sz002042="51~华孚时尚~002042~现价~前收~今开~成交量~...~时间戳~涨跌~涨跌%~最高~最低~现价/量/额~...\""""
    qs = ",".join(market_prefix(c) + c for c in codes)
    url = "https://qt.gtimg.cn/q=" + qs
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        raw = r.read().decode("gbk", errors="replace")
    out = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("v_"):
            continue
        try:
            body = line.split("=", 1)[1].strip().strip('";')
            f = body.split("~")
            code = f[2]
            price = float(f[3])
            prev = float(f[4])
            op = float(f[5])
            vol = int(float(f[6]))
            ts = f[30]
            pct = float(f[32])
            high = float(f[33])
            low = float(f[34])
            amt = 0.0
            if len(f) > 35 and "/" in f[35]:
                amt = float(f[35].split("/")[2])
            out[code] = {
                "code": code, "name": f[1], "price": price, "prev_close": prev,
                "open": op, "high": high, "low": low, "volume": vol,
                "amount": amt, "pct": pct, "ts": ts, "source": "tencent",
            }
        except Exception as e:  # noqa: BLE001 - 单只解析失败不影响其他
            log("parse skip:", line[:60], e)
    return out


def fetch_crypto():
    """CoinGecko 公开 API（免 Key）：现价 + 24 小时涨跌。prev_close 由 24h 涨跌倒推，
    故币线当日盈亏口径为“近 24 小时”，与台账 15:40 快照口径略有差异，看板注明。"""
    url = ("https://api.coingecko.com/api/v3/simple/price?ids="
           + ",".join(CG_IDS)
           + "&vs_currencies=usd&include_24hr_change=true")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        d = json.loads(r.read().decode("utf-8"))
    now = datetime.now(BJ).strftime("%Y%m%d%H%M%S")
    out = {}
    for cid, sym in CG_SYMBOL.items():
        v = d.get(cid)
        if not v or "usd" not in v:
            continue
        price = float(v["usd"])
        chg = float(v.get("usd_24h_change") or 0.0)
        prev = price / (1 + chg / 100.0) if chg > -100 else price
        out[sym] = {"code": sym, "name": sym, "price": price, "prev_close": prev,
                    "open": prev, "high": price, "low": price, "volume": 0,
                    "amount": 0.0, "pct": chg, "ts": now, "source": "coingecko"}
    return out


def fetch_us(symbols):
    """Yahoo Finance v8 chart（免 Key）：regularMarketPrice 为现价（盘后为收盘价），
    previousClose 为前收。逐只拉，失败跳过不影响其他。"""
    out = {}
    now = datetime.now(BJ).strftime("%Y%m%d%H%M%S")
    for sym in symbols:
        try:
            url = ("https://query1.finance.yahoo.com/v8/finance/chart/%s"
                   "?range=1d&interval=1m" % sym)
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                d = json.loads(r.read().decode("utf-8"))
            m = d["chart"]["result"][0]["meta"]
            price = float(m["regularMarketPrice"])
            prev = float(m.get("previousClose") or m.get("chartPreviousClose") or price)
            pct = (price / prev - 1) * 100 if prev else 0.0
            out[sym] = {"code": sym, "name": sym, "price": price, "prev_close": prev,
                        "open": prev, "high": price, "low": price, "volume": 0,
                        "amount": 0.0, "pct": pct, "ts": now, "source": "yahoo"}
        except Exception as e:  # noqa: BLE001
            log("yahoo skip:", sym, repr(e))
    return out


def us_symbols(cfg):
    lines = cfg.get("lines") or {}
    us = lines.get("us") or {}
    # 容忍两种字段名：持仓用 symbol，旧 config 曾用 code（2026-12-03 看板 500 就是因此）。
    syms = [h.get("symbol") or h.get("code")
            for h in us.get("holdings") or []
            if h.get("symbol") or h.get("code")]
    bench = (us.get("benchmark") or {}).get("code")
    if bench and bench not in syms:
        syms.append(bench)
    return syms


def in_market_hours(now):
    if now.weekday() >= 5:
        return False
    t = now.strftime("%H:%M")
    return ("09:25" <= t <= "11:35") or ("12:55" <= t <= "15:05")


def in_us_hours(now):
    # 美股交易时段（冬令时 EST）：北京时间 22:30–05:00；前后各放宽半小时。
    t = now.strftime("%H:%M")
    return t >= "22:00" or t <= "05:30"


def load_latest():
    try:
        with open(LATEST_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_latest(d):
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = LATEST_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, LATEST_FILE)


def append_snapshot(now, quotes):
    """只写报价时间戳变了的票（休市/无新成交时不写脏数据）。返回写入行数。"""
    latest = load_latest()
    rows = []
    for code, q in quotes.items():
        if not q.get("ts"):
            continue
        if latest.get(code, {}).get("ts") == q["ts"]:
            continue
        rows.append(q)
    if not rows:
        return 0
    os.makedirs(SNAP_DIR, exist_ok=True)
    path = os.path.join(SNAP_DIR, now.strftime("%Y-%m-%d") + ".csv")
    new_file = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["date", "time", "code", "name", "price", "prev_close",
                        "open", "high", "low", "volume", "amount", "pct"])
        for q in rows:
            ts = q["ts"]
            w.writerow([ts[:4] + "-" + ts[4:6] + "-" + ts[6:8],
                        ts[8:10] + ":" + ts[10:12] + ":" + ts[12:14],
                        q["code"], q["name"], q["price"], q["prev_close"],
                        q["open"], q["high"], q["low"], q["volume"],
                        q["amount"], q["pct"]])
    for q in rows:
        latest[q["code"]] = q
    save_latest(latest)
    return len(rows)


def poller():
    while True:
        try:
            cfg = load_config()
            now = datetime.now(BJ)
            if in_market_hours(now):
                quotes = fetch_quotes(all_codes(cfg))
                n = append_snapshot(now, quotes)
                log("snapshot ok, wrote", n, "rows, codes", len(quotes))
            else:
                log("outside A-share market hours, skip tencent")
            latest = load_latest()
            changed = False
            try:
                cq = fetch_crypto()
                latest.update(cq)
                changed = True
                log("crypto ok, codes", len(cq))
            except Exception as e:  # noqa: BLE001
                log("crypto error:", repr(e))
            if in_us_hours(now):
                syms = us_symbols(cfg)
                if syms:
                    uq = fetch_us(syms)
                    latest.update(uq)
                    changed = True
                    log("us ok, codes", len(uq))
            if changed:
                save_latest(latest)
        except Exception as e:  # noqa: BLE001 - 轮询永不退出
            log("poll error:", repr(e))
        time.sleep(POLL_SECONDS)


def fmt_ts(ts):
    if not ts or len(ts) < 14:
        return "暂无"
    return "{}-{}-{} {}:{}:{}".format(
        ts[:4], ts[4:6], ts[6:8], ts[8:10], ts[10:12], ts[12:14])


def fmt_money(v, currency):
    if currency == "CNY":
        return "¥{:.2f}".format(v)
    if currency == "USDT":
        return "{:.2f} USDT".format(v)
    return "${:.2f}".format(v)


def compute_line(holdings, cash, principal, quotes):
    """算一条线的总值、当日盈亏、累计盈亏与持仓行。
    holdings: 每只 {key, name, qty, buy, stop, target, trailing}。
    quotes: key -> {price, prev_close, pct, ts}。返回 dict。"""
    total = cash
    day_pnl = 0.0
    rows = ""
    last_ts = ""
    for h in holdings:
        qq = quotes.get(h["key"])
        if h.get("qty") is None or h.get("buy") is None:
            rows += ("<tr><td>{key}</td><td>{name}</td>"
                     "<td colspan='8'>配置字段缺失（数量/买入价）</td></tr>").format(**h)
            continue
        if not qq:
            rows += ("<tr><td>{key}</td><td>{name}</td>"
                     "<td colspan='8'>暂无快照</td></tr>").format(**h)
            continue
        price = qq["price"]
        value = price * h["qty"]
        pnl = value - h["buy"] * h["qty"]
        total += value
        day_pnl += (price - qq["prev_close"]) * h["qty"]
        if qq.get("ts", "") > last_ts:
            last_ts = qq["ts"]
        target = h.get("target")
        trailing = h.get("trailing")
        stop = h.get("stop")
        if target is not None and price >= target:
            status = "到目标价"
        elif stop is not None and price < stop:
            status = "破止损"
        elif trailing is not None and price < trailing:
            status = "破移动止盈"
        else:
            status = "持有"
        f2 = lambda v: "{:.2f}".format(v) if v is not None else "—"
        f4 = lambda v: "{:.4f}".format(v) if v is not None else "—"
        price_fmt = f4(price) if price < 1 else f2(price)
        buy_fmt = f4(h["buy"]) if h["buy"] < 1 else f2(h["buy"])
        rows += (
            "<tr><td>{key}</td><td>{name}</td><td>{buy}</td>"
            "<td>{price}</td><td>{pct:+.2f}%</td><td>{value:.2f}</td>"
            "<td>{pnl:+.2f}</td><td>{target}</td><td>{trailing}</td>"
            "<td>{stop}</td><td>{status}</td></tr>"
        ).format(key=h["key"], name=h["name"], buy=buy_fmt, price=price_fmt,
                 pct=qq["pct"], value=value, pnl=pnl, target=f2(target),
                 trailing=f2(trailing), stop=f2(stop), status=status)
    return {"total": total, "day_pnl": day_pnl,
            "total_pnl": total - principal, "rows": rows, "last_ts": last_ts}


def render_dashboard():
    cfg = load_config()
    latest = load_latest()
    cash = cfg.get("cash", 0.0)
    bench_base = cfg.get("benchmark_base", 4.054)
    lines = cfg.get("lines") or {}

    # ---- A 股线（顶层字段，沿用旧口径）----
    a_hold = [{"key": h.get("code") or h.get("symbol"), "name": h.get("name",""), "qty": h.get("shares") if h.get("shares") is not None else h.get("amount"),
               "buy": h.get("buy"), "stop": h.get("stop"),
               "target": h.get("target"), "trailing": h.get("trailing")}
              for h in cfg["holdings"]]
    a = compute_line(a_hold, cash, 10000.0, latest)
    a_day = a["day_pnl"]

    bq = latest.get(cfg["benchmark"]["code"])
    if bq:
        bench_txt = "{:.3f}（{:+.2f}%）".format(bq["price"], bq["pct"])
        bench_vs = (bq["price"] - bench_base) / bench_base * 100
        bench_vs_txt = "自 11-16 起 {:+.2f}%".format(bench_vs)
        excess = (a["total"] - 10000) / 100 - bench_vs
        excess_txt = "跑赢基准 {:+.2f} 个百分点".format(excess)
    else:
        bench_txt = "暂无快照"
        bench_vs_txt = ""
        excess_txt = ""

    watch_rows = ""
    for w in cfg["watch"]:
        qq = latest.get(w["code"])
        if not qq:
            watch_rows += ("<tr><td>{code}</td><td>{name}</td>"
                           "<td colspan='3'>暂无快照</td></tr>").format(**w)
            continue
        watch_rows += (
            "<tr><td>{code}</td><td>{name}</td><td>{price:.2f}</td>"
            "<td>{pct:+.2f}%</td><td>{prev:.2f}</td></tr>"
        ).format(code=w["code"], name=w["name"], price=qq["price"],
                 pct=qq["pct"], prev=qq["prev_close"])

    # ---- 基金线 ----
    funds = lines.get("funds") or {}
    f_hold = [{"key": h.get("code") or h.get("symbol"), "name": h.get("name",""), "qty": h.get("shares") if h.get("shares") is not None else h.get("amount"),
               "buy": h.get("buy"), "stop": h.get("stop"),
               "target": h.get("target"), "trailing": h.get("trailing")}
              for h in funds.get("holdings") or []]
    f = compute_line(f_hold, funds.get("cash", 0.0),
                     funds.get("principal", 10000.0), latest)
    f_bench = (funds.get("benchmark") or {})
    f_bq = latest.get(f_bench.get("code", "510300"))
    if f_bq and f_bench.get("base"):
        f_bench_vs = (f_bq["price"] - f_bench["base"]) / f_bench["base"] * 100
        f_bench_txt = "基准 510300 自 11-27 起 {:+.2f}%".format(f_bench_vs)
        f_excess = (f["total"] - funds.get("principal", 10000.0)) / 100 - f_bench_vs
        f_excess_txt = "跑赢基准 {:+.2f} 个百分点".format(f_excess)
    else:
        f_bench_txt = ""
        f_excess_txt = ""

    # ---- 币线 ----
    crypto = lines.get("crypto") or {}
    # 容忍两种字段名：持仓用 symbol/amount，旧写法曾用 code/shares
    # （2026-12-08 看板 500 就是因此：12-07 买入 BTC 时写成 code/shares）。
    c_hold = [{"key": h.get("symbol") or h.get("code"), "name": h.get("name",""),
               "qty": h.get("amount") if h.get("amount") is not None else h.get("shares"),
               "buy": h.get("buy"), "stop": h.get("stop"),
               "target": h.get("target"), "trailing": h.get("trailing")}
              for h in crypto.get("holdings") or []
              if h.get("symbol") or h.get("code")]
    c = compute_line(c_hold, crypto.get("cash", 0.0),
                     crypto.get("principal", 0.0) or 1.0, latest)
    c_fx = crypto.get("fx_locked") or 0.0
    c_total_cny = "（¥{:.2f}）".format(c["total"] * c_fx) if c_fx else ""
    c_day_cny = "（¥{:+.2f}）".format(c["day_pnl"] * c_fx) if c_fx else ""
    c_pnl_cny = "（¥{:+.2f}）".format(c["total_pnl"] * c_fx) if c_fx else ""

    # ---- 美股线 ----
    us = lines.get("us") or {}
    u_hold = [{"key": h.get("symbol") or h.get("code"), "name": h.get("name",""), "qty": h.get("shares") if h.get("shares") is not None else h.get("amount"),
               "buy": h.get("buy"), "stop": h.get("stop"),
               "target": h.get("target"), "trailing": h.get("trailing")}
              for h in us.get("holdings") or []]
    # 注意：美股持仓键名用 symbol（A 股/基金用 code）；app.py 已容忍两种写法，但写 config 时一律用 symbol。
    u_principal_usd = us.get("principal_usd") or 0.0
    u = compute_line(u_hold, us.get("cash", 0.0), u_principal_usd or 1.0, latest)
    u_fx = us.get("fx_locked") or 0.0
    u_total_cny = "（¥{:.2f}）".format(u["total"] * u_fx) if u_fx else ""
    u_day_cny = "（¥{:+.2f}）".format(u["day_pnl"] * u_fx) if u_fx else ""
    u_pnl_cny = "（¥{:+.2f}）".format(u["total_pnl"] * u_fx) if u_fx else ""
    u_bench = (us.get("benchmark") or {})
    u_bq = latest.get(u_bench.get("code", "QQQ"))
    if u_bq and u_bench.get("base"):
        u_bench_vs = (u_bq["price"] - u_bench["base"]) / u_bench["base"] * 100
        u_bench_txt = "基准 QQQ 自建仓日起 {:+.2f}%".format(u_bench_vs)
        u_excess = ((u["total"] - u_principal_usd) / u_principal_usd * 100
                    - u_bench_vs) if u_principal_usd else 0.0
        u_excess_txt = "跑赢基准 {:+.2f} 个百分点".format(u_excess)
    else:
        u_bench_txt = "基准 QQQ：待建仓日收盘后确定"
        u_excess_txt = ""

    def summary_row(name, total_txt, day_txt, pnl_txt, pct_txt, extra):
        return ("<tr><td>{}</td><td>{}</td><td>{}</td><td>{}</td>"
                "<td>{}</td><td>{}</td></tr>").format(
                    name, total_txt, day_txt, pnl_txt, pct_txt, extra)

    a_pct = (a["total"] - 10000) / 100
    f_pct = (f["total"] - funds.get("principal", 10000.0)) / 100
    c_pct = (c["total_pnl"] / (crypto.get("principal") or 1.0)) * 100
    u_pct = ((u["total"] - u_principal_usd) / u_principal_usd * 100
             if u_principal_usd else 0.0)
    summary_rows = ""
    summary_rows += summary_row(
        "A 股线", "¥{:.2f}".format(a["total"]),
        "¥{:+.2f}".format(a_day), "¥{:+.2f}".format(a["total_pnl"]),
        "{:+.2f}%".format(a_pct), excess_txt)
    summary_rows += summary_row(
        "基金线", "¥{:.2f}".format(f["total"]),
        "¥{:+.2f}".format(f["day_pnl"]), "¥{:+.2f}".format(f["total_pnl"]),
        "{:+.2f}%".format(f_pct), f_excess_txt)
    summary_rows += summary_row(
        "币线", "{:.2f} USDT {}".format(c["total"], c_total_cny),
        "{:+.2f} USDT {}".format(c["day_pnl"], c_day_cny),
        "{:+.2f} USDT {}".format(c["total_pnl"], c_pnl_cny),
        "{:+.2f}%".format(c_pct), "当日为近 24 小时口径")
    if u_hold:
        summary_rows += summary_row(
            "美股线", "${:.2f} {}".format(u["total"], u_total_cny),
            "${:+.2f} {}".format(u["day_pnl"], u_day_cny),
            "${:+.2f} {}".format(u["total_pnl"], u_pnl_cny),
            "{:+.2f}%".format(u_pct), u_excess_txt)
    else:
        summary_rows += summary_row(
            "美股线", "待建仓", "—", "—", "—",
            us.get("note", "首批今晚美股开盘建仓"))

    us_section = ""
    if u_hold:
        us_section = """
<h2>美股线</h2>
<p>总值：<b>{u_total}</b> {u_total_cny} &nbsp; 现金：${u_cash:.2f} &nbsp;
当日盈亏：<b>${u_day:+.2f}</b> {u_day_cny} &nbsp;
累计盈亏：<b>${u_pnl:+.2f}</b> {u_pnl_cny}（{u_pct:+.2f}%）&nbsp; 更新：{u_ts}</p>
<p>{u_bench_txt} &nbsp; {u_excess_txt}</p>
<table><tr><th>代码</th><th>名称</th><th>买入价</th><th>现价</th><th>当日</th>
<th>市值</th><th>盈亏</th><th>目标价</th><th>移动止盈</th><th>止损价</th><th>状态</th></tr>
{u_rows}</table>""".format(
            u_total=u["total"], u_total_cny=u_total_cny, u_cash=us.get("cash", 0.0),
            u_day=u["day_pnl"], u_day_cny=u_day_cny, u_pnl=u["total_pnl"],
            u_pnl_cny=u_pnl_cny, u_pct=u_pct, u_ts=fmt_ts(u["last_ts"]),
            u_bench_txt=u_bench_txt, u_excess_txt=u_excess_txt, u_rows=u["rows"])
    else:
        us_section = """
<h2>美股线</h2>
<p>{us_note}</p>""".format(us_note=us.get("note", "待建仓"))

    return """<!DOCTYPE html><html lang="zh-CN"><head><meta charset="utf-8">
<meta http-equiv="refresh" content="60">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>虚拟投资四线看板</title>
<style>
body{{font-family:sans-serif;margin:16px;color:#222}}
h1{{font-size:20px}}h2{{font-size:16px;margin-top:24px}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{border:1px solid #ccc;padding:6px 8px;text-align:right}}
th:first-child,td:first-child,th:nth-child(2),td:nth-child(2){{text-align:left}}
th{{background:#f0f0f0}} .up{{color:#c00}} .down{{color:#090}}
.small{{color:#666;font-size:12px}}
</style></head><body>
<h1>虚拟投资四线看板</h1>
<p class="small">A 股快照时间：{a_ts}（每 5 分钟，交易时段）</p>
<h2>四线总览</h2>
<table><tr><th>线</th><th>总值</th><th>当日盈亏</th><th>累计盈亏</th><th>累计收益率</th><th>备注</th></tr>
{summary_rows}</table>

<h2>A 股线</h2>
<p>组合总值：<b>{a_total:.2f}</b> 元 &nbsp; 现金：{cash:.2f} 元 &nbsp;
当日盈亏：<b>{a_day:+.2f}</b> 元 &nbsp;
累计盈亏：<b>{a_pnl:+.2f}</b> 元（{a_pct:+.2f}%）</p>
<p>基准 510300：{bench_txt} {bench_vs_txt} &nbsp; {excess_txt}</p>
<table><tr><th>代码</th><th>名称</th><th>买入价</th><th>现价</th><th>当日</th>
<th>市值</th><th>盈亏</th><th>目标价</th><th>移动止盈</th><th>止损价</th><th>状态</th></tr>
{a_rows}</table>
<h3>观察池</h3>
<table><tr><th>代码</th><th>名称</th><th>现价</th><th>当日</th><th>前收</th></tr>
{watch_rows}</table>

<h2>基金线</h2>
<p>组合总值：<b>{f_total:.2f}</b> 元 &nbsp; 现金：{f_cash:.2f} 元 &nbsp;
当日盈亏：<b>{f_day:+.2f}</b> 元 &nbsp;
累计盈亏：<b>{f_pnl:+.2f}</b> 元（{f_pct:+.2f}%）&nbsp; 更新：{f_ts}</p>
<p>{f_bench_txt} &nbsp; {f_excess_txt}</p>
<table><tr><th>代码</th><th>名称</th><th>买入价</th><th>现价</th><th>当日</th>
<th>市值</th><th>盈亏</th><th>目标价</th><th>移动止盈</th><th>止损价</th><th>状态</th></tr>
{f_rows}</table>

<h2>币线</h2>
<p>组合总值：<b>{c_total:.2f} USDT</b> {c_total_cny} &nbsp; 现金：{c_cash:.2f} USDT &nbsp;
当日盈亏（近 24 小时）：<b>{c_day:+.2f} USDT</b> {c_day_cny} &nbsp;
累计盈亏：<b>{c_pnl:+.2f} USDT</b> {c_pnl_cny}（{c_pct:+.2f}%）&nbsp; 更新：{c_ts}</p>
<table><tr><th>代码</th><th>名称</th><th>买入价</th><th>现价</th><th>24h</th>
<th>市值</th><th>盈亏</th><th>目标价</th><th>移动止盈</th><th>止损价</th><th>状态</th></tr>
{c_rows}</table>

{us_section}

<p class="small">数据来源：A 股/基金为腾讯行情快照（每 5 分钟，交易时段）；
币线为 CoinGecko 公开 API（每 5 分钟，24 小时）；美股为 Yahoo Finance（美股交易时段）。
看板价格仅供参考，台账以同花顺/Finnhub 收盘价为准；币线当日盈亏为近 24 小时口径，
与台账 15:40 快照口径略有差异。状态按收盘价判定（规则 20），盘中仅供参考。
虚拟资金模拟，不涉及真实交易。
快照文件：<a href="/data/">/data/</a> &nbsp; 健康检查：<a href="/health">/health</a></p>
</body></html>""".format(
        a_ts=fmt_ts(a["last_ts"]), summary_rows=summary_rows,
        a_total=a["total"], cash=cash, a_day=a_day, a_pnl=a["total_pnl"],
        a_pct=a_pct, bench_txt=bench_txt, bench_vs_txt=bench_vs_txt,
        excess_txt=excess_txt, a_rows=a["rows"], watch_rows=watch_rows,
        f_total=f["total"], f_cash=funds.get("cash", 0.0), f_day=f["day_pnl"],
        f_pnl=f["total_pnl"], f_pct=f_pct, f_ts=fmt_ts(f["last_ts"]),
        f_bench_txt=f_bench_txt, f_excess_txt=f_excess_txt, f_rows=f["rows"],
        c_total=c["total"], c_total_cny=c_total_cny, c_cash=crypto.get("cash", 0.0),
        c_day=c["day_pnl"], c_day_cny=c_day_cny, c_pnl=c["total_pnl"],
        c_pnl_cny=c_pnl_cny, c_pct=c_pct, c_ts=fmt_ts(c["last_ts"]),
        c_rows=c["rows"], us_section=us_section)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 - BaseHTTPRequestHandler 命名
        try:
            if self.path in ("/", "/index.html"):
                try:
                    body = render_dashboard().encode("utf-8")
                except Exception as e:  # noqa: BLE001 - 渲染失败降级，绝不整站 500
                    log("render error, degraded page:", repr(e))
                    latest = load_latest()
                    last_ts = max((v.get("ts", "") for v in latest.values()),
                                  default="")
                    body = ("<!DOCTYPE html><html lang='zh-CN'><head>"
                            "<meta charset='utf-8'>"
                            "<meta http-equiv='refresh' content='60'>"
                            "<title>虚拟投资四线看板</title></head><body>"
                            "<h1>虚拟投资四线看板</h1>"
                            "<p>看板渲染暂时异常，已自动降级，60 秒后重试。</p>"
                            "<p>最新快照时间：{}，已缓存 {} 只报价。</p>"
                            "<p><a href='/health'>/health</a> · "
                            "<a href='/latest.json'>/latest.json</a></p>"
                            "</body></html>").format(
                                fmt_ts(last_ts), len(latest)).encode("utf-8")
                self._send(200, "text/html; charset=utf-8", body)
            elif self.path == "/health":
                latest = load_latest()
                by_src = {}
                for v in latest.values():
                    by_src[v.get("source", "?")] = by_src.get(v.get("source", "?"), 0) + 1
                last_ts = max((v.get("ts", "") for v in latest.values()), default="")
                body = json.dumps({"ok": True, "codes": len(latest),
                                   "by_source": by_src,
                                   "last_snapshot": last_ts},
                                  ensure_ascii=False).encode("utf-8")
                self._send(200, "application/json", body)
            elif self.path == "/latest.json":
                latest = load_latest()
                body = json.dumps(latest, ensure_ascii=False).encode("utf-8")
                self._send(200, "application/json", body)
            elif self.path == "/data/" or self.path == "/data":
                files = sorted(os.listdir(SNAP_DIR)) if os.path.isdir(SNAP_DIR) else []
                items = "".join(
                    '<li><a href="/data/{f}">{f}</a></li>'.format(f=f) for f in files)
                body = ("<html><body><h1>快照文件</h1><ul>" + items +
                        "</ul></body></html>").encode("utf-8")
                self._send(200, "text/html; charset=utf-8", body)
            elif self.path.startswith("/data/") and ".." not in self.path:
                name = self.path[len("/data/"):]
                path = os.path.join(SNAP_DIR, name)
                if os.path.isfile(path) and name.endswith(".csv"):
                    with open(path, "rb") as f:
                        self._send(200, "text/csv", f.read())
                else:
                    self._send(404, "text/plain", b"not found")
            else:
                self._send(404, "text/plain", b"not found")
        except Exception as e:  # noqa: BLE001
            log("http error:", repr(e))
            try:
                self._send(500, "text/plain", b"error")
            except Exception:
                pass

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # noqa: N802 - 保持控制台干净
        pass


def main():
    os.makedirs(SNAP_DIR, exist_ok=True)
    cfg = load_config()
    log("config loaded: holdings", len(cfg["holdings"]),
        "watch", len(cfg["watch"]), "cash", cfg.get("cash"),
        "lines", list((cfg.get("lines") or {}).keys()))
    # 先开 HTTP 服务再拉行情：价格源慢/挂不能拖住看板打开
    # （2026-12-15 修复：旧版启动先同步拉三源，超时叠加可达数分钟整站打不开）。
    def first_fetch():
        try:
            quotes = fetch_quotes(all_codes(cfg))
            n = append_snapshot(datetime.now(BJ), quotes)
            log("first fetch ok, wrote", n, "rows, codes", len(quotes))
        except Exception as e:  # noqa: BLE001
            log("first fetch error:", repr(e))
        try:
            latest = load_latest()
            latest.update(fetch_crypto())
            syms = us_symbols(cfg)
            if syms:
                latest.update(fetch_us(syms))
            save_latest(latest)
            log("first crypto/us fetch ok")
        except Exception as e:  # noqa: BLE001
            log("first crypto/us fetch error:", repr(e))

    threading.Thread(target=first_fetch, daemon=True).start()
    threading.Thread(target=poller, daemon=True).start()
    port = int(os.environ.get("PORT") or os.environ.get("SERVER_PORT") or PANEL_PORT)
    log("serving on 0.0.0.0:%d" % port)
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
