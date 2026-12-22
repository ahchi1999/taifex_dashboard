# -*- coding: utf-8 -*-
"""台指期看盤儀表板：GitHub Actions 每天執行的抓資料程式。

只讀公開網站（期交所、證交所、Yahoo Finance、FRED、Google 新聞 RSS），不登入、不下單。
輸出到 docs/data/：
  indicators.json  13 項多空訊號與綜合分數
  signals.json     回測選出的三個訊號（P/C、60 日線、VIX 衝上 30）
  futures.json     微台各月份日盤＋最近一次夜盤
  details.json     各指標點開後的細項
  history.json     各指標每日數值（累積，最多 KEEP_DAYS 天）
  events.json      接下來的事件（events.csv 手動維護＋自動算結算日）
  news.json        自動摘要＋新聞標題
  run.json         這次執行時間與失敗項目
抓不到的項目沿用上次的值並保留舊日期，不會亂填數字。
"""
import csv
import io
import json
import re
import traceback
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import requests

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "docs" / "data"
TPE = timezone(timedelta(hours=8))
NOW = datetime.now(TPE)
TODAY = NOW.date()
KEEP_DAYS = 250
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}
S = requests.Session()
S.headers.update(UA)
LOG, FAIL = [], []


def log(msg):
    line = f"{datetime.now(TPE):%H:%M:%S} {msg}"
    LOG.append(line)
    print(line, flush=True)


def safe(name, fn, default=None):
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        FAIL.append(f"{name}：{e.__class__.__name__} {str(e)[:160]}")
        log(f"[失敗] {name}：{e.__class__.__name__} {e}")
        traceback.print_exc()
        return default


def num(x):
    if x is None:
        return None
    if isinstance(x, (int, float)):
        return float(x)
    s = str(x).strip().replace(",", "").replace("▲", "").replace("+", "").replace("▼", "-").replace("X", "")
    if s in ("", "-", "--", "—", "."):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def r2(x, n=2):
    return None if x is None else round(x, n)


def iso(s):
    """'2026/12/18' 或 '115/12/18' → '2026-12-18'"""
    y, m, d = re.split(r"[/-]", str(s).strip())[:3]
    y = int(y)
    if y < 1911:
        y += 1911
    return f"{y:04d}-{int(m):02d}-{int(d):02d}"


# ---------------- 期交所 ----------------
TAIFEX = "https://www.taifex.com.tw"


def month_ranges(days):
    """期交所下載一次只能查同一個月，所以拆開。"""
    start, end = TODAY - timedelta(days=days), TODAY
    out, s = [], start
    while s <= end:
        e = min((s.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1), end)
        out.append((s, e))
        s = e + timedelta(days=1)
    return out


def taifex_csv(path, extra, days=10):
    rows = []
    for s, e in month_ranges(days):
        r = S.post(TAIFEX + path, data={**extra, "queryStartDate": s.strftime("%Y/%m/%d"), "queryEndDate": e.strftime("%Y/%m/%d")}, timeout=60)
        r.raise_for_status()
        text = r.content.decode("cp950", errors="replace")
        lines = [row for row in csv.reader(io.StringIO(text)) if any(c.strip() for c in row)]
        if len(lines) < 2:
            continue
        head = [h.strip() for h in lines[0]]
        if len(head) < 3:
            log(f"{path} {s}~{e} 不是 CSV：{text[:120]!r}")
            continue
        for row in lines[1:]:
            rows.append({head[i]: row[i].strip() for i in range(min(len(head), len(row)))})
    return rows


def col(row, *keys):
    for k in row:
        if all(key in k for key in keys):
            return row[k]
    return None


def get_futures():
    """微台各月份日盤與最近一次夜盤；全市場未平倉給散戶多空比用。"""
    for cid in ("TMF", "TX"):
        rows = taifex_csv("/cht/3/futDataDown", {"down_type": "1", "commodity_id": cid})
        rows = [r for r in rows if (col(r, "契約") or "").strip() == cid]
        months = [r for r in rows if re.fullmatch(r"\d{6}", (col(r, "到期月份") or "").strip())]
        if months:
            break
    else:
        raise RuntimeError("期交所行情沒有資料")
    day = [r for r in months if "一般" in (col(r, "交易時段") or "")]
    night = [r for r in months if "盤後" in (col(r, "交易時段") or "")]
    day_date = max(col(r, "交易日期") for r in day)
    day = [r for r in day if col(r, "交易日期") == day_date]
    near = max(day, key=lambda r: num(col(r, "未沖銷")) or 0)
    out = []
    for r in sorted(day, key=lambda r: col(r, "到期月份")):
        out.append(dict(date=iso(day_date), month=col(r, "到期月份").strip(), session="日盤", open=num(col(r, "開盤")), high=num(col(r, "最高")),
                        low=num(col(r, "最低")), close=num(col(r, "收盤")), chg=num(col(r, "漲跌價")), volume=num(col(r, "成交量")),
                        settle=num(col(r, "結算價")), oi=num(col(r, "未沖銷")), slot="日盤近月" if r is near else "", note=""))
    night_info = None
    if night:
        n_date = max(col(r, "交易日期") for r in night)
        r = max((x for x in night if col(x, "交易日期") == n_date), key=lambda x: num(col(x, "成交量")) or 0)
        out.append(dict(date=iso(n_date), month=col(r, "到期月份").strip(), session="夜盤", open=num(col(r, "開盤")), high=num(col(r, "最高")),
                        low=num(col(r, "最低")), close=num(col(r, "收盤")), chg=num(col(r, "漲跌價")), volume=num(col(r, "成交量")),
                        settle=None, oi=None, slot="夜盤近月", note=f"{iso(n_date)} 盤後時段（到隔天 05:00）"))
        night_info = (num(col(r, "收盤")), num(col(r, "漲跌價")), iso(n_date))
    total_oi = sum(num(col(r, "未沖銷")) or 0 for r in day)
    log(f"期貨行情 {cid}：日盤 {day_date}，{len(day)} 個月份")
    return cid, iso(day_date), out, near, night_info, total_oi


