"""Port 8000: start/monitor downloads, click icons to save any CSV, or stream a merged CSV / zip."""
import os, json, zipfile, shutil, pathlib, http.server, socketserver, urllib.parse
import downloader as D
ROOT = D.ROOT

PAGE = """<!doctype html><meta charset=utf-8><title>Market data</title>
<style>body{font:14px system-ui;max-width:980px;margin:24px auto;padding:0 14px}h3{margin:22px 0 6px}
table{border-collapse:collapse;width:100%}td,th{padding:5px 8px;border-bottom:1px solid #ddd;text-align:left}
a.dl{text-decoration:none;font-size:18px;margin-right:6px}button,.btn{padding:8px 14px;border:0;border-radius:6px;background:#111;color:#fff;font-size:14px;cursor:pointer;text-decoration:none;display:inline-block;margin-right:6px}
.btn.s{padding:3px 9px;font-size:12px}#log{background:#f4f4f4;padding:10px;border-radius:6px;font:12px monospace;white-space:pre-wrap;max-height:200px;overflow:auto}
.bar{height:8px;background:#ddd;border-radius:4px;min-width:90px}.bar i{display:block;height:8px;background:#16a34a;border-radius:4px}
details{margin:2px 0}summary{cursor:pointer}small{color:#666}</style>
<h2>ES / GC futures + BTCUSDT 1s</h2>
<p><button onclick="fetch('/start',{method:'POST'})">Start / resume</button><a class=btn href="/all.zip">&#11015; Everything (zip)</a></p>
<p id=st></p><table id=jobs></table><h3>Log</h3><div id=log></div><h3>Files</h3><div id=files></div>
<script>
const n=x=>(x||0).toLocaleString();
async function tick(){
 const s=await (await fetch('/status')).json();
 st.innerHTML='<b>'+s.status.toUpperCase()+'</b> &mdash; '+s.message+(s.resume_at?' <b>(resume '+s.resume_at+')</b>':'')+' <small>24h rows used: '+n(s.used_24h)+' / 12,500,000</small>';
 jobs.innerHTML='<tr><th>Job<th>Status<th>Range<th>Rows<th>Est. total<th>Progress'+s.jobs.map(j=>`<tr><td>${j.symbol} ${j.tf}<td>${j.status}${j.error?' <small>'+j.error+'</small>':''}<td><small>${j.start||''} &rarr; ${j.end||''}</small><td>${n(j.rows)}<td>${n(j.total_estimate)}<td><div class=bar><i style="width:${100*(j.covered_days||0)/(j.total_days||1)}%"></i></div>`).join('');
 log.textContent=s.log.join('\\n'); log.scrollTop=log.scrollHeight;
 const g={}; s.files.forEach(f=>(g[f.job]=g[f.job]||[]).push(f));
 files.innerHTML=Object.keys(g).sort().map(k=>{const [sym,tf]=k.split('/');const plain=!g[k][0].path.endsWith('.gz');
  return `<details><summary><b>${sym} ${tf}</b> <small>(${g[k].length} files)</small> ${plain?`<a class="btn s" href="/merged/${sym}/${tf}.csv">&#11015; merged CSV</a>`:''}</summary>`+
  g[k].map(f=>`<div><a class=dl href="/f/${f.path}" download title="Download">&#11015;</a>${f.path.split('/').pop()} <small>${f.mb} MB &middot; ${n(f.rows)} rows</small></div>`).join('')+'</details>'}).join('')||'<small>No files yet.</small>';
}
tick(); setInterval(tick,3000);
</script>"""

def manifests():
    for mf in sorted(ROOT.glob("*/*/manifest.json")):
        try: yield mf.parent, json.loads(mf.read_text())
        except Exception: pass

def files():
    out = []
    for d, m in manifests():
        for c in m["chunks"]:
            p = d / c["file"]
            if p.is_file(): out.append({"job": f"{d.parent.name}/{d.name}", "path": p.relative_to(ROOT).as_posix(),
                                        "mb": round(p.stat().st_size / 1e6, 1), "rows": c["rows"]})
    return out

class Unseekable:
    def __init__(s, f): s.f = f
    def write(s, b): s.f.write(b); return len(b)
    def flush(s): s.f.flush()

class H(http.server.BaseHTTPRequestHandler):
    def _send(self, body, ctype="text/html", code=200, extra=None):
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(body)
    def _stream_head(self, ctype, name):
        self.send_response(200); self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", f'attachment; filename="{name}"'); self.end_headers()
    def do_GET(self):
        path = urllib.parse.unquote(self.path.split("?")[0])
        try:
            if path == "/": return self._send(PAGE.encode())
            if path == "/status": return self._send(json.dumps({**D.STATE, "files": files()}).encode(), "application/json")
            if path == "/all.zip":                                   # streamed, constant memory
                self._stream_head("application/zip", "market_data.zip")
                with zipfile.ZipFile(Unseekable(self.wfile), "w", zipfile.ZIP_STORED, allowZip64=True) as z:
                    for f in files(): z.write(ROOT / f["path"], f["path"])
                    for d, _ in manifests(): z.write(d / "manifest.json", (d / "manifest.json").relative_to(ROOT).as_posix())
                return
            if path.startswith("/merged/"):                          # <SYM>/<tf>.csv : one CSV, header once
                sym, tf = path[8:].rsplit(".", 1)[0].split("/"); d = ROOT / sym / tf; m = json.loads((d / "manifest.json").read_text())
                self._stream_head("text/csv", f"{sym}_{tf}.csv")
                for i, c in enumerate(m["chunks"]):
                    with open(d / c["file"], "rb") as f:
                        if i: f.readline()
                        shutil.copyfileobj(f, self.wfile, 1 << 20)
                return
            if path.startswith("/f/"):
                p = (ROOT / path[3:]).resolve()
                if ROOT.resolve() in p.parents and p.is_file() and "raw" not in p.parts:
                    self.send_response(200); self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(p.stat().st_size))
                    self.send_header("Content-Disposition", f'attachment; filename="{p.name}"'); self.end_headers()
                    with open(p, "rb") as f: shutil.copyfileobj(f, self.wfile, 1 << 20)
                    return
            self._send(b"not found", "text/plain", 404)
        except (BrokenPipeError, ConnectionResetError): pass
        except Exception as ex: D.log(f"HTTP error on {path}: {ex!r}")
    def do_POST(self):
        if self.path == "/start": D.start_async(); return self._send(b"ok", "text/plain")
        self._send(b"", "text/plain", 404)
    def log_message(self, *a): pass

if __name__ == "__main__":
    ROOT.mkdir(exist_ok=True); socketserver.ThreadingTCPServer.allow_reuse_address = True
    D.start_async()                                                  # auto-start / auto-resume on attach
    with socketserver.ThreadingTCPServer(("0.0.0.0", 8000), H) as s:
        print("serving on :8000", flush=True); s.serve_forever()
