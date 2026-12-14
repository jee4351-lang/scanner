"""
장대양봉 돌파 스캐너
- 장대양봉 정의 (출현일 기준)
  1) 거래대금 >= MIN_AMOUNT_SCAN  (페이지에서 2000억/1000억/500억/200억 필터)
  2) 전일 종가 대비 또는 시가 대비 +20% 이상 상승
  3) 종가 > 볼린저밴드 상단 (20, 2)
  4) 5일 이평 > 20일 이평  (페이지에서 켜고 끌 수 있음)
- 출현일(D0) ~ 5일차(D+5)까지 분류해서 docs/index.html 생성
"""
import json
import sys
import time
import datetime as dt
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

# ───────── 설정 ─────────
MIN_AMOUNT_SCAN = 200e8      # 스캔 하한(원). 페이지에서 더 높은 기준으로 필터
DEFAULT_AMOUNT = 2000e8      # 페이지 기본 필터(원)
MIN_RISE = 0.20              # 전일 또는 시가 대비 상승률
BB_N, BB_K = 20, 2.0
MAX_DAYS_AFTER = 5           # D+5 까지
TRACK_DAYS = 40              # 최근 몇 거래일 안의 장대양봉까지 찾을지 (6~15일 탭, 20일선 근접 탭, 관심 추적)
TRACK_BARS = 100             # 추적 종목(5일차 이후) 차트 봉 수 (약 5개월, 페이지 용량 절약)
LOOKBACK_DAYS = 420          # 받아올 달력일 수 (약 1년 + 이평 계산분)
CHART_BARS = 250             # 카드 차트 데이터 봉 수 (약 1년, 화면에서 확대·축소)
WORKERS = 8

KST = dt.timezone(dt.timedelta(hours=9))


def log(*a):
    print(*a, file=sys.stderr, flush=True)


# ───────── 종목 리스트 ─────────
def get_universe():
    import FinanceDataReader as fdr
    df = None
    for name in ("KRX", "KRX-DESC"):
        try:
            df = fdr.StockListing(name)
            if df is not None and len(df):
                break
        except Exception as e:
            log(f"StockListing({name}) 실패: {e}")
    if df is None or not len(df):
        parts = []
        for m in ("KOSPI", "KOSDAQ"):
            try:
                p = fdr.StockListing(m)
                p["Market"] = m
                parts.append(p)
            except Exception as e:
                log(f"StockListing({m}) 실패: {e}")
        df = pd.concat(parts) if parts else None
    if df is None or not len(df):
        # 최후 수단: KIND 상장법인 목록
        url = "http://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
        k = pd.read_html(url, header=0, encoding="euc-kr")[0]
        df = pd.DataFrame({
            "Code": k["종목코드"].astype(str).str.zfill(6),
            "Name": k["회사명"],
            "Market": "KRX",
        })

    code_col = "Code" if "Code" in df.columns else "Symbol"
    df = df.rename(columns={code_col: "Code"})
    df["Code"] = df["Code"].astype(str).str.zfill(6)
    if "Market" in df.columns:
        df = df[~df["Market"].astype(str).str.contains("KONEX", na=False)]
    df = df[df["Code"].str.fullmatch(r"\d{5}0")]            # 우선주 제외
    df = df[~df["Name"].astype(str).str.contains("스팩|SPAC|리츠", na=False)]
    return df[["Code", "Name"] + (["Market"] if "Market" in df.columns else [])].drop_duplicates("Code")


def fetch(code, start):
    import FinanceDataReader as fdr
    for attempt in range(3):
        try:
            d = fdr.DataReader(code, start)
            if d is not None and len(d):
                return d
            return None
        except Exception:
            time.sleep(1 + attempt)
    return None


# ───────── 지표·판별 ─────────
def add_indicators(d):
    d = d.copy()
    d = d[d["Volume"] > 0]  # 거래정지일 제거
    c = d["Close"].astype(float)
    if "Amount" in d.columns and d["Amount"].fillna(0).gt(0).any():
        d["Amt"] = d["Amount"].astype(float)
        d["AmtEst"] = False
    else:
        # 거래대금 컬럼이 없으면 (고+저+종)/3 × 거래량 으로 추정
        d["Amt"] = (d["High"] + d["Low"] + d["Close"]) / 3 * d["Volume"]
        d["AmtEst"] = True
    d["MA5"] = c.rolling(5).mean()
    d["MA20"] = c.rolling(20).mean()
    d["MA60"] = c.rolling(60).mean()
    d["MA120"] = c.rolling(120).mean()
    sd = c.rolling(BB_N).std(ddof=0)
    d["BBM"] = c.rolling(BB_N).mean()
    d["BBU"] = d["BBM"] + BB_K * sd
    d["BBL"] = d["BBM"] - BB_K * sd
    d["Prev"] = c.shift(1)
    return d


