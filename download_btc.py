"""BTC 1m downloader. Run:  python download_btc.py   (key from env LSE_API_KEY, a Codespaces secret)."""
import os, io, json, time, random, zipfile, hashlib, pathlib
from datetime import datetime, timezone
import pandas as pd, requests

API_KEY = os.environ["LSE_API_KEY"]
SYMBOL, TF = "BTCUSDT", "1m"          # matches LSE catalog (crypto)
OUT = pathlib.Path("btc_1m"); OUT.mkdir(exist_ok=True)
MANIFEST = OUT / "manifest.json"
ROW_CAP, DAILY_CAP = 2_500_000, 12_500_000
BATCHES = [("2020-01-01T00:00:00Z", "2024-10-01T00:00:00Z"),
           ("2024-10-01T00:00:00Z", "2026-01-01T00:00:00Z")]

def expected(s, e):
    return int((pd.Timestamp(e) - pd.Timestamp(s)).total_seconds() // 60)

def export_csv_zip(start, end):
    """TODO: fill from the LSE /docs page (endpoint, auth header, param names).
    Must return zip bytes for [start, end) with ISO timestamps. Call r.raise_for_status()."""
    raise NotImplementedError("paste the export endpoint details")

def with_backoff(fn, *a, tries=8):
    for i in range(tries):
        try:
            return fn(*a)
        except requests.HTTPError as ex:
            c = ex.response.status_code
            if c == 429 or c >= 500:
                time.sleep(float(ex.response.headers.get("Retry-After", 0)) or min(2**i + random.random(), 300))
            else:
                raise
    raise RuntimeError("retries exhausted")

def load():
    return json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {"chunks": {}, "rows_today": 0, "window_start": None}
def save(m): MANIFEST.write_text(json.dumps(m, indent=2))

def run():
    m = load()
    for s, e in BATCHES:
        key = f"{s}_{e}"
        if m["chunks"].get(key, {}).get("status") == "validated":
            continue
        exp = expected(s, e); assert exp <= ROW_CAP
        now = time.time(); m["window_start"] = m["window_start"] or now
        if now - m["window_start"] >= 86400: m["rows_today"], m["window_start"] = 0, now
        if m["rows_today"] + exp > DAILY_CAP:
            m["resume_at"] = datetime.fromtimestamp(m["window_start"] + 86400, timezone.utc).isoformat()
            save(m); print("paused, resume at", m["resume_at"]); return
        z = with_backoff(export_csv_zip, s, e)
        with zipfile.ZipFile(io.BytesIO(z)) as zf:
            df = pd.concat(pd.read_csv(zf.open(n)) for n in zf.namelist() if n.endswith(".csv"))
        df["timestamp"] = pd.to_datetime(df["timestamp"], utc=True)
        df = df[(df.timestamp >= s) & (df.timestamp < e)].drop_duplicates("timestamp").sort_values("timestamp")
        assert len(df) == exp, f"row mismatch {len(df)} != {exp}"
        for (y, mo), g in df.groupby([df.timestamp.dt.year, df.timestamp.dt.month]):
            p = OUT / f"{y}/{mo:02d}"; p.mkdir(parents=True, exist_ok=True)
            g.to_parquet(p / f"BTCUSDT_1m_{y}{mo:02d}.parquet", index=False)
        m["chunks"][key] = {"status": "validated", "rows": len(df), "sha256": hashlib.sha256(z).hexdigest()}
        m["rows_today"] += len(df); save(m); print("validated", key, len(df))

if __name__ == "__main__":
    run()