CONTRACTS = (("臺股期貨", "大台"), ("小型臺指期貨", "小台"), ("微型臺指期貨", "微台"))


def inst_rows_taifex():
    rows = []
    for cid in ("TXF", "MXF", "TMF"):
        rows += taifex_csv("/cht/3/futContractsDateDown", {"commodityId": cid}, days=12)
    if not rows:
        raise RuntimeError("期交所三大法人下載沒有資料")
    out = []
    for r in rows:
        out.append(dict(date=iso(col(r, "日期")), name=(col(r, "商品名稱") or "").strip(), who=(col(r, "身份別") or "").strip(),
                        long=num(col(r, "多方未平倉口數")), short=num(col(r, "空方未平倉口數")), net=num(col(r, "多空未平倉口數淨額"))))
    return out


FINMIND_NAMES = {"TX": "臺股期貨", "MTX": "小型臺指期貨", "TMF": "微型臺指期貨"}
FINMIND_WHO = {"外資": "外資", "Foreign": "外資", "投信": "投信", "Investment": "投信", "自營": "自營商", "Dealer": "自營商"}


def inst_rows_finmind():
    out = []
    start = (TODAY - timedelta(days=14)).isoformat()
    for fid, name in FINMIND_NAMES.items():
        r = S.get("https://api.finmindtrade.com/api/v4/data", params={"dataset": "TaiwanFuturesInstitutionalInvestors", "data_id": fid,
                                                                      "start_date": start, "end_date": TODAY.isoformat()}, timeout=60)
        r.raise_for_status()
        for x in r.json().get("data") or []:
            who = next((v for k, v in FINMIND_WHO.items() if k in str(x["institutional_investors"])), None)
            if not who:
                continue
            lo, sh = x["long_open_interest_balance_volume"], x["short_open_interest_balance_volume"]
            out.append(dict(date=x["date"], name=name, who=who, long=lo, short=sh, net=lo - sh))
    if not out:
        raise RuntimeError("FinMind 三大法人也沒有資料")
    return out


def get_institutional():
    try:
        rows, src = inst_rows_taifex(), "期交所"
    except Exception as e:  # noqa: BLE001
        log(f"期交所三大法人失敗（{e}），改用 FinMind")
        rows, src = inst_rows_finmind(), "FinMind"

    def series(name, who):
        return sorted([r for r in rows if r["name"] == name and r["who"].startswith(who)], key=lambda r: r["date"])

    fx = series("臺股期貨", "外資")
    last, prev = fx[-1], fx[-2]
    d = last["date"]
    f_net, f_chg = last["net"], last["net"] - prev["net"]
    det, tmf_net = [], 0.0
    for name, short in CONTRACTS:
        for who in ("外資", "投信", "自營商"):
            rs = series(name, who)
            cur = [r for r in rs if r["date"] == d]
            if not cur:
                continue
            r = cur[-1]
            p = [x for x in rs if x["date"] < d]
            chg = r["net"] - p[-1]["net"] if p else None
            det.append(dict(id="foi", group=f"{short}未平倉", item=who, long=r["long"], short=r["short"], value=r["net"], unit="口",
                            note="" if chg is None else f"較前日 {chg:+,.0f} 口", asof=d))
            if short == "微台":
                tmf_net += r["net"] or 0
    log(f"三大法人期貨：{d}（{src}）")
    return d, int(f_net), int(f_chg), tmf_net, det


def get_pc():
    rows = taifex_csv("/cht/3/pcRatioDown", {})
    rows.sort(key=lambda r: iso(col(r, "日期")))
    r = rows[-1]
    d = iso(col(r, "日期"))
    det = [dict(id="pc", group="臺指選擇權", item=k, long=None, short=None, value=num(col(r, *keys)), unit=u, note=n, asof=d)
           for k, keys, u, n in (("賣權未平倉", ("賣權未平倉",), "口", ""), ("買權未平倉", ("買權未平倉",), "口", ""),
                                 ("未平倉比", ("未平倉量比率",), "%", "賣權 ÷ 買權"), ("賣權成交量", ("賣權成交量",), "口", ""),
                                 ("買權成交量", ("買權成交量",), "口", ""), ("成交量比", ("成交量比率",), "%", "賣權 ÷ 買權"))]
    log(f"P/C 比：{d}")
    return d, num(col(r, "未平倉量比率")), num(col(r, "成交量比率")), det