DIAG = {"amt_rise": 0, "bb": 0, "ma": 0}


def check(r):
    """0: 미달, 1: 거래대금+상승률 통과, 2: +BB 상단 돌파, 3: +5일>20일"""
    if pd.isna(r["BBU"]) or pd.isna(r["Prev"]) or pd.isna(r["MA20"]):
        return 0
    rise = max(r["Close"] / r["Prev"] - 1, r["Close"] / r["Open"] - 1 if r["Open"] > 0 else 0)
    if not (r["Amt"] >= MIN_AMOUNT_SCAN and rise >= MIN_RISE):
        return 0
    if not r["Close"] > r["BBU"]:
        return 1
    return 3 if r["MA5"] > r["MA20"] else 2


def r0(x, n=2):
    if x is None or (isinstance(x, float) and np.isnan(x)) or pd.isna(x):
        return None
    return int(round(float(x))) if n == 0 else round(float(x), n)


def analyze(code, name, market, d, tracked_date=None):
    if d is None or len(d) < 30:
        return None
    d = add_indicators(d)
    n = len(d)
    hit, best = None, 0
    for k in range(0, TRACK_DAYS + 1):   # 가장 최근 장대양봉 우선
        i = n - 1 - k
        if i < 21:
            break
        lv = check(d.iloc[i])
        best = max(best, lv)
        if lv >= 2 and hit is None:
            hit = (k, i, lv)
    # 진단 집계 (종목 단위)
    if best >= 1: DIAG["amt_rise"] += 1
    if best >= 2: DIAG["bb"] += 1
    if best >= 3: DIAG["ma"] += 1
    if not hit and tracked_date is not None:
        # 이전 스캔에 잡혔던 종목: 그 양봉일 기준으로 계속 추적
        pos = d.index.get_indexer([pd.Timestamp(tracked_date)])[0]
        if pos >= 0 and (n - 1 - pos) <= TRACK_DAYS:
            hit = (int(n - 1 - pos), int(pos), check(d.iloc[pos]))
    if not hit:
        return None
    k, i, lv = hit
    b = d.iloc[i]
    cur = d.iloc[-1]
    after = d.iloc[i:]
    peak = after["High"].max()
    low60 = d.iloc[max(0, i - 60):i]["Low"].min()
    body_mid = (b["Open"] + b["Close"]) / 2
    rise_prev = b["Close"] / b["Prev"] - 1
    rise_open = b["Close"] / b["Open"] - 1
    pctb = (cur["Close"] - cur["BBL"]) / (cur["BBU"] - cur["BBL"]) if cur["BBU"] > cur["BBL"] else None
    retrace = (peak - cur["Close"]) / (peak - low60) if peak > low60 else None

    tail = d.iloc[-(CHART_BARS if k <= MAX_DAYS_AFTER else TRACK_BARS):]
    bo_pos = len(tail) - 1 - k
    if bo_pos < 0:
        bo_pos = -1
    chart = {
        "o": [r0(x, 0) for x in tail["Open"]], "h": [r0(x, 0) for x in tail["High"]],
        "l": [r0(x, 0) for x in tail["Low"]], "c": [r0(x, 0) for x in tail["Close"]],
        "v": [int(x) for x in tail["Volume"]],
        "u": [r0(x, 0) for x in tail["BBU"]], "lo": [r0(x, 0) for x in tail["BBL"]],
        "m5": [r0(x, 0) for x in tail["MA5"]], "m20": [r0(x, 0) for x in tail["MA20"]],
        "m60": [r0(x, 0) for x in tail["MA60"]], "m120": [r0(x, 0) for x in tail["MA120"]],
        "dt": [x.strftime("%y%m%d") for x in tail.index],
        "bo": bo_pos,
    }
    return {
        "code": code, "name": name, "market": market, "day": k,
        "bo_date": b.name.strftime("%Y-%m-%d"),
        "bo_amt": r0(b["Amt"] / 1e8, 0), "amt_est": bool(b["AmtEst"]),
        "bo_rise_prev": r0(rise_prev * 100, 1), "bo_rise_open": r0(rise_open * 100, 1),
        "bo_close": r0(b["Close"], 0),
        "cur": r0(cur["Close"], 0), "cur_chg": r0((cur["Close"] / cur["Prev"] - 1) * 100, 2),
        "vs_bo": r0((cur["Close"] / b["Close"] - 1) * 100, 1),
        "from_peak": r0((cur["Close"] / peak - 1) * 100, 1),
        "retrace": r0(retrace * 100, 0) if retrace is not None else None,
        "from_low": r0((peak / low60 - 1) * 100, 0) if low60 > 0 else None,
        "hold_mid": bool(cur["Close"] >= body_mid), "body_mid": r0(body_mid, 0),
        "above_ma20": bool(cur["Close"] >= cur["MA20"]),
        "ma5_gt_20": bool(cur["MA5"] > cur["MA20"]),
        "ma20_gap": r0((cur["Close"] / cur["MA20"] - 1) * 100, 1),
        "ma20_low_gap": r0((cur["Low"] / cur["MA20"] - 1) * 100, 1),
        "ma_ok_bo": lv == 3,
        "pctb": r0(pctb, 2) if pctb is not None else None,
        "vol_ratio": r0(cur["Volume"] / b["Volume"] * 100, 0) if k > 0 else None,
        "chart": chart,
    }


