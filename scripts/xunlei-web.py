#!/usr/bin/env python3
"""极简迅雷批量磁力投递与隐私保护 Web 服务（运行在 home-jump，监听 :8088）。

隐私与核心特性：
  1. 网页表单登录 + 30 天 HttpOnly Cookie 免重复登录（同时兼容 HTTP Basic Auth，账号密码通过环境变量 XUNLEI_WEB_USER / XUNLEI_WEB_PASS 配置）。
  2. 网页打开默认折叠画面与文件列表，绝不自动拉取截图或文件名。
  3. 平时 VM 209 迅雷保持最小化隐藏（PVE 控制台仅见空白桌面）；投递任务时自动唤出、解析后点击「立即下载」，
     完成后自动重新最小化隐藏；主动展开查看画面时支持远程点击，关闭页面或空闲 60 秒后后台自动隐藏。
"""
import base64
import hashlib
import hmac
import http.cookies
import http.server
import json
import os
import re
import shlex
import socketserver
import subprocess
import threading
import time
import urllib.parse

PORT = int(os.environ.get("XUNLEI_WEB_PORT", "8088"))
AUTH_USER = os.environ.get("XUNLEI_WEB_USER", "tianxing")
AUTH_PASS = os.environ.get("XUNLEI_WEB_PASS", "")
AUTO_HIDE_SEC = int(os.environ.get("XUNLEI_AUTO_HIDE_SEC", "60"))
SESSION_COOKIE = "xl_session"
SESSION_MAX_AGE = 30 * 86400

PVE2 = "root@192.168.1.2"
VM_IP = "192.168.1.60"
VM_SSH = f"auto@{VM_IP}"
VMID = "209"
SSH_OPTS = [
    "-o", "BatchMode=yes",
    "-o", "StrictHostKeyChecking=accept-new",
    "-o", "ConnectTimeout=8",
]

OP_LOCK = threading.Lock()
LAST_LOG = []
WINDOW_SHOWN = False
LAST_VIEW_TS = 0.0


def add_log(msg):
    ts = time.strftime("%H:%M:%S")
    LAST_LOG.append(f"[{ts}] {msg}")
    if len(LAST_LOG) > 40:
        del LAST_LOG[:-40]


def run_ssh(target, cmd, timeout=45):
    return subprocess.run(
        ["ssh"] + SSH_OPTS + [target, cmd],
        capture_output=True, text=True, errors="replace", timeout=timeout,
    )


def vm_ps(script, timeout=30):
    full = "$ProgressPreference='SilentlyContinue'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; " + script
    b = base64.b64encode(full.encode("utf-16-le")).decode()
    return run_ssh(VM_SSH, f"powershell -NoProfile -EncodedCommand {b}", timeout=timeout)


def pve_vminput(args, timeout=45):
    cmd = f"vminput {VMID} " + " ".join(shlex.quote(a) for a in args)
    return run_ssh(PVE2, cmd, timeout=timeout)


def set_xunlei_window(mode):
    """mode: 'show' | 'hide'"""
    global WINDOW_SHOWN, LAST_VIEW_TS
    task = "xl-show" if mode == "show" else "xl-hide"
    vm_ps(f"Start-ScheduledTask -TaskName '{task}'; Start-Sleep -Milliseconds 1200", timeout=20)
    if mode == "show":
        WINDOW_SHOWN = True
        LAST_VIEW_TS = time.time()
    else:
        WINDOW_SHOWN = False
        LAST_VIEW_TS = 0.0


def auto_hide_watchdog():
    """后台守护：主动展开画面后若超过 AUTO_HIDE_SEC 无访问，自动最小化隐藏迅雷。"""
    global WINDOW_SHOWN
    while True:
        time.sleep(5)
        if WINDOW_SHOWN and LAST_VIEW_TS > 0 and (time.time() - LAST_VIEW_TS > AUTO_HIDE_SEC):
            if OP_LOCK.acquire(blocking=False):
                try:
                    if WINDOW_SHOWN and (time.time() - LAST_VIEW_TS > AUTO_HIDE_SEC):
                        set_xunlei_window("hide")
                        add_log(f"空闲超过 {AUTO_HIDE_SEC} 秒，已自动最小化隐藏迅雷")
                except Exception:
                    pass
                finally:
                    OP_LOCK.release()


