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

Pages (redesigned 25 Nov 2026): one language at a time (ខ្មែរ / EN switch, from navigator.language,
remembered on the phone); the basic page queues photos in order with per-photo upload progress and
tap-to-retry; the live page fits its outline to the letter-boxed video (it used to cover the whole
screen), shows a steadiness ring on the shutter, torch + screen wake lock where the phone has them.
Both are self-contained (no network fonts or scripts: the station may be offline).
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
<meta name="theme-color" content="#0F1218">
<title>Lexi Digital Scan</title>
<style>
:root{--bg:#0F1218;--card:#181D27;--card2:#202634;--line:#2C3342;--text:#EEF1F6;--muted:#9AA3B2;--accent:#1E4FB8;--accent2:#4C8DFF;--ok:#2FB36B;--warn:#E0A33A;--bad:#E5484D}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;background:var(--bg);color:var(--text);font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans Khmer","Khmer Sangam MN",sans-serif}
body{min-height:100vh;min-height:100dvh;display:flex;flex-direction:column}
button,a,label{font:inherit;color:inherit}
header{position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:12px;padding:calc(12px + env(safe-area-inset-top)) 16px 12px;background:rgba(15,18,24,.92);backdrop-filter:blur(10px);border-bottom:1px solid var(--line)}
.mark{flex:none;width:36px;height:36px;border-radius:10px;background:linear-gradient(140deg,#2D63D6,#1E4FB8);display:grid;place-items:center}
.mark svg{width:20px;height:20px}
.hd{flex:1;min-width:0}
.title{font-weight:700;font-size:16px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.conn{display:flex;align-items:center;gap:6px;font-size:12.5px;color:var(--muted);margin-top:2px}
.dot{width:8px;height:8px;border-radius:50%;background:var(--muted);flex:none}
.on .dot{background:var(--ok);box-shadow:0 0 0 0 rgba(47,179,107,.6);animation:pulse 2.4s infinite}
.off .dot{background:var(--bad)} .off{color:#FFB4B4}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(47,179,107,.55)}70%{box-shadow:0 0 0 8px rgba(47,179,107,0)}100%{box-shadow:0 0 0 0 rgba(47,179,107,0)}}
.badge{flex:none;min-width:44px;height:44px;padding:0 10px;border-radius:12px;background:var(--card2);display:flex;flex-direction:column;align-items:center;justify-content:center;line-height:1.05}
.badge b{font-size:17px}.badge span{font-size:10.5px;color:var(--muted)}
.lang{flex:none;height:44px;min-width:44px;padding:0 10px;border-radius:12px;border:1px solid var(--line);background:transparent;font-size:13px;font-weight:600}
main{flex:1;display:flex;flex-direction:column;gap:14px;padding:16px 16px 170px}
.hero{position:relative;border-radius:18px;overflow:hidden;background:var(--card);border:1px solid var(--line);aspect-ratio:3/4;max-height:58vh;display:grid;place-items:center}
.hero img{width:100%;height:100%;object-fit:contain;background:#0A0C10}
.empty{padding:28px;text-align:center;display:flex;flex-direction:column;align-items:center;gap:12px}
.empty svg{width:120px;height:120px;opacity:.95}
.empty b{font-size:18px}.empty p{margin:0;color:var(--muted);font-size:14px;line-height:1.55;max-width:290px}
.cap{position:absolute;left:10px;right:10px;bottom:10px;padding:10px 12px;border-radius:12px;background:rgba(10,12,16,.82);backdrop-filter:blur(6px);display:flex;flex-direction:column;gap:7px;font-size:14px}
.cap .row{display:flex;align-items:center;gap:8px}
.cap .ico{width:20px;height:20px;flex:none}
.bar{height:5px;border-radius:3px;background:#2C3342;overflow:hidden}.bar i{display:block;height:100%;width:0;background:var(--accent2);transition:width .2s}
.cap.ok{color:#BFF0D2}.cap.fail{color:#FFC2C2;cursor:pointer}
.strip{display:flex;gap:8px;overflow-x:auto;padding-bottom:2px;scrollbar-width:none}.strip::-webkit-scrollbar{display:none}
.th{position:relative;flex:none;width:64px;height:84px;border-radius:10px;overflow:hidden;background:var(--card2);border:2px solid transparent;padding:0}
.th img{width:100%;height:100%;object-fit:cover}
.noimg{visibility:hidden}.hero.noimg-bg{background:repeating-linear-gradient(45deg,#181D27 0 14px,#1C2230 14px 28px)}
.th .n{position:absolute;left:4px;bottom:4px;font-size:11px;font-weight:700;padding:1px 6px;border-radius:6px;background:rgba(0,0,0,.7)}
.th.send{border-color:var(--accent2)}.th.wait{opacity:.55}.th.fail{border-color:var(--bad)}.th.ok .n{background:rgba(31,140,80,.9)}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:16px}
.ct{font-weight:700;font-size:15px}.cs{color:var(--muted);font-size:13.5px;line-height:1.5;margin:4px 0 12px}
.step{display:flex;gap:12px;align-items:center;padding:12px;border-radius:12px;background:var(--card2);text-decoration:none;margin-top:8px;min-height:56px}
.step .n{flex:none;width:28px;height:28px;border-radius:50%;background:var(--accent);display:grid;place-items:center;font-weight:700;font-size:14px}
.step b{display:block;font-size:14.5px}.step small{display:block;color:var(--muted);font-size:12.5px;margin-top:2px;line-height:1.4}
.step .go{margin-left:auto;color:var(--accent2);font-size:20px}
details.card summary{cursor:pointer;font-weight:700;font-size:15px;list-style:none;display:flex;align-items:center;justify-content:space-between}
details.card summary::-webkit-details-marker{display:none}
details.card summary:after{content:"+";color:var(--muted);font-size:20px}details[open].card summary:after{content:"–"}
details ul{margin:10px 0 0;padding-left:18px;color:#C7CDD8;font-size:14px;line-height:1.65}
footer{position:fixed;left:0;right:0;bottom:0;z-index:6;padding:12px 22px calc(14px + env(safe-area-inset-bottom));background:rgba(15,18,24,.97);backdrop-filter:blur(10px);border-top:1px solid var(--line);display:grid;grid-template-columns:1fr auto 1fr;align-items:end;gap:10px}
.side{display:flex;flex-direction:column;align-items:center;gap:6px;font-size:12px;color:var(--muted);text-decoration:none;justify-self:center;cursor:pointer}
.side .ib{width:52px;height:52px;border-radius:16px;background:var(--card2);border:1px solid var(--line);display:grid;place-items:center}
.side svg{width:24px;height:24px}
.shutter{display:flex;flex-direction:column;align-items:center;gap:7px;cursor:pointer;font-size:13px;font-weight:600}
.shutter .o{width:84px;height:84px;border-radius:50%;border:4px solid #fff;display:grid;place-items:center;transition:transform .12s}
.shutter .i{width:66px;height:66px;border-radius:50%;background:var(--accent);display:grid;place-items:center;box-shadow:0 6px 24px rgba(30,79,184,.55)}
.shutter .i svg{width:30px;height:30px}
.shutter:active .o{transform:scale(.93)}
.hidden{display:none!important}
input[type=file]{position:absolute;width:1px;height:1px;opacity:0;pointer-events:none}
.pop{animation:pop .5s ease}@keyframes pop{0%{transform:scale(.6);opacity:0}60%{transform:scale(1.15);opacity:1}100%{transform:scale(1)}}
</style></head><body>
<header>
 <div class="mark" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round"><path d="M4 8V5a1 1 0 0 1 1-1h3M16 4h3a1 1 0 0 1 1 1v3M20 16v3a1 1 0 0 1-1 1h-3M8 20H5a1 1 0 0 1-1-1v-3"/><path d="M8 12h8"/></svg></div>
 <div class="hd"><div class="title" id="item">Lexi Digital Scan</div><div class="conn" id="connrow"><span class="dot"></span><span id="conn">…</span></div></div>
 <div class="badge" aria-live="polite"><b id="count">0</b><span id="countw">pages</span></div>
 <button class="lang" id="langbtn" type="button" aria-label="Language">EN</button>
</header>
<main>
 <section class="hero" id="hero" aria-live="polite">
  <div class="empty" id="empty">
   <svg viewBox="0 0 120 120" fill="none" aria-hidden="true"><rect x="30" y="14" width="60" height="80" rx="6" fill="#202634" stroke="#4C8DFF" stroke-width="2.5"/><path d="M40 32h40M40 42h40M40 52h28" stroke="#5B6477" stroke-width="3" stroke-linecap="round"/><path d="M22 24v-8h8M98 24v-8h-8M22 86v8h8M98 86v8h-8" stroke="#2FB36B" stroke-width="3" stroke-linecap="round"/><rect x="44" y="96" width="32" height="18" rx="4" fill="#1E4FB8"/><circle cx="60" cy="105" r="4.5" fill="#fff"/></svg>
   <b data-t="emptyTitle"></b><p data-t="emptyBody"></p>
  </div>
  <img id="heroimg" class="hidden" alt="">
  <div class="cap hidden" id="cap"></div>
 </section>
 <div class="strip" id="strip" aria-label="Pages"></div>
 <section class="card hidden" id="livecard">
  <div class="ct" data-t="liveTitle"></div><div class="cs" data-t="liveBody"></div>
  <a class="step" id="caLink" href="#"><span class="n">1</span><span><b data-t="step1"></b><small data-t="step1s"></small></span><span class="go">›</span></a>
  <a class="step" id="liveLink" href="#"><span class="n">2</span><span><b data-t="step2"></b><small data-t="step2s"></small></span><span class="go">›</span></a>
 </section>
 <details class="card"><summary data-t="tipsTitle"></summary>
  <ul><li data-t="tip1"></li><li data-t="tip2"></li><li data-t="tip3"></li><li data-t="tip4"></li></ul>
 </details>
</main>
<footer>
 <label class="side" id="galbtn"><span class="ib"><svg viewBox="0 0 24 24" fill="none" stroke="#EEF1F6" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="3"/><circle cx="9" cy="10" r="2"/><path d="m21 16-5-5-9 9"/></svg></span><span data-t="gallery"></span><input id="gal" type="file" accept="image/*" multiple></label>
 <label class="shutter"><span class="o"><span class="i"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8h3l2-3h6l2 3h3v11H4z"/><circle cx="12" cy="13" r="3.5"/></svg></span></span><span data-t="take"></span><input id="cam" type="file" accept="image/*" capture="environment"></label>
 <a class="side hidden" id="livebtn" href="#"><span class="ib"><svg viewBox="0 0 24 24" fill="none" stroke="#EEF1F6" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M15 10l5-3v10l-5-3z"/><rect x="3" y="6" width="12" height="12" rx="2"/></svg></span><span data-t="live"></span></a>
 <span class="side" id="liveph" aria-hidden="true"></span>
</footer>
<script>
const T = {
 en: {pages:"pages", inbox:"Inbox", connected:"Connected to {0}", offline:"Not connected — check the Wi-Fi",
  emptyTitle:"Ready to scan", emptyBody:"Lay the page flat on a dark surface, fill the frame and avoid shadows — then tap the blue button.",
  waiting:"Waiting to send…", sending:"Sending… {0}%", saved:"Page {0} saved", failed:"Not sent: {0} — tap to try again", netErr:"no connection",
  take:"Take photo", gallery:"Gallery", live:"Live camera",
  liveTitle:"Live camera — hands-free", liveBody:"Shows the page outline and takes the photo by itself when the page is steady.",
  step1:"Install the station certificate", step1s:"Once per phone. Open it, then install it in Settings (iPhone: also turn it on under About → Certificate Trust Settings).",
  step2:"Open the live camera", step2s:"Allow the camera when asked.",
  tipsTitle:"Tips for a good scan", tip1:"Lay the page flat on a dark surface — the edges are found more easily.", tip2:"Hold the phone straight above the page and fill the frame.",
  tip3:"Keep fingers and shadows off the page; turn the flash off for glossy photos.", tip4:"Photos arrive at the phone's full resolution; the original is never changed.",
  book:"Book", document:"Document", photo:"Photo", map:"Map", pdf:"PDF", object:"3D object",
  "only JPEG, PNG or HEIC photos":"only JPEG, PNG or HEIC photos", "empty or too large (max 60 MB)":"empty or too large (max 60 MB)"},
 km: {pages:"ទំព័រ", inbox:"ប្រអប់ទទួល", connected:"ភ្ជាប់ជាមួយ {0}", offline:"មិនបានភ្ជាប់ — សូមពិនិត្យ Wi-Fi",
  emptyTitle:"រួចរាល់សម្រាប់ស្កេន", emptyBody:"ដាក់ទំព័រឲ្យរាបស្មើលើផ្ទៃពណ៌ងងឹត ឲ្យពេញស៊ុម ជៀសវាងស្រមោល — រួចចុចប៊ូតុងពណ៌ខៀវ។",
  waiting:"កំពុងរង់ចាំផ្ញើ…", sending:"កំពុងផ្ញើ… {0}%", saved:"បានរក្សាទុកទំព័រ {0}", failed:"មិនទាន់ផ្ញើ៖ {0} — ចុចដើម្បីសាកម្ដងទៀត", netErr:"គ្មានការតភ្ជាប់",
  take:"ថតរូប", gallery:"រូបថត", live:"កាមេរ៉ាផ្ទាល់",
  liveTitle:"កាមេរ៉ាផ្ទាល់ — មិនបាច់ចុច", liveBody:"បង្ហាញគែមទំព័រ ហើយថតដោយខ្លួនឯង ពេលទំព័រនៅនឹង។",
  step1:"ដំឡើងវិញ្ញាបនបត្ររបស់ស្ថានីយ", step1s:"ម្តងគត់ក្នុងមួយទូរស័ព្ទ។ បើកវា រួចដំឡើងក្នុងការកំណត់ (iPhone៖ បើកវាផងដែរ ក្នុង About → Certificate Trust Settings)។",
  step2:"បើកកាមេរ៉ាផ្ទាល់", step2s:"អនុញ្ញាតកាមេរ៉ា ពេលវាសួរ។",
  tipsTitle:"គន្លឹះសម្រាប់ការស្កេនល្អ", tip1:"ដាក់ទំព័ររាបស្មើលើផ្ទៃពណ៌ងងឹត — ងាយរកគែមទំព័រ។", tip2:"កាន់ទូរស័ព្ទត្រង់ពីលើទំព័រ ឲ្យពេញស៊ុម។",
  tip3:"កុំឲ្យម្រាមដៃ ឬស្រមោលនៅលើទំព័រ; បិទហ្វ្លាសសម្រាប់រូបថតរលោង។", tip4:"រូបថតមកដល់ក្នុងគុណភាពពេញលេញ; ច្បាប់ដើមមិនដែលត្រូវកែប្រែទេ។",
  book:"សៀវភៅ", document:"ឯកសារ", photo:"រូបថត", map:"ផែនទី", pdf:"PDF", object:"វត្ថុ 3D",
  "only JPEG, PNG or HEIC photos":"មានតែរូបថត JPEG, PNG ឬ HEIC ប៉ុណ្ណោះ", "empty or too large (max 60 MB)":"ទទេ ឬធំពេក (អតិបរមា 60 MB)"}
};
const $ = (id) => document.getElementById(id);
let base = location.pathname; if (base.endsWith('/')) base = base.slice(0, -1);
let lang = null; try { lang = localStorage.getItem('lds-phone-lang'); } catch (e) {}
if (lang !== 'km' && lang !== 'en') lang = (navigator.language || '').toLowerCase().startsWith('km') ? 'km' : 'en';
function t(k, ...v){ let s = (T[lang] && T[lang][k]) || T.en[k] || k; v.forEach((x, i) => { s = s.split('{' + i + '}').join(x); }); return s; }
let st = null, online = null;
const queue = []; let running = false, nextId = 1;
function applyLang(){
  document.documentElement.lang = lang;
  document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
  $('langbtn').textContent = lang === 'km' ? 'EN' : 'ខ្មែរ';
  renderState(); render();
}
$('langbtn').onclick = () => { lang = lang === 'km' ? 'en' : 'km'; try { localStorage.setItem('lds-phone-lang', lang); } catch (e) {} applyLang(); };
function renderState(){
  if (st){ $('item').textContent = st.title || t('inbox'); $('count').textContent = st.pages; }
  $('countw').textContent = t('pages');
  const row = $('connrow');
  if (online === false){ row.className = 'conn off'; $('conn').textContent = t('offline'); }
  else if (st){ let pc = st.desktop || ''; if (pc.endsWith('.local')) pc = pc.slice(0, -6);
    row.className = 'conn on'; $('conn').textContent = t('connected', pc) + ' · ' + t(st.profile || 'book'); }
}
async function state(){
  try { const r = await fetch(base + '/state', {cache: 'no-store'}); if (!r.ok) throw 0; st = await r.json(); online = true;
    if (st.live_url){ $('livecard').classList.remove('hidden'); $('caLink').href = st.ca_url; $('liveLink').href = st.live_url; $('livebtn').href = st.live_url; $('livebtn').classList.remove('hidden'); $('liveph').classList.add('hidden'); }
  } catch (e) { online = false; }
  renderState();
}
function capHtml(q){
  const ico = (p) => '<svg class="ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">' + p + '</svg>';
  if (q.state === 'ok') return ['cap ok', '<div class="row pop">' + ico('<circle cx="12" cy="12" r="9"/><path d="m8 12 3 3 5-6"/>') + '<b>' + t('saved', q.seq) + '</b></div>'];
  if (q.state === 'fail') return ['cap fail', '<div class="row">' + ico('<circle cx="12" cy="12" r="9"/><path d="M12 8v5M12 16.5v.5"/>') + '<span>' + t('failed', t(q.err)) + '</span></div>'];
  if (q.state === 'wait') return ['cap', '<div class="row">' + t('waiting') + '</div>'];
  return ['cap', '<div class="row">' + t('sending', Math.round(q.pct * 100)) + '</div><div class="bar"><i style="width:' + Math.round(q.pct * 100) + '%"></i></div>'];
}
function render(){
  const last = queue[queue.length - 1];
  $('empty').classList.toggle('hidden', !!last); $('heroimg').classList.toggle('hidden', !last); $('cap').classList.toggle('hidden', !last);
  if (last){
    if ($('heroimg').dataset.id !== String(last.id)){ $('heroimg').classList.remove('noimg'); $('hero').classList.remove('noimg-bg'); $('heroimg').src = last.url; $('heroimg').dataset.id = last.id; }
    const [cls, html] = capHtml(last); $('cap').className = cls; $('cap').innerHTML = html; $('cap').onclick = last.state === 'fail' ? () => retry(last) : null;
  }
  const strip = $('strip'); strip.innerHTML = '';
  [...queue].reverse().forEach((q) => {
    const b = document.createElement('button'); b.type = 'button'; b.className = 'th ' + q.state;
    b.innerHTML = '<img alt="" src="' + q.url + '" onerror="this.className=&quot;noimg&quot;"><span class="n">' + (q.seq || '…') + '</span>';
    b.onclick = () => { if (q.state === 'fail') retry(q); else { $('heroimg').src = q.url; $('heroimg').dataset.id = q.id; const [c, h] = capHtml(q); $('cap').className = c; $('cap').innerHTML = h; } };
    strip.appendChild(b);
  });
}
function upload(q){
  return new Promise((res, rej) => {
    const x = new XMLHttpRequest(); x.open('POST', base + '/upload');
    x.setRequestHeader('Content-Type', q.blob.type || 'image/jpeg');
    x.upload.onprogress = (e) => { if (e.lengthComputable){ q.pct = e.loaded / e.total; render(); } };
    x.onload = () => { let j = {}; try { j = JSON.parse(x.responseText); } catch (e) {} if (x.status === 200) res(j); else rej(new Error(j.error || ('HTTP ' + x.status))); };
    x.onerror = () => rej(new Error(t('netErr'))); x.send(q.blob);
  });
}
async function pump(){
  if (running) return; running = true;
  for (;;){
    const q = queue.find((x) => x.state === 'wait'); if (!q) break;
    q.state = 'send'; q.pct = 0; render();
    try { const j = await upload(q); q.state = 'ok'; q.seq = j.seq; if (navigator.vibrate) navigator.vibrate(40); }
    catch (e) { q.state = 'fail'; q.err = e.message; }
    render();
  }
  running = false; state();
}
function retry(q){ q.state = 'wait'; q.err = null; render(); pump(); }
function add(files){
  for (const f of files){ queue.push({id: nextId++, blob: f, url: URL.createObjectURL(f), state: 'wait', pct: 0, seq: null}); }
  render(); pump(); window.scrollTo({top: 0, behavior: 'smooth'});
}
$('heroimg').onerror = () => { $('heroimg').classList.add('noimg'); $('hero').classList.add('noimg-bg'); };
$('cam').onchange = (e) => { add([...e.target.files]); e.target.value = ''; };
$('gal').onchange = (e) => { add([...e.target.files]); e.target.value = ''; };
applyLang(); state(); setInterval(state, 4000);
</script></body></html>"""


LIVE_PAGE = """<!doctype html><html lang="km"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#000000">
<title>Lexi Digital Scan · Live</title>
<style>
:root{--accent:#1E4FB8;--blue:#4C8DFF;--ok:#2FB36B;--warn:#E0A33A;--bad:#E5484D}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;height:100%;background:#000;color:#fff;overflow:hidden;font-family:system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans Khmer","Khmer Sangam MN",sans-serif}
button,a{font:inherit;color:inherit}
#stage{position:fixed;inset:0}
video{position:absolute;inset:0;width:100%;height:100%;object-fit:contain;background:#000}
#ov{position:absolute;pointer-events:none;overflow:visible}
#guide{fill:none;stroke:rgba(255,255,255,.55);stroke-width:2;stroke-dasharray:10 8;vector-effect:non-scaling-stroke}
#fill{transition:fill .25s}#br{fill:none;stroke-width:5;stroke-linecap:round;stroke-linejoin:round;vector-effect:non-scaling-stroke;transition:stroke .25s}
#top{position:absolute;top:0;left:0;right:0;padding:calc(10px + env(safe-area-inset-top)) 12px 26px;display:flex;align-items:center;gap:8px;background:linear-gradient(rgba(0,0,0,.72),rgba(0,0,0,0))}
.ib{flex:none;width:44px;height:44px;border-radius:14px;border:0;background:rgba(255,255,255,.14);backdrop-filter:blur(8px);display:grid;place-items:center;text-decoration:none;font-size:13px;font-weight:700}
.ib svg{width:22px;height:22px}.ib.on{background:#fff;color:#000}.ib.on svg{stroke:#000}
.hd{flex:1;min-width:0}.title{font-weight:700;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.sub{font-size:12px;color:rgba(255,255,255,.75)}
#chip{position:absolute;left:50%;top:calc(68px + env(safe-area-inset-top));transform:translateX(-50%);padding:8px 14px;border-radius:999px;font-size:14px;font-weight:600;display:flex;align-items:center;gap:8px;background:rgba(0,0,0,.55);backdrop-filter:blur(8px);white-space:nowrap;transition:background .25s}
#chip i{width:9px;height:9px;border-radius:50%;background:#fff}
#chip.found{background:rgba(30,79,184,.85)}#chip.steady{background:rgba(31,140,80,.9)}#chip.blurry{background:rgba(183,121,31,.92)}#chip.bad{background:rgba(161,40,40,.92)}
#toast{position:absolute;left:16px;right:16px;bottom:calc(150px + env(safe-area-inset-bottom));display:flex;justify-content:center;pointer-events:none}
#toast div{pointer-events:auto;padding:11px 16px;border-radius:14px;background:rgba(18,22,30,.92);font-size:14.5px;display:flex;gap:10px;align-items:center;opacity:0;transform:translateY(8px);transition:all .25s;box-shadow:0 8px 30px rgba(0,0,0,.4)}
#toast div.show{opacity:1;transform:none}#toast .ok{color:#BFF0D2}#toast .err{color:#FFC2C2}
#toast button{border:0;border-radius:10px;padding:7px 12px;background:#fff;color:#000;font-weight:700}
#bottom{position:absolute;left:0;right:0;bottom:0;padding:22px 22px calc(22px + env(safe-area-inset-bottom));display:grid;grid-template-columns:1fr auto 1fr;align-items:center;background:linear-gradient(rgba(0,0,0,0),rgba(0,0,0,.78))}
#thumb{justify-self:start;position:relative;width:56px;height:72px;border-radius:12px;overflow:hidden;border:2px solid rgba(255,255,255,.85);background:rgba(255,255,255,.12);padding:0}
#thumb img{width:100%;height:100%;object-fit:cover}#thumb span{position:absolute;left:3px;bottom:3px;font-size:11px;font-weight:700;padding:1px 6px;border-radius:6px;background:rgba(0,0,0,.7)}
#shoot{position:relative;width:88px;height:88px;border:0;border-radius:50%;background:transparent;padding:0}
#shoot svg{position:absolute;inset:0;width:100%;height:100%;transform:rotate(-90deg)}
#shoot .in{position:absolute;inset:12px;border-radius:50%;background:#fff;transition:transform .12s,background .2s}
#shoot:active .in{transform:scale(.9)}#shoot.busy .in{background:#B9C3D6}
#ringbg{fill:none;stroke:rgba(255,255,255,.35);stroke-width:5}#ring{fill:none;stroke:var(--ok);stroke-width:5;stroke-linecap:round;transition:stroke-dashoffset .35s}
.auto{justify-self:end;display:flex;flex-direction:column;align-items:center;gap:6px;font-size:12px;font-weight:600;border:0;background:transparent;padding:0}
.sw{width:52px;height:30px;border-radius:15px;background:rgba(255,255,255,.28);position:relative;transition:background .2s}
.sw:after{content:"";position:absolute;top:3px;left:3px;width:24px;height:24px;border-radius:50%;background:#fff;transition:transform .2s}
.auto.on .sw{background:var(--ok)}.auto.on .sw:after{transform:translateX(22px)}
#flash{position:absolute;inset:0;background:#fff;opacity:0;transition:opacity .2s;pointer-events:none}
#big{position:absolute;inset:0;background:rgba(0,0,0,.92);display:none;align-items:center;justify-content:center;padding:24px}
#big img{max-width:100%;max-height:100%;border-radius:10px}
#blocked{position:absolute;inset:0;display:none;align-items:center;justify-content:center;padding:22px;background:#0F1218}
.card{max-width:420px;background:#181D27;border:1px solid #2C3342;border-radius:18px;padding:20px}
.card b{font-size:17px}.card p{color:#9AA3B2;font-size:14px;line-height:1.55}
.step{display:flex;gap:12px;align-items:flex-start;margin:12px 0;font-size:14px;line-height:1.5}.step .n{flex:none;width:26px;height:26px;border-radius:50%;background:var(--accent);display:grid;place-items:center;font-weight:700;font-size:13px}
.btn{display:flex;align-items:center;justify-content:center;height:50px;border-radius:14px;background:var(--accent);text-decoration:none;font-weight:700;margin-top:10px}
.btn.alt{background:#202634;border:1px solid #2C3342}
.hidden{display:none!important}.ghost{visibility:hidden}
</style></head><body><div id="stage">
<video id="v" playsinline muted autoplay></video>
<svg id="ov" viewBox="0 0 1 1" preserveAspectRatio="none" aria-hidden="true">
 <rect id="guide" x=".1" y=".08" width=".8" height=".84" rx=".02"/>
 <polygon id="fill" points="" fill="rgba(76,141,255,.14)"/>
 <path id="br" d="" stroke="#4C8DFF"/>
</svg>
<div id="flash"></div>
<div id="top">
 <a class="ib" id="back" href="#" aria-label="Back"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m15 5-7 7 7 7"/></svg></a>
 <div class="hd"><div class="title" id="title">…</div><div class="sub" id="sub"></div></div>
 <button class="ib hidden" id="torch" type="button" aria-label="Torch"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2h8l-1 6H9zM9 8l1 14h4l1-14"/></svg></button>
 <button class="ib on" id="voice" type="button" aria-label="Voice"><svg viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 9v6h4l5 4V5L8 9z"/><path d="M16 9a4 4 0 0 1 0 6"/></svg></button>
 <button class="ib" id="langbtn" type="button" aria-label="Language">EN</button>
</div>
<div id="chip"><i></i><span id="chipt">…</span></div>
<div id="toast"><div id="toastd"></div></div>
<div id="bottom">
 <button id="thumb" type="button" class="ghost" aria-label="Last page"><img id="thumbimg" alt=""><span id="thumbn"></span></button>
 <button id="shoot" type="button" aria-label="Take photo"><svg viewBox="0 0 88 88"><circle id="ringbg" cx="44" cy="44" r="40"/><circle id="ring" cx="44" cy="44" r="40" stroke-dasharray="251.3" stroke-dashoffset="251.3"/></svg><span class="in"></span></button>
 <button class="auto" id="auto" type="button" aria-pressed="false"><span class="sw"></span><span data-t="auto"></span></button>
</div>
<div id="big"><img id="bigimg" alt=""></div>
<div id="blocked"><div class="card">
 <b data-t="blockedTitle"></b><p id="blockedWhy"></p>
 <div class="step"><span class="n">1</span><span data-t="b1"></span></div>
 <div class="step"><span class="n">2</span><span data-t="b2"></span></div>
 <a class="btn" id="caLink" href="#" data-t="getCert"></a>
 <a class="btn alt" id="basicLink" href="#" data-t="useBasic"></a>
</div></div>
</div>
<script>
const T = {
 en: {inbox:"Inbox", pages:"{0} pages", find:"Find the page", steady:"Hold steady…", ready:"Ready — tap the shutter", capturing:"Capturing…", blurry:"Blurry — hold still", offline:"Offline — check the Wi-Fi",
  sending:"Sending… {0}%", saved:"Page {0} saved — turn the page", failed:"Not sent: {0}", retry:"Retry", auto:"Auto", cue:"Next page", cueFail:"Failed",
  blockedTitle:"The camera can't start", b1:"Install the station certificate on this phone (once).", b2:"Open this page again and allow the camera.",
  getCert:"Get the certificate", useBasic:"Use the camera app instead", netErr:"no connection"},
 km: {inbox:"ប្រអប់ទទួល", pages:"{0} ទំព័រ", find:"រកទំព័រ", steady:"កាន់ឲ្យនឹង…", ready:"រួចរាល់ — ចុចប៊ូតុងថត", capturing:"កំពុងថត…", blurry:"ព្រិល — កាន់ឲ្យនឹង", offline:"មិនបានភ្ជាប់ — សូមពិនិត្យ Wi-Fi",
  sending:"កំពុងផ្ញើ… {0}%", saved:"បានរក្សាទុកទំព័រ {0} — បើកទំព័របន្ទាប់", failed:"មិនទាន់ផ្ញើ៖ {0}", retry:"សាកម្ដងទៀត", auto:"ស្វ័យប្រវត្តិ", cue:"ទំព័របន្ទាប់", cueFail:"បរាជ័យ",
  blockedTitle:"កាមេរ៉ាមិនអាចចាប់ផ្ដើមបានទេ", b1:"ដំឡើងវិញ្ញាបនបត្ររបស់ស្ថានីយលើទូរស័ព្ទនេះ (ម្តងគត់)។", b2:"បើកទំព័រនេះម្តងទៀត ហើយអនុញ្ញាតកាមេរ៉ា។",
  getCert:"យកវិញ្ញាបនបត្រ", useBasic:"ប្រើកម្មវិធីកាមេរ៉ាជំនួសវិញ", netErr:"គ្មានការតភ្ជាប់"}
};
const $ = (id) => document.getElementById(id);
const p0 = location.pathname, base = p0.slice(0, p0.lastIndexOf('/live'));
let lang = null; try { lang = localStorage.getItem('lds-phone-lang'); } catch (e) {}
if (lang !== 'km' && lang !== 'en') lang = (navigator.language || '').toLowerCase().startsWith('km') ? 'km' : 'en';
function t(k, ...v){ let s = (T[lang] && T[lang][k]) || T.en[k] || k; v.forEach((x, i) => { s = s.split('{' + i + '}').join(x); }); return s; }
const v = $('v');
let track = null, cap = null, busy = false, lastCorners = null, steady = 0, lastSig = null, lastShot = 0, auto = false, voice = true, torchOn = false, wake = null, st = null, pending = null, uiState = 'find';
function applyLang(){
  document.documentElement.lang = lang;
  document.querySelectorAll('[data-t]').forEach((el) => { el.textContent = t(el.dataset.t); });
  $('langbtn').textContent = lang === 'km' ? 'EN' : 'ខ្មែរ';
  if (st){ $('title').textContent = st.title || t('inbox'); $('sub').textContent = t('pages', st.pages); }
  setChip(uiState);
}
$('langbtn').onclick = () => { lang = lang === 'km' ? 'en' : 'km'; try { localStorage.setItem('lds-phone-lang', lang); } catch (e) {} applyLang(); };
$('back').href = base + '/'; $('basicLink').href = base + '/'; $('caLink').href = base + '/ca.crt';
function say(k){ if (!voice || !window.speechSynthesis) return; const u = new SpeechSynthesisUtterance(t(k)); u.lang = lang === 'km' ? 'km-KH' : 'en-US'; speechSynthesis.cancel(); speechSynthesis.speak(u); }
let toastTimer = null;
function toast(html, cls, ms){ const d = $('toastd'); d.className = 'show ' + (cls || ''); d.innerHTML = html; clearTimeout(toastTimer); if (ms) toastTimer = setTimeout(() => { d.className = ''; }, ms); return d; }
function setChip(s){ uiState = s; $('chip').className = s; $('chipt').textContent = t(s === 'bad' ? 'offline' : s === 'steady' ? (auto ? 'capturing' : 'ready') : s === 'found' ? 'steady' : s); }
function setRing(f){ $('ring').style.strokeDashoffset = String(251.3 * (1 - Math.max(0, Math.min(1, f)))); }
function placeOverlay(){ // the video is letter-boxed (object-fit: contain): put the overlay exactly on the picture
  const vw = v.videoWidth, vh = v.videoHeight, W = innerWidth, H = innerHeight; if (!vw) return;
  const k = Math.min(W / vw, H / vh), w = vw * k, h = vh * k, ov = $('ov');
  ov.style.left = ((W - w) / 2) + 'px'; ov.style.top = ((H - h) / 2) + 'px'; ov.style.width = w + 'px'; ov.style.height = h + 'px';
}
addEventListener('resize', placeOverlay); v.addEventListener('loadedmetadata', placeOverlay);
function drawOutline(c, state){
  if (!c){ $('fill').setAttribute('points', ''); $('br').setAttribute('d', ''); $('guide').style.display = ''; return; }
  $('guide').style.display = 'none';
  $('fill').setAttribute('points', c.map((p) => p[0] + ',' + p[1]).join(' '));
  let d = '';
  for (let i = 0; i < 4; i++){ const p = c[i], a = c[(i + 3) % 4], b = c[(i + 1) % 4], f = 0.18;
    d += 'M' + (p[0] + (a[0] - p[0]) * f) + ' ' + (p[1] + (a[1] - p[1]) * f) + 'L' + p[0] + ' ' + p[1] + 'L' + (p[0] + (b[0] - p[0]) * f) + ' ' + (p[1] + (b[1] - p[1]) * f); }
  $('br').setAttribute('d', d);
  const col = state === 'steady' ? '#2FB36B' : state === 'blurry' ? '#E0A33A' : '#4C8DFF';
  $('br').setAttribute('stroke', col); $('fill').setAttribute('fill', state === 'steady' ? 'rgba(47,179,107,.16)' : state === 'blurry' ? 'rgba(224,163,58,.14)' : 'rgba(76,141,255,.14)');
}
async function keepAwake(){ try { if (navigator.wakeLock && document.visibilityState === 'visible') wake = await navigator.wakeLock.request('screen'); } catch (e) {} }
document.addEventListener('visibilitychange', keepAwake);
async function start(){
  try {
    const s = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}, width: {ideal: 4096}, height: {ideal: 3072}}, audio: false});
    v.srcObject = s; track = s.getVideoTracks()[0];
    if (window.ImageCapture){ try { cap = new ImageCapture(track); } catch (e) { cap = null; } }
    try { await track.applyConstraints({advanced: [{focusMode: 'continuous'}]}); } catch (e) {}
    try { const caps = track.getCapabilities ? track.getCapabilities() : {}; if (caps.torch) $('torch').classList.remove('hidden'); } catch (e) {}
    keepAwake(); loop();
  } catch (e) {
    $('blockedWhy').textContent = e && e.message ? e.message : String(e); $('blocked').style.display = 'flex';
  }
}
function frame(maxSide){
  const w = v.videoWidth, h = v.videoHeight; if (!w) return null;
  const k = Math.min(1, maxSide / Math.max(w, h)); const c = document.createElement('canvas');
  c.width = Math.round(w * k); c.height = Math.round(h * k); c.getContext('2d').drawImage(v, 0, 0, c.width, c.height); return c;
}
function signature(c){ // 16x16 grey thumbnail → "has the page changed since the last shot?"
  const s = document.createElement('canvas'); s.width = 16; s.height = 16; const g = s.getContext('2d'); g.drawImage(c, 0, 0, 16, 16);
  const d = g.getImageData(0, 0, 16, 16).data; const o = []; for (let i = 0; i < d.length; i += 4) o.push((d[i] + d[i + 1] + d[i + 2]) / 3); return o;
}
function diff(a, b){ if (!a || !b) return 255; let s = 0; for (let i = 0; i < a.length; i++) s += Math.abs(a[i] - b[i]); return s / a.length; }
function moved(a, b){ if (!a || !b) return 1; let m = 0; for (let i = 0; i < 4; i++) m = Math.max(m, Math.abs(a[i][0] - b[i][0]), Math.abs(a[i][1] - b[i][1])); return m; }
async function loop(){
  const c = frame(640);
  if (c && !busy){
    try {
      const blob = await new Promise((r) => c.toBlob(r, 'image/jpeg', 0.7));
      const r = await fetch(base + '/preview', {method: 'POST', body: blob}); const d = await r.json();
      steady = (d.corners && !d.blurry && moved(d.corners, lastCorners) < 0.015) ? steady + 1 : 0; lastCorners = d.corners;
      const s = !d.corners ? 'find' : d.blurry ? 'blurry' : steady >= 3 ? 'steady' : 'found';
      setChip(s); drawOutline(d.corners, s); setRing(auto ? steady / 3 : 0);
      if (auto && steady >= 3 && Date.now() - lastShot > 2500 && diff(signature(c), lastSig) > 12) await shoot();
    } catch (e) { setChip('bad'); drawOutline(null); }
  }
  setTimeout(loop, 450);
}
function upload(blob){
  return new Promise((res, rej) => {
    const x = new XMLHttpRequest(); x.open('POST', base + '/upload'); x.setRequestHeader('Content-Type', 'image/jpeg');
    x.upload.onprogress = (e) => { if (e.lengthComputable) toast(t('sending', Math.round(100 * e.loaded / e.total)), '', 0); };
    x.onload = () => { let j = {}; try { j = JSON.parse(x.responseText); } catch (e) {} if (x.status === 200) res(j); else rej(new Error(j.error || ('HTTP ' + x.status))); };
    x.onerror = () => rej(new Error(t('netErr'))); x.send(blob);
  });
}
async function send(blob, thumbUrl){
  try {
    const j = await upload(blob);
    lastShot = Date.now(); const c = frame(640); lastSig = c ? signature(c) : null; steady = 0; setRing(0); pending = null;
    $('thumbimg').src = thumbUrl; $('thumbn').textContent = j.seq; $('thumb').classList.remove('ghost');
    if (st){ st.pages = j.seq; $('sub').textContent = t('pages', j.seq); }
    toast('<span class="ok">✓ ' + t('saved', j.seq) + '</span>', '', 2600); say('cue');
  } catch (e) {
    pending = {blob, thumbUrl};
    const d = toast('<span class="err">' + t('failed', e.message) + '</span><button type="button" id="rt">' + t('retry') + '</button>', '', 0);
    d.querySelector('#rt').onclick = () => { const p = pending; if (p) { toast(t('sending', 0), '', 0); send(p.blob, p.thumbUrl); } };
    say('cueFail');
  }
}
async function shoot(){
  if (busy) return; busy = true; $('shoot').classList.add('busy');
  $('flash').style.opacity = .75; setTimeout(() => { $('flash').style.opacity = 0; }, 160); if (navigator.vibrate) navigator.vibrate(60);
  const small = frame(360); const thumbUrl = small ? small.toDataURL('image/jpeg', 0.7) : '';
  let blob = null;
  if (cap){ try { blob = await cap.takePhoto(); } catch (e) { blob = null; } }   // full sensor resolution where supported
  if (!blob){ const c = frame(8192); blob = await new Promise((r) => c.toBlob(r, 'image/jpeg', 0.95)); }
  await send(blob, thumbUrl);
  busy = false; $('shoot').classList.remove('busy');
}
$('shoot').onclick = shoot;
$('auto').onclick = () => { auto = !auto; $('auto').classList.toggle('on', auto); $('auto').setAttribute('aria-pressed', String(auto)); setRing(0); setChip(uiState); };
$('voice').onclick = () => { voice = !voice; $('voice').classList.toggle('on', voice); };
$('torch').onclick = async () => { torchOn = !torchOn; try { await track.applyConstraints({advanced: [{torch: torchOn}]}); } catch (e) { torchOn = false; } $('torch').classList.toggle('on', torchOn); };
$('thumb').onclick = () => { $('bigimg').src = $('thumbimg').src; $('big').style.display = 'flex'; };
$('big').onclick = () => { $('big').style.display = 'none'; };
fetch(base + '/state', {cache: 'no-store'}).then((r) => r.json()).then((s) => { st = s; applyLang(); }).catch(() => {});
applyLang(); start();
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
        self.last_seen = None  # last request from a phone (any page), for the desktop's "connected" line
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
                    session.last_seen = time.time()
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
             "live_url": self.live_url, "live_error": self.live_error, "last_seen": self.last_seen}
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