def get_top10():
    rows = taifex_csv("/cht/3/largeTraderFutDown", {})
    rs = [r for r in rows if (col(r, "商品") or "").strip() in ("TX", "臺股期貨") and (col(r, "到期月份") or "").strip() == "999999"
          and (col(r, "交易人類別") or "").strip() == "0"]
    if not rs:
        raise RuntimeError("前十大交易人欄位對不上：" + ",".join(list(rows[0].keys())[:12]) if rows else "沒有資料")
    rs.sort(key=lambda r: col(r, "日期"))
    r = rs[-1]
    buy = num(col(r, "前十大", "買")) or num(col(r, "十大", "買"))
    sell = num(col(r, "前十大", "賣")) or num(col(r, "十大", "賣"))
    d = iso(col(r, "日期"))
    log(f"前十大交易人：{d}")
    det = [dict(id="top10", group="所有月份", item="前十大交易人", long=buy, short=sell, value=buy - sell, unit="口", note="", asof=d)]
    return d, int(buy - sell), det


def get_max_oi_strikes():
    rows = taifex_csv("/cht/3/optDataDown", {"down_type": "1", "commodity_id": "TXO"}, days=4)
    rows = [r for r in rows if "一般" in (col(r, "交易時段") or "") and re.fullmatch(r"\d{6}", (col(r, "到期月份") or "").strip())]
    d = max(col(r, "交易日期") for r in rows)
    rows = [r for r in rows if col(r, "交易日期") == d]
    near = min(col(r, "到期月份").strip() for r in rows)
    res = {}
    for side in ("買權", "賣權"):
        rs = [r for r in rows if col(r, "到期月份").strip() == near and col(r, "買賣權") == side]
        best = max(rs, key=lambda r: num(col(r, "未沖銷")) or 0)
        res[side] = (int(num(col(best, "履約價"))), num(col(best, "未沖銷")))
    log(f"選擇權最大未平倉：{d} {near}")
    return iso(d), near, res


# ---------------- 證交所 ----------------
TWSE = "https://www.twse.com.tw/rwd/zh"


def twse_json(path, params):
    r = S.get(TWSE + path, params={**params, "response": "json"}, timeout=30)
    r.raise_for_status()
    return r.json()


def get_taiex_history(months=5):
    """加權指數每日收盤與漲跌（給 60 日線和大盤細項用）。"""
    rows = {}
    m = TODAY.replace(day=1)
    for _ in range(months):
        j = twse_json("/afterTrading/FMTQIK", {"date": m.strftime("%Y%m%d")})
        for r in j.get("data") or []:
            rows[iso(r[0])] = dict(close=num(r[4]), chg=num(r[5]), amount=num(r[2]))
        m = (m - timedelta(days=1)).replace(day=1)
    if not rows:
        raise RuntimeError("證交所加權指數沒有資料")
    log(f"加權指數：到 {max(rows)}，{len(rows)} 天")
    return dict(sorted(rows.items()))


def recent_days(n=8):
    for i in range(n):
        yield TODAY - timedelta(days=i)


def get_foreign_spot():
    for d in recent_days():
        j = twse_json("/fund/BFI82U", {"type": "day", "dayDate": d.strftime("%Y%m%d")})
        rows = j.get("data") or []
        if not rows:
            continue
        det, val = [], None
        for r in rows:
            name, net = r[0].strip(), num(r[3])
            if net is None:
                continue
            det.append(dict(id="fspot", group="三大法人現貨買賣超", item=name, long=None, short=None, value=round(net / 1e8, 2), unit="億", note="", asof=d.isoformat()))
            if name.startswith("外資及陸資") and "不含" in name:
                val = net / 1e8
        if val is not None:
            log(f"外資現貨：{d}")
            return d.isoformat(), val, det
    raise RuntimeError("找不到外資買賣超")


def get_margin():
    for d in recent_days():
        j = twse_json("/marginTrading/MI_MARGN", {"date": d.strftime("%Y%m%d"), "selectType": "MS"})
        tables = j.get("tables") or [{"data": j.get("creditList") or []}]
        for t in tables:
            for r in t.get("data") or []:
                if str(r[0]).startswith("融資金額"):
                    today_bal, prev_bal = num(r[5]), num(r[4])
                    log(f"融資餘額：{d}")
                    return d.isoformat(), today_bal / 1e5, (today_bal - prev_bal) / 1e5
    raise RuntimeError("找不到融資餘額")