def take_shot_bytes():
    r = pve_vminput(["shot"], timeout=25)
    m = re.search(r"===SHOT===([A-Za-z0-9+/=\s]+?)===END===", r.stdout)
    if not m:
        raise RuntimeError(f"截屏失败: {r.stderr or r.stdout[-300:]}")
    return base64.b64decode(re.sub(r"\s+", "", m.group(1)))


def probe_xunlei_pixels():
    py = r"""
import json, socket
from PIL import Image
s = socket.socket(socket.AF_UNIX)
s.connect('/var/run/qemu-server/209.qmp')
f = s.makefile('rw'); f.readline()
def cmd(n, a=None):
    f.write(json.dumps({'execute': n, **({'arguments': a} if a else {})}) + '\n'); f.flush()
    while True:
        r = json.loads(f.readline())
        if 'return' in r or 'error' in r: return r
cmd('qmp_capabilities')
cmd('screendump', {'filename': '/tmp/xl-probe.ppm'})
im = Image.open('/tmp/xl-probe.ppm').convert('RGB')
pts = {
    'big_dl_btn': im.getpixel((858, 703)),
    'small_dl_btn': im.getpixel((865, 478)),
}
print(json.dumps(pts))
"""
    b = base64.b64encode(py.encode()).decode()
    r = run_ssh(PVE2, f"echo {b} | base64 -d | python3", timeout=20)
    return json.loads(r.stdout.strip().splitlines()[-1])


def is_dark_btn(rgb):
    r, g, b = rgb
    return r < 75 and g < 85 and b < 105


def is_blue_btn(rgb):
    r, g, b = rgb
    return b > 170 and r < 80


def extract_links(raw_text):
    links = []
    seen = set()
    for line in raw_text.splitlines():
        s = line.strip()
        if not s:
            continue
        matches = re.findall(r"(?:magnet:\?[^\s]+|ed2k://[^\s]+|thunder://[^\s]+|https?://[^\s]+)", s, re.I)
        for c in matches:
            if c not in seen:
                seen.add(c)
                links.append(c)
    return links


def ensure_xunlei_running():
    r = vm_ps("if (Get-Process thunder -EA SilentlyContinue) { 'UP' } else { Start-ScheduledTask -TaskName 'AutoStart-Xunlei'; 'STARTING' }")
    if "STARTING" in r.stdout:
        add_log("迅雷未运行，已触发启动并等待就绪...")
        time.sleep(8)