def load_tracked(path="docs/index.html"):
    """이전에 만든 페이지에 들어 있던 종목·양봉일을 읽어 추적 목록으로 사용"""
    import os, re
    if not os.path.exists(path):
        return {}
    try:
        html = open(path, encoding="utf-8").read()
        m = re.search(r"const DATA = (\{.*?\});\s*\n", html, re.S)
        prev = json.loads(m.group(1)) if m else {}
        return {x["code"]: x["bo_date"] for x in prev.get("items", [])}
    except Exception as e:
        log(f"이전 결과 읽기 실패(무시): {e}")
        return {}


def scan(codes_filter=None):
    tracked = load_tracked()
    log(f"이전 추적 종목 {len(tracked)}개")
    uni = get_universe()
    if codes_filter:
        uni = uni[uni["Code"].isin(codes_filter)]
    log(f"대상 종목 {len(uni)}개")
    start = (dt.datetime.now(KST) - dt.timedelta(days=LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    results, last_dates = [], []
    with ThreadPoolExecutor(WORKERS) as ex:
        futs = {ex.submit(fetch, r.Code, start): r for r in uni.itertuples()}
        for j, f in enumerate(as_completed(futs), 1):
            r = futs[f]
            try:
                d = f.result()
                if d is not None and len(d):
                    last_dates.append(d.index[-1])
                res = analyze(r.Code, r.Name, getattr(r, "Market", ""), d, tracked.get(r.Code))
                if res:
                    results.append(res)
            except Exception as e:
                log(f"{r.Code} 오류: {e}")
            if j % 300 == 0:
                log(f"  {j}/{len(uni)} 처리, 검출 {len(results)}")
    base = max(last_dates).strftime("%Y-%m-%d") if last_dates else ""
    return results, base


def build_html(results, base_date, out="docs/index.html"):
    tpl = open("template.html", encoding="utf-8").read()
    payload = {
        "generated": dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M"),
        "base_date": base_date,
        "default_amt": int(DEFAULT_AMOUNT / 1e8),
        "track_days": TRACK_DAYS,
        "rules": {"rise": int(MIN_RISE * 100), "bb": f"{BB_N},{BB_K:g}"},
        "diag": {k: v for k, v in DIAG.items()},
        "items": results,
    }
    html = tpl.replace("/*__DATA__*/null", json.dumps(payload, ensure_ascii=False))
    import os
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(html)
    log(f"진단(200억 기준, 종목 수): 거래대금+상승률 {DIAG['amt_rise']} → BB돌파 {DIAG['bb']} → 5>20 {DIAG['ma']}")
    log(f"저장: {out} ({len(results)}종목)")


if __name__ == "__main__":
    only = sys.argv[1:] or None   # 예: python scanner.py 108490 289080  (일부 종목만 테스트)
    res, base = scan(only)
    build_html(res, base)
