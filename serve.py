"""Serves ./btc_1m (parquet files + manifest.json) on port 8000 with a directory listing.
Codespaces auto-forwards the port (private: only you can open it)."""
import http.server, socketserver, functools, pathlib
ROOT = pathlib.Path("btc_1m"); ROOT.mkdir(exist_ok=True)
H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(ROOT))
socketserver.ThreadingTCPServer.allow_reuse_address = True
with socketserver.ThreadingTCPServer(("0.0.0.0", 8000), H) as s:
    print("serving", ROOT.resolve(), "on :8000"); s.serve_forever()
