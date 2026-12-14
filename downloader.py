"""BTCUSDT 1m downloader using the official lse-data SDK. Key: env LSE_API_KEY, else the temporary fallback below."""
import os, json, time, random, hashlib, pathlib, threading
from datetime import datetime, timezone
import pandas as pd

os.environ.setdefault("LSE_API_KEY", "lse_live_8506913d9895b904400ea89fd668bfbd")  # TEMPORARY: revoke after session
OUT = pathlib.Path("btc_1m"); OUT.mkdir(exist_ok=True)
RAW = OUT / "raw"; RAW.mkdir(exist_ok=True)
MANIFEST = OUT / "manifest.json"
SYMBOL, MARKET, TF = "BTCUSDT", "crypto", "1m"
ROW_CAP, DAILY_CAP = 2_500_000, 12_500_000
# [start, end) UTC. 1,735 days = 2,498,400 rows ; 457 days = 658,080 rows (total 3,156,480)
BATCHES = [("2020-01-01", "2024-10-01"), ("2024-10-01", "2026-01-01")]

STATE = {"status": "idle", "message": "", "batch": 0, "total": len(BATCHES), "log": []}
_lock = threading.Lock()

def log(msg):
    with _lock:
        STATE["message"] = msg; STATE["log"] = (STATE["log"] + [f"{datetime.now(timezone.utc):%H:%M:%S} {msg}"])[-40:]
    print(msg, flush=True)

def expected(s, e): return int((pd.Timestamp(e, tz="UTC") - pd.Timestamp(s, tz="UTC")).total_seconds() // 60)
def load(): return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {"chunks": {}, "rows_today": 0, "window_start": None}
def save(m): MANIFEST.write_text(json.dumps(m, indent=2))

def get_client():
    from lse import LSE
    return LSE(api_key=os.environ["LSE_API_KEY"])

def fetch(client, s, e):
    """One export [s, e) -> path of CSV file. Retries 429/5xx with exponential backoff."""
    for i in range(8):
        try:
            return client.history(SYMBOL, market=MARKET, timeframe=TF, start=s, end=e,
                                  format="csv", adjusted=False, dataframe=False, dest=str(RAW))
        except Exception as ex:
            st = getattr(ex, "status", 0)
            if st in (0, 429) or st >= 500:
                wait = min(2 ** i + random.random(), 300); log(f"HTTP {st}, retry in {wait:.0f}s"); time.sleep(wait)
            else:
                raise
    raise RuntimeError("retries exhausted")

def run(fetch_fn=None):
    if STATE["status"] == "running": return
    STATE.update(status="running", batch=0)
    try:
        client = None if fetch_fn else get_client()
        m = load()
        for n, (s, e) in enumerate(BATCHES, 1):
            STATE["batch"] = n - 1
            key = f"{s}_{e}"
            if m["chunks"].get(key, {}).get("status") == "validated":
                log(f"batch {n} already validated"); continue
            exp = expected(s, e); assert exp <= ROW_CAP
            now = time.time(); m["window_start"] = m["window_start"] or now
            if now - m["window_start"] >= 86400: m["rows_today"], m["window_start"] = 0, now
            if m["rows_today"] + exp > DAILY_CAP:
                m["resume_at"] = datetime.fromtimestamp(m["window_start"] + 86400, timezone.utc).isoformat(); save(m)
                STATE.update(status="paused"); log("daily cap reached, resume at " + m["resume_at"]); return
            log(f"batch {n}/{len(BATCHES)}: requesting {s} -> {e} (~{exp:,} rows)")
            path = (fetch_fn or (lambda a, b: fetch(client, a, b)))(s, e)
            df = pd.read_csv(path)
            tcol = next(c for c in df.columns if "time" in c.lower() or c.lower() == "date")
            df[tcol] = pd.to_datetime(df[tcol], utc=True)
            df = df[(df[tcol] >= pd.Timestamp(s, tz="UTC")) & (df[tcol] < pd.Timestamp(e, tz="UTC"))]
            df = df.drop_duplicates(tcol).sort_values(tcol)
            if len(df) != exp:   # real gaps are kept but reported, never silently ignored
                log(f"WARNING batch {n}: {len(df):,} rows vs {exp:,} expected ({exp-len(df):,} missing minutes)")
            for (y, mo), g in df.groupby([df[tcol].dt.year, df[tcol].dt.month]):
                p = OUT / f"{y}/{mo:02d}"; p.mkdir(parents=True, exist_ok=True)
                g.to_csv(p / f"BTCUSDT_1m_{y}{mo:02d}.csv", index=False)
            m["chunks"][key] = {"status": "validated", "rows": len(df), "expected": exp,
                                "complete": len(df) == exp, "sha256": hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()}
            m["rows_today"] += len(df); save(m); log(f"batch {n} saved ({len(df):,} rows)")
        STATE.update(status="done", batch=len(BATCHES)); log("all batches complete")
    except Exception as ex:
        STATE.update(status="error"); log(f"ERROR: {ex}")

def start_async(fetch_fn=None):
    if STATE["status"] != "running": threading.Thread(target=run, args=(fetch_fn,), daemon=True).start()