def push_links_to_xunlei(links, keep_visible=False):
    with OP_LOCK:
        ensure_xunlei_running()
        was_shown = WINDOW_SHOWN
        add_log(f"唤出迅雷并开始投递 {len(links)} 条链接...")
        set_xunlei_window("show")

        payload = "\r\n".join(links)
        b64 = base64.b64encode(payload.encode("utf-8")).decode()

        ps = (
            f"[IO.File]::WriteAllBytes('C:\\ProgramData\\xl-clip.txt', [Convert]::FromBase64String('{b64}'));"
            "Start-ScheduledTask -TaskName 'xl-clip';"
            "Start-Sleep -Milliseconds 1200;"
            "'CLIP_OK'"
        )
        r = vm_ps(ps, timeout=25)
        if "CLIP_OK" not in r.stdout:
            if not (keep_visible or was_shown):
                set_xunlei_window("hide")
            raise RuntimeError(f"写入剪贴板失败: {r.stderr or r.stdout}")

        time.sleep(1.8)
        pts = probe_xunlei_pixels()
        auto_triggered = is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"])

        if not auto_triggered:
            add_log("打开迅雷新建任务窗口并粘贴链接...")
            pve_vminput([
                "seq",
                "click 836 33", "wait 0.7",
                "click 800 88", "wait 0.7",
                "click 640 355", "wait 0.3",
                "key ctrl-a", "key ctrl-v", "wait 1.2",
            ], timeout=45)

            pts = probe_xunlei_pixels()
            if not (is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"])):
                pve_vminput(["seq", "click 865 478", "wait 1.0"], timeout=25)

        clicked = False
        for i in range(16):
            pts = probe_xunlei_pixels()
            if is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"]):
                add_log(f"磁力解析完成（第 {i+1} 次检测），点击「立即下载」")
                pve_vminput(["seq", "click 858 703", "wait 2.5"], timeout=25)
                clicked = True
                break
            time.sleep(1.5)

        if not (keep_visible or was_shown):
            time.sleep(1.0)
            set_xunlei_window("hide")
            add_log("投递完成，已自动将迅雷最小化隐藏回空白桌面")

        if clicked:
            return {"ok": True, "count": len(links), "message": f"已自动提交 {len(links)} 条链接并开始下载（迅雷已自动隐藏回后台）！"}
        return {
            "ok": False,
            "count": len(links),
            "message": "链接已粘贴进迅雷，但 24 秒内未检测到「立即下载」亮起，可点击下方「展开查看迅雷画面」人工确认。",
        }


def list_nas_files():
    py = r"""
import json, os
root = '/mnt/nas-qb/xunlei'
items = []
if os.path.isdir(root):
    for name in os.listdir(root):
        p = os.path.join(root, name)
        try:
            st = os.stat(p)
            if os.path.isdir(p):
                total = 0
                for dp, _, fns in os.walk(p):
                    for fn in fns:
                        try: total += os.path.getsize(os.path.join(dp, fn))
                        except OSError: pass
                size = total
                kind = 'dir'
            else:
                size = st.st_size
                kind = 'file'
            items.append({'name': name, 'size': size, 'mtime': int(st.st_mtime), 'kind': kind})
        except OSError:
            pass
items.sort(key=lambda x: -x['mtime'])
print(json.dumps(items[:60], ensure_ascii=False))
"""
    b = base64.b64encode(py.encode()).decode()
    r = run_ssh(PVE2, f"echo {b} | base64 -d | python3", timeout=20)
    try:
        return json.loads(r.stdout.strip().splitlines()[-1])
    except Exception:
        return []


HTML_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>远程下载投递 · Homelab</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#3b82f6; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
  .wrap { max-width:1080px; margin:0 auto; padding:18px; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:16px; }
  h1 { font-size:19px; margin:0; }
  .badge { font-size:12px; color:#86efac; background:#052e16; border:1px solid #166534; padding:3px 8px; border-radius:999px; margin-left:8px; font-weight:500; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:14px; }
  textarea { width:100%; min-height:130px; background:#0b1220; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:10px; font-family:ui-monospace,monospace; font-size:13px; resize:vertical; }
  .bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-top:10px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:9px 16px; font-size:14px; font-weight:600; cursor:pointer; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  button.sec { background:#334155; font-weight:500; font-size:13px; padding:7px 12px; }
  button.sec:hover { background:#475569; }
  button.danger { background:#7f1d1d; font-weight:500; font-size:13px; padding:7px 12px; }
  .msg { font-size:13px; margin-top:10px; padding:10px 12px; border-radius:8px; display:none; }
  .msg.ok { display:block; background:#052e16; border:1px solid #166534; color:#86efac; }
  .msg.err { display:block; background:#451a03; border:1px solid #b45309; color:#fde68a; }
  .hidden { display:none; }
  .screen-wrap { position:relative; border:1px solid var(--line); border-radius:8px; overflow:hidden; background:#000; margin-top:10px; }
  #screen { width:100%; display:block; cursor:crosshair; }
  .hint { font-size:12px; color:var(--muted); margin-top:6px; }
  table { width:100%; border-collapse:collapse; font-size:13px; margin-top:10px; }
  th, td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-weight:500; }
  .num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .log { font-family:ui-monospace,monospace; font-size:12px; color:var(--muted); max-height:130px; overflow:auto; white-space:pre-wrap; background:#0b1220; padding:10px; border-radius:8px; margin-top:10px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div style="display:flex;align-items:center;">
      <h1>⚡ 远程批量下载投递</h1>
      <span class="badge">隐私模式 · 平时自动隐藏</span>
    </div>
    <div style="display:flex;gap:8px;">
      <button class="sec" onclick="hideScreen()">一键隐藏迅雷</button>
      <form method="post" action="/logout" style="margin:0;"><button type="submit" class="sec">退出登录</button></form>
    </div>
  </header>

  <div class="card">
    <div style="font-size:13px;color:var(--muted);margin-bottom:8px;">
      粘贴 1 条或多条磁力 / 下载链接（每行一条）。提交后后台自动唤出迅雷点「立即下载」，完成后自动最小化隐藏回空白桌面。
    </div>
    <textarea id="urls" placeholder="magnet:?xt=urn:btih:...&#10;magnet:?xt=urn:btih:..."></textarea>
    <div class="bar">
      <button id="btnSubmit" onclick="submitLinks()">一键推送并自动隐藏</button>
      <button class="sec" onclick="document.getElementById('urls').value=''">清空</button>
      <span id="statusText" style="font-size:13px;color:var(--muted);"></span>
    </div>
    <div id="msgBox" class="msg"></div>
  </div>

  <div class="card">
    <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;">
      <strong>迅雷实时画面（默认隐藏，点击才唤出）</strong>
      <div style="display:flex;gap:8px;align-items:center;">
        <button id="btnShowScreen" class="sec" onclick="showScreen()">展开并唤出迅雷画面</button>
        <button id="btnHideScreen" class="danger hidden" onclick="hideScreen()">隐藏迅雷并收起</button>
      </div>
    </div>
    <div id="screenPanel" class="hidden">
      <div class="bar" style="margin-top:10px;">
        <button class="sec" onclick="refreshShot()">刷新画面</button>
        <button class="sec" onclick="sendEsc()">按 Esc 关弹窗</button>
        <button class="sec" onclick="clickDownloadBtn()">点「立即下载」</button>
        <label style="font-size:13px;color:var(--muted);"><input type="checkbox" id="autoRef" checked> 每 6 秒自动刷新（离开页面 60 秒后自动隐藏）</label>
      </div>
      <div class="screen-wrap">
        <img id="screen" alt="迅雷实时画面" onclick="onScreenClick(event)">
      </div>
      <div class="hint">直接点击图片任意位置即可远程操作迅雷，看完点「隐藏迅雷并收起」即可让 PVE 恢复空白桌面。</div>
    </div>
  </div>

  <div class="card">
    <div style="display:flex;align-items:center;justify-content:space-between;">
      <strong>下载目录文件列表（默认隐藏）</strong>
      <div style="display:flex;gap:8px;">
        <button id="btnToggleFiles" class="sec" onclick="toggleFiles()">展开文件列表</button>
        <button id="btnRefFiles" class="sec hidden" onclick="loadFiles()">刷新</button>
      </div>
    </div>
    <div id="filesPanel" class="hidden">
      <table>
        <thead><tr><th>名称</th><th class="num">大小</th><th class="num">更新时间</th></tr></thead>
        <tbody id="fileRows"></tbody>
      </table>
      <div id="logBox" class="log"></div>
    </div>
  </div>
</div>

<script>
let screenOpen = false;
let filesOpen = false;
let timer = null;

function fmtSize(b){
  if(b>=1073741824) return (b/1073741824).toFixed(2)+' GB';
  if(b>=1048576) return (b/1048576).toFixed(1)+' MB';
  if(b>=1024) return (b/1024).toFixed(0)+' KB';
  return b+' B';
}
function refreshShot(){
  if(!screenOpen) return;
  document.getElementById('screen').src = '/api/shot?t=' + Date.now();
}
async function showScreen(){
  document.getElementById('statusText').textContent = '正在唤出迅雷窗口...';
  await fetch('/api/window', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mode:'show'})});
  screenOpen = true;
  document.getElementById('screenPanel').classList.remove('hidden');
  document.getElementById('btnShowScreen').classList.add('hidden');
  document.getElementById('btnHideScreen').classList.remove('hidden');
  document.getElementById('statusText').textContent = '';
  refreshShot();
  if(timer) clearInterval(timer);
  timer = setInterval(()=>{ if(screenOpen && document.getElementById('autoRef').checked) refreshShot(); }, 6000);
}
async function hideScreen(){
  screenOpen = false;
  if(timer){ clearInterval(timer); timer = null; }
  document.getElementById('screenPanel').classList.add('hidden');
  document.getElementById('screen').removeAttribute('src');
  document.getElementById('btnShowScreen').classList.remove('hidden');
  document.getElementById('btnHideScreen').classList.add('hidden');
  await fetch('/api/window', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({mode:'hide'})});
  document.getElementById('statusText').textContent = '已最小化隐藏迅雷';
  setTimeout(()=>{ document.getElementById('statusText').textContent=''; }, 2000);
}
async function submitLinks(){
  const raw = document.getElementById('urls').value.trim();
  if(!raw) return;
  const btn = document.getElementById('btnSubmit');
  const box = document.getElementById('msgBox');
  const st = document.getElementById('statusText');
  btn.disabled = true;
  st.textContent = '正在自动唤出、解析并点击立即下载（约 5~20 秒）...';
  box.className = 'msg';
  try{
    const r = await fetch('/api/submit', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:raw, keep_visible:screenOpen})});
    const d = await r.json();
    box.textContent = d.message || d.error || '完成';
    box.className = 'msg ' + (d.ok ? 'ok' : 'err');
    if(d.ok) document.getElementById('urls').value = '';
    if(screenOpen) refreshShot();
    if(filesOpen) loadFiles();
  }catch(e){
    box.textContent = '请求失败：' + e;
    box.className = 'msg err';
  }finally{
    btn.disabled = false;
    st.textContent = '';
  }
}
async function onScreenClick(ev){
  if(!screenOpen) return;
  const img = ev.target;
  const rect = img.getBoundingClientRect();
  const x = Math.round((ev.clientX - rect.left) / rect.width * 1280);
  const y = Math.round((ev.clientY - rect.top) / rect.height * 800);
  document.getElementById('statusText').textContent = `远程点击 (${x}, ${y})...`;
  await fetch('/api/click', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({x,y})});
  setTimeout(()=>{ refreshShot(); document.getElementById('statusText').textContent=''; }, 900);
}
async function sendEsc(){
  await fetch('/api/key', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({key:'esc'})});
  setTimeout(refreshShot, 700);
}
async function clickDownloadBtn(){
  await fetch('/api/click', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({x:858,y:703})});
  setTimeout(refreshShot, 1500);
}
async function toggleFiles(){
  filesOpen = !filesOpen;
  const panel = document.getElementById('filesPanel');
  const btn = document.getElementById('btnToggleFiles');
  const ref = document.getElementById('btnRefFiles');
  if(filesOpen){
    panel.classList.remove('hidden');
    ref.classList.remove('hidden');
    btn.textContent = '收起文件列表';
    await loadFiles();
  }else{
    panel.classList.add('hidden');
    ref.classList.add('hidden');
    document.getElementById('fileRows').innerHTML = '';
    btn.textContent = '展开文件列表';
  }
}
async function loadFiles(){
  const r = await fetch('/api/files');
  const d = await r.json();
  const tb = document.getElementById('fileRows');
  if(!d.files || !d.files.length){
    tb.innerHTML = '<tr><td colspan="3" style="color:var(--muted)">暂无文件</td></tr>';
  }else{
    tb.innerHTML = d.files.map(f=>{
      const t = new Date(f.mtime*1000).toLocaleString('zh-CN',{hour12:false});
      const icon = f.kind==='dir' ? '📁 ' : '🎬 ';
      return `<tr><td>${icon}${f.name.replace(/</g,'&lt;')}</td><td class="num">${fmtSize(f.size)}</td><td class="num">${t}</td></tr>`;
    }).join('');
  }
  if(d.logs) document.getElementById('logBox').textContent = d.logs.join('\n');
}
window.addEventListener('beforeunload', ()=>{
  if(screenOpen){
    navigator.sendBeacon('/api/hide_beacon');
  }
});
</script>
</body>
</html>
"""


LOGIN_PAGE = r"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>远程下载 · 登录</title>
<style>
  * { box-sizing:border-box; }
  body { margin:0; min-height:100vh; display:flex; align-items:center; justify-content:center; padding:18px;
         font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:#0f172a; color:#e2e8f0; }
  .box { width:100%; max-width:360px; background:#1e293b; border:1px solid #334155; border-radius:14px; padding:24px; }
  h1 { margin:0 0 6px; font-size:19px; }
  .sub { font-size:13px; color:#94a3b8; margin-bottom:18px; }
  label { display:block; font-size:13px; color:#cbd5e1; margin:12px 0 6px; }
  input { width:100%; background:#0b1220; color:#e2e8f0; border:1px solid #334155; border-radius:8px;
          padding:11px 12px; font-size:15px; outline:none; }
  input:focus { border-color:#3b82f6; }
  button { width:100%; margin-top:18px; background:#3b82f6; color:#fff; border:none; border-radius:8px;
           padding:11px; font-size:15px; font-weight:600; cursor:pointer; }
  button:hover { background:#2563eb; }
  .err { margin-top:12px; padding:9px 12px; border-radius:8px; background:#451a03; border:1px solid #b45309;
         color:#fde68a; font-size:13px; }
</style>
</head>
<body>
<form class="box" method="post" action="/login">
  <h1>⚡ 远程下载</h1>
  <div class="sub">登录一次后 30 天内免重复输入</div>
  <label for="u">账号</label>
  <input id="u" name="username" type="text" value="__DEFAULT_USER__" autocomplete="username" required>
  <label for="p">密码</label>
  <input id="p" name="password" type="password" autocomplete="current-password" autofocus required>
  __ERR_HTML__
  <button type="submit">登录</button>
</form>
</body>
</html>
"""


