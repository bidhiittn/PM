"""BTCUSDT 1-second candle downloader (lse-data SDK).  Key: env LSE_API_KEY, else the temporary fallback below.

Design (1s bars are SPARSE: seconds with no trade have no row, so calendar seconds are only an upper bound):
  * range is [START, END) UTC, date-granular, END exclusive, contiguous chunks (no gaps / no overlaps)
  * every chunk is sized from client.estimate() so it holds <= ROW_CAP rows (grown/shrunk by search)
  * rolling 24h row budget (DAILY_CAP); when it is exhausted the job WAITS and logs the exact resume time
  * after each export: trim to [s,e), dedupe, validate, save as gz-CSV in YYYY/MM/, delete the raw file
  * manifest.json is the source of truth -> a restart resumes exactly at the end of the last validated chunk
"""
import os, json, time, random, hashlib, pathlib, threading
from datetime import datetime, timezone, timedelta, date
import pandas as pd

os.environ.setdefault("LSE_API_KEY", "lse_live_8506913d9895b904400ea89fd668bfbd")  # TEMPORARY: revoke after session

SYMBOL, MARKET, TF = "BTCUSDT", "crypto", "1s"
START, END = date(2020, 1, 1), date(2026, 12, 14)       # END exclusive: last bar = 2026-12-13 23:59:59 UTC
ROW_CAP, DAILY_CAP = 2_500_000, 12_500_000
SAFETY = 0.96                                            # plan chunks to <= 96% of ROW_CAP (estimate is approximate)
OUT = pathlib.Path("btc_1s"); RAW = OUT / "raw"
MANIFEST = OUT / "manifest.json"
_now, _sleep = time.time, time.sleep                     # indirection so tests can fake the clock

STATE = {"status": "idle", "message": "", "log": [], "rows_total": 0, "covered_days": 0,
         "total_days": (END - START).days, "resume_at": None, "used_24h": 0, "chunks": 0}
_lock = threading.Lock()

def log(msg):
    with _lock:
        STATE["message"] = msg
        STATE["log"] = (STATE["log"] + [f"{datetime.now(timezone.utc):%m-%d %H:%M:%S} {msg}"])[-60:]
    print(msg, flush=True)

def load():
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else \
        {"symbol": SYMBOL, "timeframe": TF, "start": str(START), "end": str(END), "chunks": [], "events": [], "end_inclusive": None}
def save(m):
    OUT.mkdir(exist_ok=True); tmp = MANIFEST.with_suffix(".tmp"); tmp.write_text(json.dumps(m, indent=1)); tmp.replace(MANIFEST)

def get_client():
    from lse import LSE
    return LSE(api_key=os.environ["LSE_API_KEY"])

def D(s): return date.fromisoformat(s) if isinstance(s, str) else s
def utc(d): return pd.Timestamp(d, tz="UTC")

# ---------- calendar maths (upper bounds) ----------
def calendar_seconds(s, e): return (D(e) - D(s)).days * 86_400

def table():
    """Exact calendar table for the target range."""
    days = (END - START).days
    rows = []
    for y in range(START.year, END.year + 1):
        a, b = max(START, date(y, 1, 1)), min(END, date(y + 1, 1, 1)); d = (b - a).days
        rows.append((y, d, d * 86_400))
    return days, days * 86_400, rows

# ---------- estimate / chunk planning ----------
def est_rows(client, s, e):
    r = client.estimate(MARKET, SYMBOL, TF, str(s), str(e), format="csv", adjusted=False)
    for k in ("rows", "row_count", "count", "estimated_rows"):
        if isinstance(r, dict) and r.get(k) is not None: return int(r[k])
    raise RuntimeError(f"estimate() returned no row count: {r}")

def plan_days(est_fn, s, hard_end, limit=int(ROW_CAP * SAFETY)):
    """Largest d (days) with est(s, s+d) <= limit, searching by doubling then bisection."""
    total = (hard_end - s).days; lo, hi, probe = 0, None, min(28, total)
    cache = {}
    fits = lambda d: cache.setdefault(d, est_fn(s, s + timedelta(days=d)) <= limit)
    while True:
        if fits(probe): lo = probe
        else: hi = probe
        if lo == total: break
        if hi is None: probe = min(max(lo * 2, 1), total)
        elif hi - lo <= 1: break
        else: probe = (lo + hi) // 2
        if probe in cache and (hi is None or probe == lo): break
    return max(lo, 1)

# ---------- rolling daily budget ----------
def used_24h(m): t = _now() - 86400; return sum(r for ts, r in m["events"] if ts > t)

def wait_for_budget(m, need):
    while True:
        t = _now(); live = sorted((ts, r) for ts, r in m["events"] if ts > t - 86400)
        used = sum(r for _, r in live); STATE["used_24h"] = used
        if used + need <= DAILY_CAP: STATE["resume_at"] = None; return
        free, acc, ready = used + need - DAILY_CAP, 0, None
        for ts, r in live:
            acc += r
            if acc >= free: ready = ts + 86400; break
        iso = datetime.fromtimestamp(ready, timezone.utc).isoformat(timespec="seconds")
        m["resume_at"] = iso; save(m); STATE.update(status="waiting", resume_at=iso)
        log(f"daily cap {DAILY_CAP:,} reached (used {used:,}, need ~{need:,}); resuming at {iso}")
        _sleep(max(1, min(ready - t, 60)))
        if _now() >= ready: STATE["status"] = "running"