def get_tsmc_close():
    for m in (TODAY.replace(day=1), (TODAY.replace(day=1) - timedelta(days=1)).replace(day=1)):
        j = twse_json("/afterTrading/STOCK_DAY", {"date": m.strftime("%Y%m%d"), "stockNo": "2330"})
        rows = j.get("data") or []
        if rows:
            return iso(rows[-1][0]), num(rows[-1][6])
    raise RuntimeError("台積電收盤沒有資料")


# ---------------- 美股與匯率 ----------------
def yahoo(sym, rng="10d"):
    r = S.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{quote(sym)}", params={"range": rng, "interval": "1d"}, timeout=30)
    r.raise_for_status()
    res = r.json()["chart"]["result"][0]
    tz = res.get("meta", {}).get("gmtoffset", -18000)
    pts = [(datetime.fromtimestamp(t, timezone(timedelta(seconds=tz))).date().isoformat(), c)
           for t, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]) if c is not None]
    return pts


def last2(sym):
    pts = yahoo(sym)
    (d1, c1), (_, c0) = pts[-1], pts[-2]
    return c1, (c1 / c0 - 1) * 100, c1 - c0, d1


def fred_last(series):
    r = S.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series, "cosd": (TODAY - timedelta(days=30)).isoformat()}, timeout=90)
    r.raise_for_status()
    rows = [x.split(",") for x in r.text.strip().splitlines()[1:]]
    rows = [x for x in rows if num(x[1]) is not None]
    return num(rows[-1][1])


def treasury_2y():
    """美國財政部每日殖利率曲線（FRED 從 GitHub 常連不上時用）。"""
    r = S.get(f"https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{TODAY.year}/all",
              params={"type": "daily_treasury_yield_curve", "field_tdr_date_value": str(TODAY.year), "page": "", "_format": "csv"}, timeout=60)
    r.raise_for_status()
    rows = list(csv.DictReader(io.StringIO(r.text)))
    if not rows:
        raise RuntimeError("財政部殖利率沒有資料")
    return num(rows[0].get("2 Yr"))


def us2y():
    try:
        return treasury_2y()
    except Exception as e:  # noqa: BLE001
        log(f"財政部 2 年債失敗（{e}），改用 FRED")
        return fred_last("DGS2")


# ---------------- 新聞 ----------------
POS = ("大漲", "上漲", "反彈", "收紅", "創高", "新高", "買超", "回升", "升值", "利多", "走強", "攻上")
NEG = ("大跌", "下跌", "重挫", "收黑", "崩", "賣超", "下修", "貶值", "利空", "走弱", "跌破", "失守")


def impact(title):
    p, n = any(k in title for k in POS), any(k in title for k in NEG)
    return "偏多" if p and not n else ("偏空" if n and not p else "待觀察")


def get_news(limit=8):
    out, seen = [], set()
    for q, cat in (("台股 when:1d", "台股"), ("台指期 when:1d", "台指期"), ("美股 費半 when:1d", "國際")):
        url = "https://news.google.com/rss/search?q=" + quote(q) + "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
        r = S.get(url, timeout=30)
        r.raise_for_status()
        for it in ET.fromstring(r.content).iter("item"):
            title = (it.findtext("title") or "").strip()
            src = (it.findtext("source") or "").strip()
            if src and title.endswith(" - " + src):
                title = title[: -len(src) - 3]
            key = re.sub(r"\W", "", title)[:20]
            if not title or key in seen:
                continue
            seen.add(key)
            try:
                d = datetime.strptime(it.findtext("pubDate"), "%a, %d %b %Y %H:%M:%S %Z").replace(tzinfo=timezone.utc).astimezone(TPE)
                ds = d.strftime("%Y-%m-%d %H:%M")
            except Exception:  # noqa: BLE001
                ds = ""
            out.append(dict(kind="news", title=title, text="", impact=impact(title), cat=cat, source=src or "Google 新聞", url=it.findtext("link") or "", date=ds))
            if sum(1 for x in out if x["cat"] == cat) >= limit // 2:
                break
    out.sort(key=lambda x: x["date"], reverse=True)
    log(f"新聞：{len(out)} 則")
    return out[:limit + 4]


# ---------------- 多空規則（和 claude.ai 儀表板相同） ----------------
def sig(x, hi, lo, reverse=False):
    if x is None:
        return 0
    s = 1 if x >= hi else (-1 if x <= lo else 0)
    return -s if reverse else s


