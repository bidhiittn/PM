"""Multi-job market-data downloader (lse-data SDK).  Key: env LSE_API_KEY, else the temporary fallback below.

Jobs (run in this order, coarse -> fine, so useful files appear first):
    ES futures 30m,15m,5m,1m  |  GC futures 30m,15m,5m,1m  |  BTCUSDT crypto 1s (2020-01-01 ->)
Method (identical for every job):
  * history range = what the catalogue says exists ("first".."last"), clamped by the plan's history limit
  * [start, end) UTC, END exclusive, contiguous chunks => no gaps, no duplicate boundary rows
  * every chunk is sized from client.estimate() to hold <= ROW_CAP rows (bracket + bisection search)
  * ONE shared rolling-24h row budget (DAILY_CAP); when exhausted the run WAITS and logs the exact resume time
  * per chunk: trim to [s,e) -> dedupe -> sort -> validate -> write CSV into <SYMBOL>/<TF>/YYYY/MM/ -> delete raw
  * each job has manifest.json; restart resumes at the end of the last validated chunk
"""
import os, re, json, time, random, hashlib, pathlib, threading
from datetime import datetime, timezone, timedelta, date
import pandas as pd

os.environ.setdefault("LSE_API_KEY", "lse_live_8506913d9895b904400ea89fd668bfbd")  # TEMPORARY: revoke after session