def _session_token():
    return hmac.new(
        AUTH_PASS.encode("utf-8"),
        f"xl-session-v1:{AUTH_USER}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _is_authed(self):
        if not AUTH_PASS:
            return True
        # 1. Cookie session
        cookie_hdr = self.headers.get("Cookie", "")
        if cookie_hdr:
            c = http.cookies.SimpleCookie()
            try:
                c.load(cookie_hdr)
                if SESSION_COOKIE in c and hmac.compare_digest(c[SESSION_COOKIE].value, _session_token()):
                    return True
            except Exception:
                pass
        # 2. HTTP Basic Auth (兼容脚本/curl)
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                raw = base64.b64decode(hdr[6:].strip()).decode("utf-8", "ignore")
                u, _, p = raw.partition(":")
                if hmac.compare_digest(u, AUTH_USER) and hmac.compare_digest(p, AUTH_PASS):
                    return True
            except Exception:
                pass
        return False

    def _send_html(self, html, code=200):
        b = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _render_login(self, err="", code=200):
        err_html = f'<div class="err">{err}</div>' if err else ""
        page = LOGIN_PAGE.replace("__DEFAULT_USER__", AUTH_USER).replace("__ERR_HTML__", err_html)
        self._send_html(page, code=code)

    def _send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        global LAST_VIEW_TS
        p = urllib.parse.urlparse(self.path).path
        if p == "/login":
            if self._is_authed():
                self.send_response(303)
                self.send_header("Location", "/")
                self.end_headers()
                return
            return self._render_login()
        if not self._is_authed():
            if p == "/":
                return self._render_login()
            return self._send_json({"ok": False, "error": "unauthorized"}, 401)
        if p == "/":
            self._send_html(HTML_PAGE)
        elif p == "/api/shot":
            try:
                if WINDOW_SHOWN:
                    LAST_VIEW_TS = time.time()
                jpg = take_shot_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(jpg)))
                self.end_headers()
                self.wfile.write(jpg)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
        elif p == "/api/files":
            self._send_json({"ok": True, "files": list_nas_files(), "logs": LAST_LOG})
        else:
            self.send_error(404)

    def do_POST(self):
        global LAST_VIEW_TS
        p = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b""

        if p == "/login":
            ct = self.headers.get("Content-Type", "")
            u, pw = "", ""
            if "application/json" in ct:
                try:
                    d = json.loads(body.decode("utf-8"))
                    u, pw = str(d.get("username", "")), str(d.get("password", ""))
                except Exception:
                    pass
            else:
                qs = urllib.parse.parse_qs(body.decode("utf-8", "ignore"))
                u = (qs.get("username") or [""])[0].strip()
                pw = (qs.get("password") or [""])[0].strip()
            if (not AUTH_PASS) or (hmac.compare_digest(u, AUTH_USER) and hmac.compare_digest(pw, AUTH_PASS)):
                self.send_response(303)
                self.send_header("Set-Cookie", f"{SESSION_COOKIE}={_session_token()}; Path=/; HttpOnly; SameSite=Lax; Max-Age={SESSION_MAX_AGE}")
                self.send_header("Location", "/")
                self.end_headers()
            else:
                self._render_login("账号或密码错误，请重试", code=401)
            return

        if p == "/logout":
            self.send_response(303)
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0")
            self.send_header("Location", "/")
            self.end_headers()
            return

        if not self._is_authed():
            return self._send_json({"ok": False, "error": "unauthorized"}, 401)

        if p == "/api/hide_beacon":
            threading.Thread(target=lambda: (OP_LOCK.acquire(), set_xunlei_window("hide"), OP_LOCK.release()), daemon=True).start()
            return self._send_json({"ok": True})

        try:
            data = json.loads((body or b"{}").decode("utf-8"))
        except Exception:
            return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)

        if p == "/api/window":
            mode = "show" if data.get("mode") == "show" else "hide"
            with OP_LOCK:
                set_xunlei_window(mode)
            add_log("唤出迅雷画面" if mode == "show" else "最小化隐藏迅雷")
            return self._send_json({"ok": True, "mode": mode})
        elif p == "/api/submit":
            links = extract_links(data.get("text", ""))
            if not links:
                return self._send_json({"ok": False, "message": "未识别到有效链接（支持 magnet:? / thunder:// / ed2k:// / http(s)://）"}, 400)
            try:
                res = push_links_to_xunlei(links, keep_visible=bool(data.get("keep_visible")))
                return self._send_json(res)
            except Exception as e:
                add_log(f"投递异常: {e}")
                return self._send_json({"ok": False, "message": f"投递失败：{e}"}, 500)
        elif p == "/api/click":
            x, y = int(data.get("x", 0)), int(data.get("y", 0))
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                pve_vminput(["click", str(x), str(y)], timeout=20)
            add_log(f"远程点击 ({x}, {y})")
            return self._send_json({"ok": True})
        elif p == "/api/key":
            k = str(data.get("key", "esc"))
            if not re.match(r"^[a-z0-9_-]+$", k):
                return self._send_json({"ok": False, "error": "Invalid key"}, 400)
            with OP_LOCK:
                LAST_VIEW_TS = time.time()
                pve_vminput(["key", k], timeout=20)
            add_log(f"发送按键 {k}")
            return self._send_json({"ok": True})
        else:
            self.send_error(404)


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    threading.Thread(target=auto_hide_watchdog, daemon=True).start()
    add_log(f"迅雷隐私投递服务启动，监听 0.0.0.0:{PORT}（鉴权={'开启' if AUTH_PASS else '关闭'}，自动隐藏={AUTO_HIDE_SEC}s）")
    ThreadedServer(("0.0.0.0", PORT), Handler).serve_forever()