def build_rows(I):
    f = lambda v, fmt: "—" if v is None else format(v, fmt)
    tech = [x for x in (I.get("sox_pct"), I.get("nasdaq_pct"), I.get("nvda_pct")) if x is not None]
    tech_avg = r2(sum(tech) / len(tech)) if tech else None
    night_pct = r2(I["night_chg"] / (I["night_close"] - I["night_chg"]) * 100) if I.get("night_close") and I.get("night_chg") is not None else None
    basis = r2(I["near_fut"] - I["taiex_close"], 1) if I.get("near_fut") and I.get("taiex_close") and I.get("basis_date", "")[:10] == I.get("taiex_date") else None
    pc = I.get("pc_oi_pct")
    pc_sig = 0 if pc is None else (1 if pc >= 100 else (-1 if pc < 70 else 0))
    strikes = f"；近月買權最大未平倉 {I['call_max']:,}、賣權 {I['put_max']:,}" if I.get("call_max") else ""
    return [
        dict(id="adr", tier="每日", name="台積電 ADR 溢價", value=r2(I.get("adr_premium_pct")), unit="%", detail="ADR 換算台幣後相對台股收盤（1 ADR = 5 股）", asof=I.get("us_date", "—"),
             signal=sig(I.get("adr_premium_pct"), 2, -1), rule="溢價 ≥ 2% 偏多；≤ −1% 偏空"),
        dict(id="ustech", tier="每日", name="費半／那指／輝達", value=tech_avg, unit="%", detail=f"費半 {f(I.get('sox_pct'), '.2f')}%、那指 {f(I.get('nasdaq_pct'), '.2f')}%、輝達 {f(I.get('nvda_pct'), '.2f')}%", asof=I.get("us_date", "—"),
             signal=sig(tech_avg, 1, -1), rule="三者平均漲跌 ≥ 1% 偏多；≤ −1% 偏空"),
        dict(id="night", tier="每日", name="夜盤漲跌", value=night_pct, unit="%", detail=f"收 {f(I.get('night_close'), ',.0f')}，{f(I.get('night_chg'), '+,.0f')} 點", asof=I.get("night_date", "—"),
             signal=sig(night_pct, 0.5, -0.5), rule="夜盤漲跌 ≥ 0.5% 偏多；≤ −0.5% 偏空"),
        dict(id="fspot", tier="每日", name="外資現貨買賣超", value=r2(I.get("foreign_spot_yi")), unit="億", detail="集中市場，不含外資自營商", asof=I.get("spot_date", "—"),
             signal=sig(I.get("foreign_spot_yi"), 50, -50), rule="買超 ≥ 50 億偏多；賣超 ≥ 50 億偏空"),
        dict(id="foi", tier="每日", name="外資台指期淨未平倉", value=I.get("foreign_oi"), unit="口", detail=f"較前日 {f(I.get('foreign_oi_chg'), '+,.0f')} 口（大台口數）", asof=I.get("oi_date", "—"),
             signal=sig(I.get("foreign_oi_chg"), 2000, -2000), rule="淨部位單日增多 ≥ 2,000 口偏多；增空 ≥ 2,000 口偏空"),
        dict(id="pc", tier="每日", name="選擇權 P/C 未平倉比", value=r2(pc), unit="%", detail=f"成交量比 {f(I.get('pc_vol_pct'), '.2f')}%{strikes}", asof=I.get("pc_date", "—"),
             signal=pc_sig, rule="≥ 100% 偏多；< 70% 偏空"),
        dict(id="vix", tier="每日", name="美股 VIX", value=r2(I.get("us_vix")), unit="", detail="恐慌指數", asof=I.get("vix_date", "—"),
             signal=sig(I.get("us_vix"), 22, 16, reverse=True), rule="VIX ≤ 16 偏多；≥ 22 偏空"),
        dict(id="twd", tier="每日", name="新台幣匯率", value=r2(I.get("usdtwd"), 3), unit="", detail=f"較前日 {f(I.get('usdtwd_chg'), '+.3f')}（負值為升值）", asof=I.get("fx_date", "—"),
             signal=sig(None if I.get("usdtwd_chg") is None else -I["usdtwd_chg"], 0.05, -0.05), rule="單日升值 ≥ 5 分偏多；貶值 ≥ 5 分偏空"),
        dict(id="basis", tier="每日", name="近月基差", value=basis, unit="點", detail=f"{I.get('near_month', '—')} 合約 {f(I.get('near_fut'), ',.0f')} 減加權指數", asof=I.get("basis_date", "—"),
             signal=sig(basis, 30, -30), rule="正價差 ≥ 30 點偏多；逆價差 ≥ 30 點偏空"),
        dict(id="top10", tier="每週", name="前十大交易人淨部位", value=I.get("top10_net"), unit="口", detail="所有月份合計", asof=I.get("top10_date", "—"),
             signal=sig(I.get("top10_net"), 10000, -10000), rule="淨多 ≥ 10,000 口偏多；淨空 ≥ 10,000 口偏空"),
        dict(id="retail", tier="每週", name="微台散戶多空比", value=r2(I.get("retail_tmf_pct")), unit="%", detail="反向指標；= −三大法人淨未平倉 ÷ 全市場未平倉", asof=I.get("retail_date", "—"),
             signal=sig(I.get("retail_tmf_pct"), 15, -15, reverse=True), rule="散戶偏多 ≥ 15% 偏空；偏空 ≥ 15% 偏多"),
        dict(id="margin", tier="每週", name="上市融資餘額", value=r2(I.get("margin_yi")), unit="億", detail=f"較前日 {f(I.get('margin_chg_yi'), '+.2f')} 億", asof=I.get("margin_date", "—"),
             signal=sig(I.get("margin_chg_yi"), 50, -50, reverse=True), rule="單日減少 ≥ 50 億偏多；增加 ≥ 50 億偏空"),
        dict(id="rates", tier="每週", name="美 10 年債殖利率", value=r2(I.get("us10y")), unit="%", detail=f"2 年 {f(I.get('us2y'), '.2f')}%、美元指數 {f(I.get('dxy'), '.2f')}", asof=I.get("rates_date", "—"),
             signal=sig(I.get("us10y"), 4.75, 4.0, reverse=True), rule="≤ 4.0% 偏多；≥ 4.75% 偏空"),
    ]