ROW_CAP, DAILY_CAP, SAFETY = 2_500_000, 12_500_000, 0.96
TF_SECONDS = {"1s": 1, "5s": 5, "15s": 15, "30s": 30, "1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "1d": 86400}
ROOT = pathlib.Path("data")
QUOTA = ROOT / "quota.json"
_now, _sleep = time.time, time.sleep                    # indirection so tests can fake the clock
FUT_TFS = ["30m", "15m", "5m", "1m"]
BTC_START = date(2020, 1, 1)

STATE = {"status": "idle", "message": "", "log": [], "jobs": [], "used_24h": 0, "resume_at": None}
_lock = threading.Lock()

def log(msg):
    with _lock:
        STATE["message"] = msg
        STATE["log"] = (STATE["log"] + [f"{datetime.now(timezone.utc):%m-%d %H:%M:%S} {msg}"])[-80:]
    print(msg, flush=True)

def D(x): return date.fromisoformat(x) if isinstance(x, str) else x
def utc(d): return pd.Timestamp(d, tz="UTC")
def today_utc(): return datetime.now(timezone.utc).date()

def parse_d(x):
    """Catalogue 'first'/'last' -> date (accepts ISO strings, epoch s/ms)."""
    if x in (None, "", 0): return None
    try:
        if isinstance(x, (int, float)): return datetime.fromtimestamp(x / (1000 if x > 1e11 else 1), timezone.utc).date()
        return pd.to_datetime(x, utc=True).date()
    except Exception: return None

def get_client():
    from lse import LSE
    return LSE(api_key=os.environ["LSE_API_KEY"])

# ---------- calendar maths (upper bounds; real data is sparse: weekends, halts, empty seconds) ----------
def max_rows(s, e, tf): return (D(e) - D(s)).days * 86_400 // TF_SECONDS[tf]

def calendar_table(start, end, tf):
    out = []
    for y in range(start.year, end.year + 1):
        a, b = max(start, date(y, 1, 1)), min(end, date(y + 1, 1, 1))
        if b > a: out.append({"year": y, "days": (b - a).days, "max_rows": max_rows(a, b, tf)})
    return out

# ---------- estimate / chunk planning ----------
def est_rows(client, market, symbol, tf, s, e):
    r = client.estimate(market, symbol, tf, str(s), str(e), format="csv", adjusted=False)
    for k in ("rows", "row_count", "count", "estimated_rows"):
        if isinstance(r, dict) and r.get(k) is not None: return int(r[k])
    raise RuntimeError(f"estimate() returned no row count: {r}")

def plan_days(est_fn, s, hard_end, limit):
    """Largest d (days) with est(s, s+d) <= limit. One whole-range probe, then bracket + bisection."""
    total = (hard_end - s).days
    cache = {}
    def fits(d):
        if d not in cache: cache[d] = est_fn(s, s + timedelta(days=d)) <= limit
        return cache[d]
    if fits(total): return total
    all_est = est_fn(s, hard_end)
    d = max(1, min(total - 1, int(total * limit / max(all_est, 1))))
    lo, hi = 0, total                                   # lo fits (or 0), hi does not
    while True:
        if fits(d): lo = d
        else: hi = d
        if hi - lo <= 1: return max(lo, 1)
        d = (lo + hi) // 2

# ---------- shared rolling 24h budget ----------
def q_load():
    try: return json.loads(QUOTA.read_text())["events"]
    except Exception: return []
def q_save(ev): ROOT.mkdir(exist_ok=True); QUOTA.write_text(json.dumps({"events": ev}))

def wait_for_budget(need):
    while True:
        t = _now(); ev = [x for x in q_load() if x[0] > t - 86400]; q_save(ev)
        used = sum(r for _, r in ev); STATE["used_24h"] = used
        if used + need <= DAILY_CAP:
            STATE.update(resume_at=None, status="running"); return
        free, acc, ready = used + need - DAILY_CAP, 0, t + 60
        for ts, r in sorted(ev):
            acc += r
            if acc >= free: ready = ts + 86400; break
        iso = datetime.fromtimestamp(ready, timezone.utc).isoformat(timespec="seconds")
        if STATE.get("resume_at") != iso:
            log(f"daily cap {DAILY_CAP:,} reached (used {used:,}, need ~{need:,}); resuming at {iso}")
        STATE.update(status="waiting", resume_at=iso)
        _sleep(max(1, min(ready - t, 60)))

def q_add(rows): ev = q_load(); ev.append([_now(), rows]); q_save(ev)

# ---------- instrument discovery ----------
def pick_future(rows, root, words):
    pat = re.compile(rf"^{root}(?:[0-9!_=.\-]|$)", re.I)
    c = [r for r in rows if pat.match(str(r.get("symbol", "")))]
    named = [r for r in c if any(w in str(r.get("name", "")).lower() for w in words)] or c
    exact = [r for r in named if str(r["symbol"]).upper() == root]
    return (exact or sorted(named, key=lambda r: len(str(r["symbol"]))))[:1], c

def discover(client):
    jobs, end_default = [], today_utc()
    try:
        fut = client.catalog("futures")
    except Exception as ex:
        fut = []; log(f"futures catalogue unavailable: {ex}")
    log("futures catalogue symbols: " + ", ".join(str(r.get("symbol")) for r in fut[:40]))
    for root, words in (("ES", ("s&p", "e-mini", "emini", "es ")), ("GC", ("gold",))):
        forced = os.environ.get(f"{root}_SYMBOL")
        pick, cands = pick_future(fut, root, words)
        row = next((r for r in fut if str(r.get("symbol")) == forced), None) if forced else (pick[0] if pick else None)
        if not row:
            log(f"ERROR: no futures symbol found for {root} (candidates: {[r.get('symbol') for r in cands]}). Set env {root}_SYMBOL.")
            continue
        first, last = parse_d(row.get("first")), parse_d(row.get("last"))
        start = first or date(2000, 1, 1); end = (last + timedelta(days=1)) if last else end_default
        end = min(end, end_default)
        log(f"{root} -> {row['symbol']} ({row.get('name')}) history {start} .. {end - timedelta(days=1)}")
        for tf in FUT_TFS:
            jobs.append({"symbol": str(row["symbol"]), "market": "futures", "tf": tf, "start": start, "end": end, "gz": False, "label": root})
    jobs.append({"symbol": "BTCUSDT", "market": "crypto", "tf": "1s", "start": BTC_START, "end": end_default, "gz": True, "label": "BTC"})
    return jobs

def job_dir(j): return ROOT / j["symbol"].replace("/", "_") / j["tf"]
def job_key(j): return f"{j['symbol']}_{j['tf']}"

# ---------- export & validation ----------
def fetch(client, j, s, e, raw):
    for i in range(8):
        try:
            return client.history(j["symbol"], market=j["market"], timeframe=j["tf"], start=str(s), end=str(e),
                                  format="csv", adjusted=False, dataframe=False, dest=str(raw))
        except Exception as ex:
            st = getattr(ex, "status", 0)
            if st in (0, 429) or st >= 500:
                w = min(2 ** i + random.random(), 300); log(f"HTTP {st}, retry in {w:.0f}s"); _sleep(w)
            else: raise
    raise RuntimeError("retries exhausted")

def tcol_of(df): return next(c for c in df.columns if "time" in c.lower() or c.lower() == "date")

def validate(df, s, e, est, tf):
    tcol = tcol_of(df); df[tcol] = pd.to_datetime(df[tcol], utc=True); raw_n = len(df)
    df = df[(df[tcol] >= utc(s)) & (df[tcol] < utc(e))].drop_duplicates(tcol).sort_values(tcol).reset_index(drop=True)
    cap = max_rows(s, e, tf)
    assert len(df) <= cap, f"{len(df)} rows exceeds the {cap} possible {tf} bars in [{s},{e})"
    assert df[tcol].is_monotonic_increasing and df[tcol].is_unique
    gap = int(df[tcol].diff().dt.total_seconds().max() or 0) if len(df) > 1 else 0
    return df, {"rows": len(df), "max_possible": cap, "fill": round(len(df) / cap, 4) if cap else 0, "max_gap_s": gap,
                "dropped_outside_range": raw_n - len(df), "estimate": est,
                "est_match": bool(est and abs(raw_n - est) <= max(1000, 0.01 * est)), "tcol": tcol,
                "first_ts": str(df[tcol].iloc[0]) if len(df) else None, "last_ts": str(df[tcol].iloc[-1]) if len(df) else None}

def verify(m):
    cur = D(m["start"])
    for c in m["chunks"]:
        if D(c["start"]) != cur: return False, f"gap/overlap at {cur} (chunk starts {c['start']})"
        cur = D(c["end"])
    return True, f"contiguous {m['start']} -> {cur}, {sum(c['rows'] for c in m['chunks']):,} rows"

def clamp_start(client, j):
    """Move start forward if the plan's history limit refuses it."""
    for _ in range(4):
        try: est_rows(client, j["market"], j["symbol"], j["tf"], j["start"], j["start"] + timedelta(days=7)); return
        except Exception as ex:
            code = getattr(ex, "code", "")
            if code in ("history-limit", "range-limit", "before-history"):
                found = re.findall(r"\d{4}-\d{2}-\d{2}", str(ex))
                new = D(found[-1]) if found else j["start"] + timedelta(days=365)
                if new <= j["start"]: new = j["start"] + timedelta(days=365)
                log(f"{job_key(j)}: start {j['start']} refused ({code}); using {new}"); j["start"] = new
            else: return

def run_job(client, j, info):
    d = job_dir(j); raw = d / "raw"; raw.mkdir(parents=True, exist_ok=True); mf = d / "manifest.json"
    m = json.loads(mf.read_text()) if mf.exists() else None
    if m is None:
        clamp_start(client, j)
        total_est = None
        try: total_est = est_rows(client, j["market"], j["symbol"], j["tf"], j["start"], j["end"])
        except Exception as ex: log(f"{job_key(j)}: total estimate unavailable: {ex}")
        m = {"symbol": j["symbol"], "timeframe": j["tf"], "market": j["market"], "start": str(j["start"]), "end": str(j["end"]),
             "total_estimate": total_est, "end_inclusive": None, "chunks": []}
        mf.write_text(json.dumps(m, indent=1))
    start, end = D(m["start"]), D(m["end"])
    info.update(start=m["start"], end=m["end"], total_days=(end - start).days, total_estimate=m["total_estimate"],
                max_rows=max_rows(start, end, j["tf"]))
    sync = lambda: info.update(chunks=len(m["chunks"]), rows=sum(c["rows"] for c in m["chunks"]),
                               covered_days=((D(m["chunks"][-1]["end"]) - start).days if m["chunks"] else 0))
    sync()
    while True:
        cur = D(m["chunks"][-1]["end"]) if m["chunks"] else start
        if cur >= end: break
        shift = timedelta(days=1) if m.get("end_inclusive") else timedelta(0)
        est_fn = lambda a, b: est_rows(client, j["market"], j["symbol"], j["tf"], a, b - shift)
        n = (end - cur).days
        dd = plan_days(est_fn, cur, end, int(ROW_CAP * SAFETY)); e = cur + timedelta(days=dd)
        for _ in range(6):                                                           # 413 => halve
            est = est_fn(cur, e); wait_for_budget(est)
            log(f"{job_key(j)} chunk {len(m['chunks'])+1}: {cur} -> {e} ({dd} d of {n} left, ~{est:,} rows)")
            try: path = fetch(client, j, cur, e - shift, raw); break
            except Exception as ex:
                if getattr(ex, "status", 0) == 413 and dd > 1: dd = max(1, dd // 2); e = cur + timedelta(days=dd); log("413 too wide, halving")
                else: raise
        df = pd.read_csv(path)
        if m.get("end_inclusive") is None:
            mx = pd.to_datetime(df[tcol_of(df)], utc=True).max()
            m["end_inclusive"] = bool(len(df) and mx >= utc(e)); log(f"server end inclusive: {m['end_inclusive']}")
        df, rep = validate(df, cur, e, est, j["tf"])
        sub = d / f"{cur.year}/{cur.month:02d}"; sub.mkdir(parents=True, exist_ok=True)
        fn = sub / f"{j['symbol'].replace('/','_')}_{j['tf']}_{cur}_{e}.csv{'.gz' if j['gz'] else ''}"
        df.to_csv(fn, index=False, compression="gzip" if j["gz"] else None)
        m["chunks"].append({"start": str(cur), "end": str(e), "file": fn.relative_to(d).as_posix(),
                            "sha256": hashlib.sha256(fn.read_bytes()).hexdigest(), **rep})
        mf.write_text(json.dumps(m, indent=1)); q_add(rep["rows"]); pathlib.Path(path).unlink(missing_ok=True); sync()
        if not rep["est_match"]: log(f"WARNING {job_key(j)}: rows {rep['rows']:,} vs estimate {est:,}")
        log(f"saved {fn.name}: {rep['rows']:,} rows, fill {rep['fill']:.1%}, max gap {rep['max_gap_s']}s")
    ok, msg = verify(m); log(("OK " if ok else "PROBLEM ") + job_key(j) + " " + msg)
    info["verified"] = ok

def run(client=None, jobs=None):
    if STATE["status"] in ("running", "waiting"): return
    STATE.update(status="running", jobs=[])
    try:
        ROOT.mkdir(exist_ok=True)
        client = client or get_client()
        try: log("usage: " + json.dumps(client.usage())[:300])
        except Exception as ex: log(f"usage() unavailable: {ex}")
        jobs = jobs or discover(client)
        STATE["jobs"] = [{"key": job_key(j), "label": j["label"], "symbol": j["symbol"], "tf": j["tf"], "status": "queued",
                          "gz": j["gz"], "rows": 0, "chunks": 0, "covered_days": 0, "total_days": (j["end"] - j["start"]).days} for j in jobs]
        errors = 0
        for j, info in zip(jobs, STATE["jobs"]):
            info["status"] = "running"
            try: run_job(client, j, info); info["status"] = "done"
            except Exception as ex:
                errors += 1; info["status"] = "error"; info["error"] = repr(ex); log(f"ERROR {job_key(j)}: {ex!r}")
        STATE["status"] = "done" if not errors else "done_with_errors"; log(f"finished, {errors} job(s) failed")
    except Exception as ex:
        STATE["status"] = "error"; log(f"ERROR: {ex!r}")

def start_async(client=None, jobs=None):
    if STATE["status"] not in ("running", "waiting"):
        threading.Thread(target=run, args=(client, jobs), daemon=True).start()
