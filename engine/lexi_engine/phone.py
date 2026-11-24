"""Phone-as-camera over local Wi-Fi.

The desktop starts a small HTTP server on the LAN and shows a QR code with
    http://<lan-ip>:<port>/p/<token>
The phone opens that page in its normal browser (nothing to install) and shoots
with its NATIVE camera via <input type="file" accept="image/*" capture="environment">.
Why native camera and not getUserMedia: browsers only allow getUserMedia on HTTPS,
which on a LAN IP means a self-signed-cert warning; the native camera also gives
full sensor resolution + phone HDR/focus, which is what matters for archival scans.

Each upload is written to inbox/<token>/ and handed to `on_capture(path)` which the
RPC server uses to add the page to the bound item and push an event to the UI.

Live mode (v1.7): when `cryptography` is available the session ALSO listens with HTTPS on
port+1, using a certificate from the station's own name-constrained CA (localca.py). The phone
installs that CA once (ca.crt link on the basic page / QR on the Scan screen); then
https://<ip>:<port+1>/p/<token>/live shows the live camera with the page outline and a
sharpness check from the desktop (POST preview → scan.detect), full-resolution capture
(ImageCapture.takePhoto where supported), hands-free auto-capture when the page is steady,
sharp and different from the last shot, and a spoken "next page" cue (ទំព័របន្ទាប់).
"""
from __future__ import annotations

import io
import json
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import urlparse

MAX_UPLOAD = 60 * 1024 * 1024
MAGIC = {b"\xff\xd8\xff": ".jpg", b"\x89PNG": ".png"}


