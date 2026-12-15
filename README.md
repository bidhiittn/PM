# PM - market data downloader

Open the Codespace -> port 8000 opens automatically (private). Downloads start/resume by themselves.

Jobs (shared 12.5M-rows / rolling-24h budget, <=2.5M rows per request):
ES + GC futures at 30m, 15m, 5m, 1m (full history the catalogue lists), then BTCUSDT 1s from 2020-01-01.
Files: `data/<SYMBOL>/<TF>/YYYY/MM/*.csv` (1s = `.csv.gz`) + `manifest.json`. Page has a download icon per file,
a merged CSV per job, and a streamed zip of everything. Override symbols with env `ES_SYMBOL` / `GC_SYMBOL`.
