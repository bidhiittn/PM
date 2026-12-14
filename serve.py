"""Port 8000 page: start the download, watch progress, click icons to save files."""
import os, io, json, zipfile, pathlib, http.server, socketserver, urllib.parse
import downloader as D
OUT = D.OUT

PAGE = """<!doctype html><meta charset=utf-8><title>BTCUSDT 1m</title>
<style>body{font:15px system-ui;max-width:860px;margin:30px auto;padding:0 16px}
a.dl{text-decoration:none;font-size:20px;margin-right:8px}li{padding:3px 0;list-style:none}
button,.btn{padding:9px 16px;border:0;border-radius:6px;background:#111;color:#fff;font-size:15px;cursor:pointer;text-decoration:none;display:inline-block}
#log{background:#f4f4f4;padding:10px;border-radius:6px;font:12px monospace;white-space:pre-wrap;max-height:180px;overflow:auto}
.bar{height:10px;background:#ddd;border-radius:5px}.bar i{display:block;height:10px;background:#16a34a;border-radius:5px}</style>
<h2>BTCUSDT 1-minute data (2020-01-01 &rarr; 2025-12-31 UTC)</h2>
<p><button onclick="fetch('/start',{method:'POST'})">Start / resume download</button>
 <a class=btn href="/all.zip">&#11015; Download all (zip)</a></p>
<p id=st></p><div class=bar><i id=pb style="width:0"></i></div><p><div id=log></div></p>
<h3>Files</h3><ul id=files></ul>
<script>
async function tick(){
 const s=await (await fetch('/status')).json();
 st.textContent=s.status.toUpperCase()+' - '+s.message; pb.style.width=(100*s.batch/s.total)+'%';
 log.textContent=s.log.join('\\n'); log.scrollTop=log.scrollHeight;
 files.innerHTML=s.files.map(f=>`<li><a class=dl href="/f/${f.path}" download title="Download">&#11015;</a>${f.path} <small>(${f.mb} MB)</small></li>`).join('')||'<li>No files yet.</li>';
}
tick(); setInterval(tick,2000);
</script>"""

def files():
    return [{"path": p.relative_to(OUT).as_posix(), "mb": round(p.stat().st_size/1e6, 1)}
            for p in sorted(OUT.rglob("*")) if p.is_file() and "raw" not in p.parts and p.suffix in (".csv", ".json")]

class H(http.server.BaseHTTPRequestHandler):
    def _send(self, body, ctype="text/html", code=200, extra=None):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        path = urllib.parse.unquote(self.path.split("?")[0])
        if path == "/": return self._send(PAGE.encode())
        if path == "/status":
            return self._send(json.dumps({**D.STATE, "files": files()}).encode(), "application/json")
        if path == "/all.zip":
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for f in files(): z.write(OUT / f["path"], f["path"])
            return self._send(buf.getvalue(), "application/zip", extra={"Content-Disposition": "attachment; filename=btcusdt_1m.zip"})
        if path.startswith("/f/"):
            p = (OUT / path[3:]).resolve()
            if OUT.resolve() in p.parents and p.is_file() and "raw" not in p.parts:
                return self._send(p.read_bytes(), "application/octet-stream", extra={"Content-Disposition": f'attachment; filename="{p.name}"'})
        self._send(b"not found", "text/plain", 404)
    def do_POST(self):
        if self.path == "/start":
            if not os.environ.get("LSE_API_KEY") and not os.environ.get("FAKE"):
                D.log("ERROR: LSE_API_KEY secret is not set in this Codespace"); D.STATE["status"] = "error"
            else: D.start_async()
            return self._send(b"ok", "text/plain")
        self._send(b"", "text/plain", 404)
    def log_message(self, *a): pass

if __name__ == "__main__":
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    if os.environ.get("LSE_API_KEY"): D.start_async()      # auto-start when the key is available
    with socketserver.ThreadingTCPServer(("0.0.0.0", 8000), H) as s:
        print("serving on :8000", flush=True); s.serve_forever()