def lan_ip() -> str:
    """The address phones should use. LEXI_PHONE_IP picks one on stations with several networks."""
    import os
    if os.environ.get("LEXI_PHONE_IP"):
        return os.environ["LEXI_PHONE_IP"]
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))  # no packet is sent; just picks the LAN interface
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def qr_svg(text: str) -> str:
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(text, image_factory=qrcode.image.svg.SvgPathImage, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


PAGE = """<!doctype html><html lang="km"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Lexi Digital Scan</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0F1218;color:#E7EAF0;font-family:'Kantumruy Pro',system-ui,sans-serif;
min-height:100vh;display:flex;flex-direction:column}
header{padding:18px;display:flex;align-items:center;gap:10px}
.logo{width:32px;height:32px;border-radius:8px;background:#1E4FB8}
.t{font-weight:600}.s{font-size:13px;color:#9FE3B5}
main{flex:1;padding:0 18px;display:flex;flex-direction:column;gap:14px}
.card{background:#1B202B;border-radius:14px;padding:14px}
.k{font-size:12px;color:#8F98A8}.v{font-size:16px;font-weight:600;margin-top:2px}
.grid{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.grid img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:6px;background:#2A2F3A}
.status{font-size:13px;color:#C9CFDA;min-height:20px}
footer{padding:16px 18px 34px;display:flex;flex-direction:column;gap:10px}
label.btn{display:flex;align-items:center;justify-content:center;height:64px;border-radius:16px;font-size:18px;
font-weight:700;background:#1E4FB8;color:#fff}
label.alt{height:50px;font-size:15px;font-weight:500;background:#1B202B;border:1px solid #3A4150}
input{display:none}
.err{color:#FF9B9B}
</style></head><body>
<header><div class="logo"></div><div><div class="t">Lexi Digital Scan</div>
<div class="s" id="conn">ភ្ជាប់ជាមួយកុំព្យូទ័រ · Connected</div></div></header>
<main>
 <div class="card"><div class="k">Scanning into · កំពុងស្កេនចូល</div><div class="v" id="item">…</div>
 <div class="k" id="count" style="margin-top:6px"></div></div>
 <div class="status" id="status"></div>
 <div class="grid" id="grid"></div>
 <div class="card k">Tips: lay the page flat, fill the frame, avoid shadows. Turn off flash for glossy photos.<br>
 ដាក់ទំព័រឲ្យរាបស្មើ ពេញស៊ុម ជៀសវាងស្រមោល។</div>
</main>
<footer>
 <label class="btn">ថតទំព័របន្ទាប់ · Take photo<input id="cam" type="file" accept="image/*" capture="environment"></label>
 <label class="btn alt">Choose from gallery · ជ្រើសពីរូបថត<input id="gal" type="file" accept="image/*" multiple></label>
 <a id="live" class="btn alt" style="display:none;align-items:center;justify-content:center;height:50px;border-radius:16px;color:#fff;text-decoration:none;border:1px solid #3A4150">Live camera · កាមេរ៉ាផ្ទាល់</a>
 <a id="ca" class="k" style="display:none;text-align:center;color:#8FB4FF">First time? Install the station certificate · ដំឡើងវិញ្ញាបនបត្រ</a>
</footer>
<script>
const base = location.pathname.replace(/\\/$/, '');
const $ = (id) => document.getElementById(id);
async function state(){
  try{ const r = await fetch(base + '/state'); if(!r.ok) throw 0; const s = await r.json();
    $('item').textContent = s.title || 'Inbox'; $('count').textContent = s.pages + ' pages · ' + s.profile;
    $('conn').textContent = 'ភ្ជាប់ជាមួយ ' + s.desktop + ' · Connected'; $('conn').className='s';
    if (s.live_url){ $('live').href = s.live_url; $('live').style.display='flex'; $('ca').href = s.ca_url; $('ca').style.display='block'; }
  }catch(e){ $('conn').textContent = 'Disconnected — check Wi-Fi'; $('conn').className='s err'; }
}
async function send(files){
  for (const f of files){
    $('status').textContent = 'Sending ' + f.name + ' (' + Math.round(f.size/1024) + ' KB)…';
    const img = document.createElement('img'); img.src = URL.createObjectURL(f); $('grid').prepend(img);
    try{
      const r = await fetch(base + '/upload', {method:'POST', headers:{'Content-Type': f.type || 'image/jpeg'}, body: f});
      const j = await r.json(); if(!r.ok) throw new Error(j.error || r.status);
      $('status').textContent = 'Page ' + j.seq + ' saved ✓';
    }catch(e){ $('status').innerHTML = '<span class="err">Failed: ' + e.message + '</span>'; img.style.opacity=.3; }
  }
  state();
}
$('cam').onchange = (e) => { send([...e.target.files]); e.target.value=''; };
$('gal').onchange = (e) => { send([...e.target.files]); e.target.value=''; };
state(); setInterval(state, 4000);
</script></body></html>"""


LIVE_PAGE = """<!doctype html><html lang="km"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Lexi Digital Scan · Live</title>
<style>
*{box-sizing:border-box}html,body{margin:0;height:100%;background:#000;color:#fff;font-family:'Kantumruy Pro',system-ui,sans-serif;overflow:hidden}
#wrap{position:fixed;inset:0}video{width:100%;height:100%;object-fit:contain;background:#000}
svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
#top{position:absolute;top:0;left:0;right:0;padding:14px 16px;display:flex;gap:10px;align-items:center;background:linear-gradient(#000a,#0000)}
#title{font-weight:700;font-size:15px;flex:1;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pill{font-size:13px;padding:5px 10px;border-radius:999px;background:#ffffff22}
.ok{background:#1E8E4F}.warn{background:#B7791F}.bad{background:#A12828}
#bottom{position:absolute;left:0;right:0;bottom:0;padding:16px 18px 30px;display:flex;align-items:center;gap:16px;background:linear-gradient(#0000,#000c)}
#shoot{width:78px;height:78px;border-radius:50%;border:5px solid #fff;background:#1E4FB8;flex:none}
#shoot:active{transform:scale(.94)}
label{font-size:14px;display:flex;gap:8px;align-items:center}
input[type=checkbox]{width:22px;height:22px}
#msg{position:absolute;top:58px;left:16px;right:16px;font-size:14px;color:#FFE08A;text-shadow:0 1px 2px #000}
#flash{position:absolute;inset:0;background:#fff;opacity:0;transition:opacity .25s;pointer-events:none}
</style></head><body><div id="wrap">
<video id="v" playsinline muted autoplay></video>
<svg id="ov" viewBox="0 0 1000 1000" preserveAspectRatio="none"><polygon id="poly" points="" fill="#1E4FB822" stroke="#4C8DFF" stroke-width="6"/></svg>
<div id="flash"></div>
<div id="top"><div id="title">…</div><span class="pill" id="sharp">…</span><span class="pill" id="cnt">0</span></div>
<div id="msg"></div>
<div id="bottom">
 <button id="shoot" aria-label="Take photo · ថត"></button>
 <div style="display:flex;flex-direction:column;gap:10px">
  <label><input type="checkbox" id="auto"> Auto · ថតដោយស្វ័យប្រវត្តិ</label>
  <label><input type="checkbox" id="voice" checked> Voice cue · សំឡេង</label>
 </div>
</div></div>
<script>
const base = location.pathname.replace(/\\/live\\/?$/, '');
const $ = (id) => document.getElementById(id);
const v = $('v'); let track = null, cap = null, busy = false, lastCorners = null, steady = 0, lastSig = null, count = 0, lastShot = 0;
function say(t){ if(!$('voice').checked || !window.speechSynthesis) return; const u = new SpeechSynthesisUtterance(t); u.lang = 'km-KH'; speechSynthesis.speak(u); }
async function start(){
  try{
    const s = await navigator.mediaDevices.getUserMedia({video:{facingMode:{ideal:'environment'}, width:{ideal:4096}, height:{ideal:3072}}, audio:false});
    v.srcObject = s; track = s.getVideoTracks()[0];
    if (window.ImageCapture) { try { cap = new ImageCapture(track); } catch(e) { cap = null; } }
    try { await track.applyConstraints({advanced:[{focusMode:'continuous'}]}); } catch(e) {}
    loop();
  }catch(e){ $('msg').textContent = 'Camera blocked: ' + e.message + ' — install the station certificate first, or use the basic page.'; }
}
function frame(maxSide){
  const w = v.videoWidth, h = v.videoHeight; if(!w) return null;
  const k = Math.min(1, maxSide / Math.max(w, h)); const c = document.createElement('canvas');
  c.width = Math.round(w*k); c.height = Math.round(h*k); c.getContext('2d').drawImage(v, 0, 0, c.width, c.height); return c;
}
function signature(c){ // 16x16 grey thumbnail → "has the page changed since the last shot?"
  const t = document.createElement('canvas'); t.width = 16; t.height = 16; const g = t.getContext('2d'); g.drawImage(c, 0, 0, 16, 16);
  const d = g.getImageData(0,0,16,16).data; const o = []; for(let i=0;i<d.length;i+=4) o.push((d[i]+d[i+1]+d[i+2])/3); return o;
}
function diff(a,b){ if(!a||!b) return 255; let s=0; for(let i=0;i<a.length;i++) s+=Math.abs(a[i]-b[i]); return s/a.length; }
function moved(a,b){ if(!a||!b) return 1; let m=0; for(let i=0;i<4;i++) m=Math.max(m, Math.abs(a[i][0]-b[i][0]), Math.abs(a[i][1]-b[i][1])); return m; }
async function loop(){
  const c = frame(640);
  if (c && !busy){
    try{
      const blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.7));
      const r = await fetch(base + '/preview', {method:'POST', body: blob}); const d = await r.json();
      const poly = $('poly');
      if (d.corners){ poly.setAttribute('points', d.corners.map(p => (p[0]*1000)+','+(p[1]*1000)).join(' ')); }
      else poly.setAttribute('points', '');
      const sh = $('sharp'); sh.textContent = d.blurry ? 'Blurry · ព្រិល' : d.corners ? 'Sharp ✓' : 'No page'; sh.className = 'pill ' + (d.blurry ? 'bad' : d.corners ? 'ok' : 'warn');
      steady = (d.corners && !d.blurry && moved(d.corners, lastCorners) < 0.015) ? steady + 1 : 0; lastCorners = d.corners;
      if ($('auto').checked && steady >= 3 && Date.now() - lastShot > 2500 && diff(signature(c), lastSig) > 12) await shoot();
    }catch(e){ $('sharp').textContent = 'Offline'; $('sharp').className = 'pill bad'; }
  }
  setTimeout(loop, 450);
}
async function shoot(){
  if (busy) return; busy = true; $('flash').style.opacity = .7; setTimeout(() => $('flash').style.opacity = 0, 180);
  if (navigator.vibrate) navigator.vibrate(60);
  try{
    let blob = null;
    if (cap) { try { blob = await cap.takePhoto(); } catch(e) { blob = null; } }   // full sensor resolution where supported
    if (!blob){ const c = frame(8192); blob = await new Promise(r => c.toBlob(r, 'image/jpeg', 0.95)); }
    const r = await fetch(base + '/upload', {method:'POST', headers:{'Content-Type':'image/jpeg'}, body: blob});
    const j = await r.json(); if(!r.ok) throw new Error(j.error || r.status);
    count++; $('cnt').textContent = j.seq; lastShot = Date.now(); const c = frame(640); lastSig = c ? signature(c) : null; steady = 0;
    $('msg').textContent = 'Page ' + j.seq + ' saved ✓ — turn the page · បើកទំព័របន្ទាប់'; say('ទំព័របន្ទាប់');
  }catch(e){ $('msg').textContent = 'Failed: ' + e.message; say('បរាជ័យ'); }
  busy = false;
}
$('shoot').onclick = shoot;
fetch(base + '/state').then(r => r.json()).then(s => { $('title').textContent = s.title || 'Inbox'; $('cnt').textContent = s.pages; });
start();
</script></body></html>"""


class PhoneSession:
    def __init__(self, inbox: Path, on_capture: Callable[[Path, "PhoneSession"], dict],
                 info: Callable[["PhoneSession"], dict], port: int = 8790, item_id: str | None = None,
                 on_preview: Callable[[bytes], dict] | None = None, https: bool = True):
        self.token = secrets.token_urlsafe(9)
        self.item_id = item_id
        self.inbox = inbox / self.token
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.on_capture = on_capture
        self.info = info
        self.count = 0
        self.lock = threading.Lock()
        self.started = time.time()
        self.on_preview = on_preview
        self.previews = 0
        session = self

        class H(BaseHTTPRequestHandler):
            server_version = "LexiScan/1"

            def log_message(self, *a):  # keep stdout clean for JSON-RPC
                pass

            def _json(self, code, obj):
                b = json.dumps(obj, ensure_ascii=False).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(b)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(b)

            def _auth(self) -> str | None:
                parts = urlparse(self.path).path.strip("/").split("/")
                if len(parts) >= 2 and parts[0] == "p" and secrets.compare_digest(parts[1], session.token):
                    return "/".join(parts[2:])
                return None

            def do_GET(self):
                sub = self._auth()
                if sub is None:
                    return self._json(404, {"error": "not found"})
                if sub == "":
                    b = PAGE.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(b)))
                    self.end_headers()
                    return self.wfile.write(b)
                if sub == "state":
                    return self._json(200, {**session.info(session), "live_url": session.live_url,
                                            "ca_url": f"{session.url}/ca.crt" if session.live_url else None})
                if sub == "live":
                    b = LIVE_PAGE.encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(b)))
                    self.send_header("Permissions-Policy", "camera=(self)")
                    self.end_headers()
                    return self.wfile.write(b)
                if sub == "ca.crt" and session.live_url:
                    from . import localca
                    der = localca.ensure_ca()["der"]
                    self.send_response(200)
                    self.send_header("Content-Type", "application/x-x509-ca-cert")
                    self.send_header("Content-Disposition", 'attachment; filename="LexiScan-station-CA.crt"')
                    self.send_header("Content-Length", str(len(der)))
                    self.end_headers()
                    return self.wfile.write(der)
                return self._json(404, {"error": "not found"})

            def do_POST(self):
                sub = self._auth()
                if sub == "preview" and session.on_preview:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n <= 0 or n > 2 * 1024 * 1024:
                        return self._json(413, {"error": "preview frame too large"})
                    try:
                        session.previews += 1
                        return self._json(200, session.on_preview(self.rfile.read(n)))
                    except Exception as e:
                        return self._json(200, {"corners": None, "blurry": True, "error": str(e)[:200]})
                if sub != "upload":
                    return self._json(404, {"error": "not found"})
                n = int(self.headers.get("Content-Length") or 0)
                if n <= 0 or n > MAX_UPLOAD:
                    return self._json(413, {"error": "empty or too large (max 60 MB)"})
                data = self.rfile.read(n)
                ext = next((e for m, e in MAGIC.items() if data.startswith(m)), None)
                if not ext and data[4:12] in (b"ftypheic", b"ftypheix", b"ftyphevc", b"ftypmif1", b"ftypmsf1"):
                    ext = ".heic"  # iPhone "High Efficiency" photos are fine too
                if not ext:
                    return self._json(415, {"error": "only JPEG, PNG or HEIC photos"})
                with session.lock:
                    session.count += 1
                    path = session.inbox / f"{session.count:04d}{ext}"
                    path.write_bytes(data)
                try:
                    res = session.on_capture(path, session)
                except Exception as e:  # report to phone, keep server alive
                    return self._json(500, {"error": str(e)})
                return self._json(200, res)

        self.httpd = ThreadingHTTPServer(("0.0.0.0", port), H)
        self.port = self.httpd.server_address[1]
        self.ip = lan_ip()
        self.url = f"http://{self.ip}:{self.port}/p/{self.token}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.httpsd, self.live_url, self.live_error = None, None, None
        if https:
            self._start_https(H, port)

    def _start_https(self, handler, port: int) -> None:
        import ssl

        from . import localca

        if not localca.available():
            self.live_error = "live camera needs the cryptography package"
            return
        if not localca.private(self.ip):
            self.live_error = f"live camera only on a private network (this station is {self.ip})"
            return
        try:
            chain, key = localca.server_cert([self.ip, "127.0.0.1"])
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(chain, key)
            self.httpsd = ThreadingHTTPServer(("0.0.0.0", port + 1 if port else 0), handler)
            self.httpsd.socket = ctx.wrap_socket(self.httpsd.socket, server_side=True)
            self.https_port = self.httpsd.server_address[1]
            self.live_url = f"https://{self.ip}:{self.https_port}/p/{self.token}/live"
            threading.Thread(target=self.httpsd.serve_forever, daemon=True).start()
        except Exception as e:  # the basic page keeps working
            self.httpsd, self.live_url, self.live_error = None, None, f"live camera unavailable: {e}"

    def describe(self) -> dict:
        d = {"token": self.token, "url": self.url, "ip": self.ip, "port": self.port,
             "item_id": self.item_id, "captures": self.count, "qr_svg": qr_svg(self.url),
             "live_url": self.live_url, "live_error": self.live_error}
        if self.live_url:
            from . import localca
            ca = localca.ensure_ca()
            d.update({"live_qr_svg": qr_svg(self.live_url), "ca_url": f"{self.url}/ca.crt", "ca_qr_svg": qr_svg(f"{self.url}/ca.crt"),
                      "ca_sha256": ca["sha256"], "https_port": self.https_port})
        return d

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        if self.httpsd:
            self.httpsd.shutdown()
            self.httpsd.server_close()