# ---------------- 回測選出的三個訊號 ----------------
def build_signals(taiex, I, vix_pts):
    out = []
    pc = I.get("pc_oi_pct")
    if pc is not None:
        st = "偏多" if pc >= 100 else ("偏空" if pc < 70 else "中性")
        out.append(dict(id="pc", name="P/C 未平倉比", state=st, value=f"{pc:.2f}%", asof=I.get("pc_date"),
                        action={"偏多": "規則：做多", "中性": "規則：空手", "偏空": "規則：空手（或做空）"}[st],
                        rule="≥ 100% 做多、< 70% 偏空；回測 2008 年起年化 11.1%、最大回落 −29%（隔天才進場）"))
    closes = [v["close"] for v in taiex.values() if v.get("close")]
    if len(closes) >= 60:
        ma = sum(closes[-60:]) / 60
        last = closes[-1]
        st = "多頭" if last > ma else "出場"
        out.append(dict(id="ma60", name="加權指數對 60 日線", state=st, value=f"{last:,.0f}／{ma:,.0f}（{(last / ma - 1) * 100:+.1f}%）",
                        asof=list(taiex)[-1], action="規則：可持有多單" if st == "多頭" else "規則：出場觀望",
                        rule="站上 60 日線做多、跌破出場；回測年化 8.6%、最大回落 −28%（買進持有 −56%）"))
    if vix_pts and len(vix_pts) >= 2:
        (d1, v1), (_, v0) = vix_pts[-1], vix_pts[-2]
        st = "衝上30" if v0 < 30 <= v1 else ("30以上" if v1 >= 30 else "正常")
        out.append(dict(id="vix30", name="美股 VIX 衝上 30", state=st, value=f"{v1:.2f}（前一天 {v0:.2f}）", asof=f"{d1} 美股",
                        action="規則：恐慌後反彈，做多 10 個交易日" if st == "衝上30" else "沒有訊號",
                        rule="VIX 由 30 以下衝上 30 做多 10 天；回測 38 次、63% 賺錢、平均 +1.75%"))
    return out


# ---------------- 事件 ----------------
def third_wednesday(y, m):
    d = date(y, m, 15)
    return d + timedelta(days=(2 - d.weekday()) % 7)


def build_events():
    ev = []
    p = ROOT / "collector" / "events.csv"
    if p.exists():
        for r in csv.DictReader(p.open(encoding="utf-8")):
            ev.append(dict(date=r["date"], event=r["event"], kind=r["kind"], sure=r["sure"]))
    have = {e["date"] for e in ev if e["kind"] == "結算"}
    y, m = TODAY.year, TODAY.month
    for _ in range(3):
        d = third_wednesday(y, m).isoformat()
        if d not in have:
            ev.append(dict(date=d, event=f"台指／微台 {y}{m:02d} 月合約結算（第三個星期三，遇假日順延）", kind="結算", sure="自動推算"))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return sorted([e for e in ev if e["date"] >= TODAY.isoformat()], key=lambda e: e["date"])


# ---------------- 摘要 ----------------
def word(s):
    return "偏多" if s >= 3 else ("偏空" if s <= -3 else "中性")


def build_summary(I, rows, signals, events, taiex):
    score = sum(r["signal"] for r in rows)
    out = []
    t_date = I.get("taiex_date")
    t = taiex.get(t_date, {}) if t_date else {}
    lead = []
    if t.get("close"):
        chg = t.get("chg") or 0
        lead.append(f"加權指數 {t_date[5:].replace('-', '/')} 收 {t['close']:,.0f}，{'漲' if chg >= 0 else '跌'} {abs(chg):,.0f} 點。")
    chips = []
    if I.get("foreign_spot_yi") is not None:
        v = I["foreign_spot_yi"]
        chips.append(f"外資現貨{'買' if v >= 0 else '賣'}超 {abs(v):,.0f} 億")
    if I.get("foreign_oi") is not None:
        chips.append(f"台指期淨{'多' if I['foreign_oi'] >= 0 else '空'}單 {abs(I['foreign_oi']):,} 口（較前日 {I['foreign_oi_chg']:+,}）")
    if chips:
        lead.append("，".join(chips) + "。")
    lead.append(f"13 項指標加總 {score:+d}，{word(score)}。")
    st = {s["id"]: s for s in signals}
    if "pc" in st and "ma60" in st:
        lead.append(f"回測訊號：P/C {st['pc']['state']}、60 日線{st['ma60']['state']}。")
    out.append(dict(kind="lead", text="".join(lead)))
    bull = [r["name"] for r in rows if r["signal"] > 0]
    bear = [r["name"] for r in rows if r["signal"] < 0]
    out.append(dict(kind="seg", title="偏多", text="、".join(bull) or "沒有"))
    out.append(dict(kind="seg", title="偏空", text="、".join(bear) or "沒有"))
    out.append(dict(kind="seg", title="結論", text=f"綜合 {score:+d}（{word(score)}）。這段是程式依數字自動寫的，不含新聞判讀。"))
    for e in events[:4]:
        if e["date"] <= (TODAY + timedelta(days=7)).isoformat():
            out.append(dict(kind="watch", title=e["event"], text=f"{e['date']}（{e['sure']}）"))
    return out