# ---------- export ----------
def fetch(client, s, e):
    for i in range(8):
        try:
            return client.history(SYMBOL, market=MARKET, timeframe=TF, start=str(s), end=str(e),
                                  format="csv", adjusted=False, dataframe=False, dest=str(RAW))
        except Exception as ex:
            st = getattr(ex, "status", 0)
            if st in (0, 429) or st >= 500:
                w = min(2 ** i + random.random(), 300); log(f"HTTP {st}, retry in {w:.0f}s"); _sleep(w)
            else: raise
    raise RuntimeError("retries exhausted")

def validate(df, s, e, est):
    """Returns (clean_df, report). Trims to [s,e), dedupes, sorts, checks sparse-bar invariants."""
    tcol = next(c for c in df.columns if "time" in c.lower() or c.lower() == "date")
    df[tcol] = pd.to_datetime(df[tcol], utc=True)
    raw_n = len(df)
    df = df[(df[tcol] >= utc(s)) & (df[tcol] < utc(e))].drop_duplicates(tcol).sort_values(tcol).reset_index(drop=True)
    cal = calendar_seconds(s, e)
    assert len(df) <= cal, f"{len(df)} rows exceeds {cal} calendar seconds"
    assert df[tcol].is_monotonic_increasing and df[tcol].is_unique
    if len(df): assert df[tcol].iloc[0] >= utc(s) and df[tcol].iloc[-1] < utc(e)
    gap = int(df[tcol].diff().dt.total_seconds().max() or 0) if len(df) > 1 else 0
    rep = {"rows": len(df), "calendar_seconds": cal, "fill": round(len(df) / cal, 4), "max_gap_s": gap,
           "dropped_outside_range": raw_n - len(df), "estimate": est,
           "est_match": bool(est and abs(raw_n - est) <= max(1000, 0.01 * est)), "tcol": tcol}
    return df, rep

def summarize(m):
    ch = m["chunks"]; STATE["chunks"] = len(ch); STATE["rows_total"] = sum(c["rows"] for c in ch)
    STATE["covered_days"] = (D(ch[-1]["end"]) - START).days if ch else 0

def verify(m):
    """Contiguity check: chunks must tile [START, last_end) with no gap and no overlap."""
    cur = START
    for c in m["chunks"]:
        if D(c["start"]) != cur: return False, f"gap/overlap at {cur} (chunk starts {c['start']})"
        cur = D(c["end"])
    return True, f"contiguous {START} -> {cur} ({STATE['rows_total']:,} rows)"

def run(client=None):
    if STATE["status"] in ("running", "waiting"): return
    STATE["status"] = "running"
    try:
        OUT.mkdir(exist_ok=True); RAW.mkdir(exist_ok=True)
        client = client or get_client()
        try: log("usage: " + json.dumps(client.usage())[:300])
        except Exception as ex: log(f"usage() unavailable: {ex}")
        m = load(); summarize(m)
        while True:
            cur = D(m["chunks"][-1]["end"]) if m["chunks"] else START
            if cur >= END: break
            shift = timedelta(days=1) if m.get("end_inclusive") else timedelta(0)     # end inclusive on server?
            est_fn = lambda a, b: est_rows(client, a, b - shift)
            d = plan_days(est_fn, cur, END); e = cur + timedelta(days=d)
            for attempt in range(6):                                                 # 413 export-too-wide => halve
                est = est_fn(cur, e); wait_for_budget(m, est)
                log(f"chunk {len(m['chunks'])+1}: {cur} -> {e} ({d} d, ~{est:,} rows, cal max {calendar_seconds(cur,e):,})")
                try: path = fetch(client, cur, e - shift); break
                except Exception as ex:
                    if getattr(ex, "status", 0) == 413 and d > 1: d = max(1, d // 2); e = cur + timedelta(days=d); log("413 too wide, halving")
                    else: raise
            df = pd.read_csv(path)
            tcol = next(c for c in df.columns if "time" in c.lower() or c.lower() == "date")
            if m.get("end_inclusive") is None:                                       # detect end semantics once
                mx = pd.to_datetime(df[tcol], utc=True).max()
                m["end_inclusive"] = bool(len(df) and mx >= utc(e)); log(f"server end inclusive: {m['end_inclusive']}")
            df, rep = validate(df, cur, e, est)
            sub = OUT / f"{cur.year}/{cur.month:02d}"; sub.mkdir(parents=True, exist_ok=True)
            fn = sub / f"BTCUSDT_1s_{cur}_{e}.csv.gz"
            df.to_csv(fn, index=False, compression="gzip")
            sha = hashlib.sha256(fn.read_bytes()).hexdigest()
            m["chunks"].append({"start": str(cur), "end": str(e), "file": fn.relative_to(OUT).as_posix(), "sha256": sha, **rep})
            m["events"] = [x for x in m["events"] if x[0] > _now() - 2 * 86400] + [[_now(), rep["rows"]]]
            save(m); pathlib.Path(path).unlink(missing_ok=True); summarize(m)
            if not rep["est_match"]: log(f"WARNING rows {rep['rows']:,} differ from estimate {est:,}")
            log(f"saved {fn.name}: {rep['rows']:,} rows, fill {rep['fill']:.1%}, max gap {rep['max_gap_s']}s")
        ok, msg = verify(m); STATE["status"] = "done"; log(("OK " if ok else "PROBLEM ") + msg)
    except Exception as ex:
        STATE["status"] = "error"; log(f"ERROR: {ex!r}")

def start_async(client=None):
    if STATE["status"] not in ("running", "waiting"):
        threading.Thread(target=run, args=(client,), daemon=True).start()