# ---------------- 歷史 ----------------
def update_history(rows, taiex):
    p = DATA / "history.json"
    hist = {}
    if p.exists():
        for r in json.loads(p.read_text(encoding="utf-8"))["rows"]:
            hist[(r["id"], r["date"])] = r["value"]
    for r in rows:
        d = str(r["asof"])[:10]
        if r["value"] is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
            hist[(r["id"], d)] = r["value"]
    for d, v in taiex.items():
        if v.get("close"):
            hist[("taiex", d)] = v["close"]
    ids = sorted({k for k, _ in hist})
    out = []
    for i in ids:
        pts = sorted((d, v) for (k, d), v in hist.items() if k == i)[-KEEP_DAYS:]
        out += [dict(id=i, date=d, value=v) for d, v in pts]
    return out


# ---------------- 主程式 ----------------
def load_prev():
    p = DATA / "state.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    prev = load_prev()
    I = dict(prev.get("I", {}))
    details_prev = prev.get("details", [])
    det = {}

    taiex = safe("加權指數", get_taiex_history, {}) or prev.get("taiex", {})
    if taiex:
        I["taiex_date"] = list(taiex)[-1]
        I["taiex_close"] = taiex[I["taiex_date"]]["close"]
        t = taiex[I["taiex_date"]]
        det["taiex"] = [dict(id="fspot", group="大盤", item="加權指數收盤", long=None, short=None, value=t["close"], unit="",
                             note=f"{t['chg']:+,.2f} 點" if t.get("chg") is not None else "", asof=I["taiex_date"]),
                        dict(id="fspot", group="大盤", item="成交金額", long=None, short=None, value=round((t.get("amount") or 0) / 1e8),
                             unit="億", note="", asof=I["taiex_date"])]

    futures = prev.get("futures", [])
    fut = safe("期貨行情", get_futures)
    if fut:
        cid, day_date, futures, near, night, tmf_total = fut
        I.update(near_fut=num(col(near, "收盤")), near_month=col(near, "到期月份").strip(), basis_date=f"{day_date} 日盤", tmf_total_oi=tmf_total if cid == "TMF" else None)
        if night:
            I["night_close"], I["night_chg"], nd = night
            I["night_date"] = f"{nd} 夜盤"
        if I.get("taiex_close"):
            det["basis"] = [dict(id="basis", group=f"{day_date} 日盤收盤減加權指數", item=f["month"] + ("（近月）" if f["slot"] == "日盤近月" else ""),
                                 long=None, short=None, value=round(f["close"] - taiex.get(day_date, {}).get("close", I["taiex_close"]), 1), unit="點",
                                 note=f"期貨 {f['close']:,.0f}", asof=day_date)
                            for f in futures if f["session"] == "日盤" and f["close"] is not None and day_date in taiex]

    inst = safe("三大法人期貨", get_institutional)
    if inst:
        I["oi_date"], I["foreign_oi"], I["foreign_oi_chg"], tmf_inst, det["foi"] = inst
        if I.get("tmf_total_oi"):
            I["retail_tmf_pct"], I["retail_date"] = -tmf_inst / I["tmf_total_oi"] * 100, I["oi_date"]
            det["retail"] = [dict(id="retail", group="微台", item="三大法人淨未平倉", long=None, short=None, value=tmf_inst, unit="口", note="", asof=I["oi_date"]),
                             dict(id="retail", group="微台", item="全市場未平倉", long=None, short=None, value=I["tmf_total_oi"], unit="口", note="", asof=I["oi_date"])]

    pc = safe("P/C 比", get_pc)
    if pc:
        I["pc_date"], I["pc_oi_pct"], I["pc_vol_pct"], det["pc"] = pc
    st = safe("選擇權最大未平倉", get_max_oi_strikes)
    if st:
        d, near, res = st
        I["call_max"], I["put_max"] = res["買權"][0], res["賣權"][0]
        det["pc2"] = [dict(id="pc", group=f"近月 {near} 最大未平倉履約價", item=k, long=None, short=None, value=v[0], unit="",
                           note=f"未平倉 {v[1]:,.0f} 口", asof=d) for k, v in res.items()]

    t10 = safe("前十大交易人", get_top10)
    if t10:
        I["top10_date"], I["top10_net"], det["top10"] = t10

    sp = safe("外資現貨", get_foreign_spot)
    if sp:
        I["spot_date"], I["foreign_spot_yi"], det["fspot"] = sp
    mg = safe("融資餘額", get_margin)
    if mg:
        I["margin_date"], I["margin_yi"], I["margin_chg_yi"] = mg

    tsm = safe("台積電 ADR", lambda: last2("TSM"))
    fx = safe("新台幣匯率", lambda: last2("TWD=X"))
    tw2330 = safe("台積電收盤", get_tsmc_close)
    if fx:
        I["usdtwd"], I["usdtwd_chg"], I["fx_date"] = fx[0], fx[2], fx[3]
    if tsm and fx and tw2330:
        conv = tsm[0] * fx[0] / 5
        I["adr_premium_pct"], I["us_date"] = (conv / tw2330[1] - 1) * 100, f"{tsm[3]} 美股"
        det["adr"] = [dict(id="adr", group="台積電 ADR 換算", item=k, long=None, short=None, value=round(v, 2), unit=u, note=n, asof=I["us_date"])
                      for k, v, u, n in (("ADR 收盤", tsm[0], "美元", f"{tsm[1]:+.2f}%"), ("新台幣匯率", fx[0], "", ""),
                                         ("換算每股台幣", conv, "元", "ADR × 匯率 ÷ 5"), ("台積電台股收盤", tw2330[1], "元", tw2330[0]),
                                         ("溢價", I["adr_premium_pct"], "%", "換算價 ÷ 台股收盤 − 1"))]
    us = []
    for key, sym, nm in (("sox_pct", "^SOX", "費城半導體"), ("nasdaq_pct", "^IXIC", "那斯達克"), ("nvda_pct", "NVDA", "輝達")):
        q = safe(sym, lambda s=sym: last2(s))
        if q:
            I[key] = q[1]
            I["us_date"] = I.get("us_date") or f"{q[3]} 美股"
            us.append(dict(id="ustech", group="美股收盤", item=nm, long=None, short=None, value=round(q[1], 2), unit="%", note=f"收 {q[0]:,.2f}", asof=f"{q[3]} 美股"))
    if us:
        det["ustech"] = us
    vix_pts = safe("美股 VIX", lambda: yahoo("^VIX", "1mo"), [])
    if vix_pts:
        I["us_vix"], I["vix_date"] = vix_pts[-1][1], f"{vix_pts[-1][0]} 美股"
    rates = []
    for key, fn, nm, u in (("us10y", lambda: last2("^TNX"), "美 10 年債", "%"), ("dxy", lambda: last2("DX-Y.NYB"), "美元指數", "")):
        q = safe(nm, fn)
        if q:
            I[key] = q[0]
            I["rates_date"] = f"{q[3]} 美股"
            rates.append(dict(id="rates", group="美國公債與美元", item=nm, long=None, short=None, value=round(q[0], 2), unit=u, note=f"{q[2]:+.2f}", asof=I["rates_date"]))
    y2 = safe("美 2 年債", us2y)
    if y2 is not None:
        I["us2y"] = y2
        rates.append(dict(id="rates", group="美國公債與美元", item="美 2 年債", long=None, short=None, value=y2, unit="%", note="", asof=I.get("rates_date", "—")))
        if I.get("us10y"):
            rates.append(dict(id="rates", group="美國公債與美元", item="10 年減 2 年利差", long=None, short=None, value=round((I["us10y"] - y2) * 100), unit="基點", note="", asof=I.get("rates_date", "—")))
    if rates:
        det["rates"] = rates

    rows = build_rows(I)
    signals = build_signals(taiex, I, vix_pts)
    events = build_events()
    news_items = safe("新聞", get_news, None)
    if news_items is None:
        news_items = [n for n in prev.get("news", []) if n.get("kind") == "news"]
    summary = build_summary(I, rows, signals, events, taiex)

    # 細項：這次抓到的取代上次同一組，沒抓到的保留上次
    details = []
    fresh_ids = {d["id"] for g in det.values() for d in g}
    details += [d for d in details_prev if d["id"] not in fresh_ids]
    for g in det.values():
        details += g

    stamp = NOW.strftime("%Y-%m-%d %H:%M")
    write = lambda name, obj: (DATA / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, indent=0), encoding="utf-8")
    write("indicators", {"updated": stamp, "score": sum(r["signal"] for r in rows), "rows": rows})
    write("signals", {"updated": stamp, "rows": signals})
    write("futures", {"updated": stamp, "rows": futures})
    write("details", {"updated": stamp, "rows": details})
    write("history", {"updated": stamp, "rows": update_history(rows, taiex)})
    write("events", {"updated": stamp, "rows": events})
    write("news", {"updated": stamp, "rows": summary + news_items})
    write("run", {"updated": stamp, "failed": FAIL, "log": LOG})
    write("state", {"I": I, "details": details, "futures": futures, "taiex": taiex, "news": news_items})
    log(f"完成：綜合 {sum(r['signal'] for r in rows):+d}，失敗 {len(FAIL)} 項")


if __name__ == "__main__":
    main()
