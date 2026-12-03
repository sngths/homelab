#!/usr/bin/env python3
"""极简迅雷批量磁力投递与监控 Web 服务（运行在 home-jump，监听 :8088）。

功能：
  1. 网页批量粘贴多条磁力/下载链接（magnet/thunder/ed2k/http），后台自动写入 VM 209 剪贴板，
     等待迅雷解析完并自动点击「立即下载」，直接落盘群晖 /volume1/backup/nas1/qb-downloads/xunlei。
  2. 网页实时查看 VM 209 迅雷画面（支持直接点击截图远程点掉偶发广告弹窗）。
  3. 实时列出群晖 xunlei 目录文件与大小，彻底告别手动开远程桌面复制粘贴。
"""
import base64
import html
import http.server
import json
import os
import re
import socketserver
import subprocess
import threading
import time
import urllib.parse

PORT = int(os.environ.get("XUNLEI_WEB_PORT", "8088"))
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
    quoted = " ".join(subprocess.list2cmdline([a]) if " " in a else a for a in args)
    # Use python shlex-like safe single quotes for bash
    import shlex
    cmd = f"vminput {VMID} " + " ".join(shlex.quote(a) for a in args)
    return run_ssh(PVE2, cmd, timeout=timeout)


def take_shot_bytes():
    r = pve_vminput(["shot"], timeout=25)
    m = re.search(r"===SHOT===([A-Za-z0-9+/=\s]+?)===END===", r.stdout)
    if not m:
        raise RuntimeError(f"截屏失败: {r.stderr or r.stdout[-300:]}")
    return base64.b64decode(re.sub(r"\s+", "", m.group(1)))


def probe_xunlei_pixels():
    """在 pve2 上截屏并采样关键坐标 RGB，判断迅雷当前弹窗状态。"""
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
    'big_dl_btn': im.getpixel((858, 703)),      # 解析完成大窗「立即下载」深色按钮
    'small_dl_btn': im.getpixel((865, 478)),    # 小窗「立即下载」按钮
    'small_modal_hdr': im.getpixel((400, 260)), # 新建任务弹窗左上白色区域
    'big_modal_hdr': im.getpixel((400, 120)),   # 大弹窗左上白色区域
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
        # 提取行内的有效协议链接
        matches = re.findall(r"(?:magnet:\?[^\s]+|ed2k://[^\s]+|thunder://[^\s]+|https?://[^\s]+)", s, re.I)
        candidates = matches if matches else []
        for c in candidates:
            if c not in seen:
                seen.add(c)
                links.append(c)
    return links


def ensure_xunlei_running():
    r = vm_ps("if (Get-Process thunder -EA SilentlyContinue) { 'UP' } else { Start-ScheduledTask -TaskName 'AutoStart-Xunlei'; 'STARTING' }")
    if "STARTING" in r.stdout:
        add_log("迅雷未运行，已触发自启并等待窗口就绪...")
        time.sleep(8)


def push_links_to_xunlei(links):
    with OP_LOCK:
        ensure_xunlei_running()
        payload = "\r\n".join(links)
        b64 = base64.b64encode(payload.encode("utf-8")).decode()
        add_log(f"开始投递 {len(links)} 条链接到 VM 209 迅雷...")

        # 1. 写入剪贴板（写入 ProgramData 避开 Windows\Temp 权限限制）
        ps = (
            f"[IO.File]::WriteAllBytes('C:\\ProgramData\\xl-clip.txt', [Convert]::FromBase64String('{b64}'));"
            "Start-ScheduledTask -TaskName 'xl-clip';"
            "Start-Sleep -Milliseconds 1200;"
            "'CLIP_OK'"
        )
        r = vm_ps(ps, timeout=25)
        if "CLIP_OK" not in r.stdout:
            raise RuntimeError(f"写入剪贴板失败: {r.stderr or r.stdout}")

        # 2. 等待 1.8 秒看迅雷是否已通过剪贴板监控自动弹出大解析窗
        time.sleep(1.8)
        pts = probe_xunlei_pixels()
        auto_triggered = is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"])

        if not auto_triggered:
            # 主动打开「+ 新建」->「新建链接任务」-> 粘贴 -> 点初始「立即下载」
            add_log("主动打开迅雷新建任务窗口并粘贴链接...")
            pve_vminput([
                "seq",
                "click 836 33", "wait 0.7",
                "click 800 88", "wait 0.7",
                "click 640 355", "wait 0.3",
                "key ctrl-a", "key ctrl-v", "wait 1.2",
            ], timeout=45)

            pts = probe_xunlei_pixels()
            if not (is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"])):
                # 如果当前停在文本粘贴小窗，点击小窗右下角「立即下载」触发解析
                pve_vminput(["seq", "click 865 478", "wait 1.0"], timeout=25)

        # 3. 轮询等待磁力解析完成（大弹窗右下角「立即下载」变为深色/蓝色可点状态）
        clicked = False
        for i in range(16):
            pts = probe_xunlei_pixels()
            if is_dark_btn(pts["big_dl_btn"]) or is_blue_btn(pts["big_dl_btn"]):
                add_log(f"磁力解析完成（第 {i+1} 次检测），自动点击「立即下载」")
                pve_vminput(["seq", "click 858 703", "wait 2.5"], timeout=25)
                clicked = True
                break
            time.sleep(1.5)

        if clicked:
            add_log(f"成功提交 {len(links)} 条任务到迅雷（落盘 Z:\\xunlei）")
            return {"ok": True, "count": len(links), "message": f"已自动提交 {len(links)} 条链接并点击立即下载！"}
        else:
            add_log("等待解析超时（可能为冷门死链或出现额外提示窗），请查看下方实时画面")
            return {
                "ok": False,
                "count": len(links),
                "message": "链接已粘贴进迅雷，但 24 秒内未检测到「立即下载」亮起（可能仍在解析或有提示窗），请直接看下方实时画面或点击画面操作。",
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
<title>家里迅雷批量投递 · Homelab</title>
<style>
  :root { --bg:#0f172a; --card:#1e293b; --line:#334155; --text:#e2e8f0; --muted:#94a3b8; --accent:#3b82f6; --ok:#22c55e; --warn:#f59e0b; }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); }
  .wrap { max-width:1100px; margin:0 auto; padding:18px; }
  header { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px; margin-bottom:16px; }
  h1 { font-size:20px; margin:0; display:flex; align-items:center; gap:8px; }
  .links a { color:#93c5fd; text-decoration:none; font-size:13px; padding:6px 10px; border:1px solid var(--line); border-radius:8px; }
  .links a:hover { background:#1e293b; }
  .card { background:var(--card); border:1px solid var(--line); border-radius:12px; padding:16px; margin-bottom:16px; }
  textarea { width:100%; min-height:130px; background:#0b1220; color:var(--text); border:1px solid var(--line); border-radius:8px; padding:10px; font-family:ui-monospace,monospace; font-size:13px; resize:vertical; }
  .bar { display:flex; flex-wrap:wrap; gap:10px; align-items:center; margin-top:10px; }
  button { background:var(--accent); color:#fff; border:none; border-radius:8px; padding:9px 16px; font-size:14px; font-weight:600; cursor:pointer; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  button.sec { background:#334155; font-weight:500; font-size:13px; padding:7px 12px; }
  button.sec:hover { background:#475569; }
  .msg { font-size:13px; margin-top:10px; padding:10px 12px; border-radius:8px; display:none; }
  .msg.ok { display:block; background:#052e16; border:1px solid #166534; color:#86efac; }
  .msg.err { display:block; background:#451a03; border:1px solid #b45309; color:#fde68a; }
  .screen-wrap { position:relative; border:1px solid var(--line); border-radius:8px; overflow:hidden; background:#000; }
  #screen { width:100%; display:block; cursor:crosshair; }
  .hint { font-size:12px; color:var(--muted); margin-top:6px; }
  table { width:100%; border-collapse:collapse; font-size:13px; margin-top:8px; }
  th, td { text-align:left; padding:8px 6px; border-bottom:1px solid var(--line); }
  th { color:var(--muted); font-weight:500; }
  .num { text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }
  .log { font-family:ui-monospace,monospace; font-size:12px; color:var(--muted); max-height:140px; overflow:auto; white-space:pre-wrap; background:#0b1220; padding:10px; border-radius:8px; margin-top:8px; }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>⚡ 家里迅雷批量投递（VM 209 → NAS）</h1>
    <div class="links">
      <a href="http://192.168.1.58:8080" target="_blank">qBittorrent 备胎 (:8080)</a>
      <a href="http://192.168.1.54:8096" target="_blank">Jellyfin (:8096)</a>
    </div>
  </header>

  <div class="card">
    <div style="font-size:13px;color:var(--muted);margin-bottom:8px;">
      粘贴 1 条或多条磁力/下载链接（每行一条，自动过滤杂文字），下载目录固定为群晖 <code>/volume1/backup/nas1/qb-downloads/xunlei</code>
    </div>
    <textarea id="urls" placeholder="magnet:?xt=urn:btih:...&#10;magnet:?xt=urn:btih:..."></textarea>
    <div class="bar">
      <button id="btnSubmit" onclick="submitLinks()">一键推送到迅雷下载</button>
      <button class="sec" onclick="document.getElementById('urls').value=''">清空输入</button>
      <span id="statusText" style="font-size:13px;color:var(--muted);"></span>
    </div>
    <div id="msgBox" class="msg"></div>
  </div>

  <div class="card">
    <div style="display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px;margin-bottom:10px;">
      <strong>迅雷实时画面（点击画面可远程点掉偶发广告弹窗）</strong>
      <div style="display:flex;gap:8px;align-items:center;">
        <label style="font-size:13px;color:var(--muted);"><input type="checkbox" id="autoRef" checked> 每 8 秒自动刷新</label>
        <button class="sec" onclick="refreshShot()">刷新画面</button>
        <button class="sec" onclick="sendEsc()">按 Esc 关弹窗</button>
        <button class="sec" onclick="clickDownloadBtn()">手动点「立即下载」</button>
      </div>
    </div>
    <div class="screen-wrap">
      <img id="screen" src="/api/shot" alt="迅雷画面" onclick="onScreenClick(event)">
    </div>
    <div class="hint">提示：如果迅雷弹出会员推广框，直接点一下图片上的 × 或点上面「按 Esc 关弹窗」即可，无需开远程桌面。</div>
  </div>

  <div class="card">
    <div style="display:flex;align-items:center;justify-content:space-between;">
      <strong>NAS 下载目录（/volume1/backup/nas1/qb-downloads/xunlei）</strong>
      <button class="sec" onclick="loadFiles()">刷新列表</button>
    </div>
    <table>
      <thead><tr><th>名称</th><th class="num">大小</th><th class="num">更新时间</th></tr></thead>
      <tbody id="fileRows"><tr><td colspan="3" style="color:var(--muted)">加载中...</td></tr></tbody>
    </table>
    <div id="logBox" class="log"></div>
  </div>
</div>

<script>
function fmtSize(b){
  if(b>=1073741824) return (b/1073741824).toFixed(2)+' GB';
  if(b>=1048576) return (b/1048576).toFixed(1)+' MB';
  if(b>=1024) return (b/1024).toFixed(0)+' KB';
  return b+' B';
}
function refreshShot(){
  document.getElementById('screen').src = '/api/shot?t=' + Date.now();
}
async function submitLinks(){
  const raw = document.getElementById('urls').value.trim();
  if(!raw) return;
  const btn = document.getElementById('btnSubmit');
  const box = document.getElementById('msgBox');
  const st = document.getElementById('statusText');
  btn.disabled = true;
  st.textContent = '正在推送到迅雷并等待解析，请稍候（约 5~20 秒）...';
  box.className = 'msg';
  try{
    const r = await fetch('/api/submit', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({text:raw})});
    const d = await r.json();
    box.textContent = d.message || d.error || '完成';
    box.className = 'msg ' + (d.ok ? 'ok' : 'err');
    if(d.ok) document.getElementById('urls').value = '';
    refreshShot();
    loadFiles();
  }catch(e){
    box.textContent = '请求失败：' + e;
    box.className = 'msg err';
  }finally{
    btn.disabled = false;
    st.textContent = '';
  }
}
async function onScreenClick(ev){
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
  setTimeout(()=>{ refreshShot(); loadFiles(); }, 1500);
}
async function loadFiles(){
  try{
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
  }catch(e){}
}
loadFiles();
setInterval(()=>{ if(document.getElementById('autoRef').checked) refreshShot(); }, 8000);
setInterval(loadFiles, 15000);
</script>
</body>
</html>
"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send_json(self, obj, code=200):
        b = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        p = urllib.parse.urlparse(self.path).path
        if p == "/":
            b = HTML_PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
        elif p == "/api/shot":
            try:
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
        p = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b"{}"
        try:
            data = json.loads(body.decode("utf-8"))
        except Exception:
            return self._send_json({"ok": False, "error": "Invalid JSON"}, 400)

        if p == "/api/submit":
            links = extract_links(data.get("text", ""))
            if not links:
                return self._send_json({"ok": False, "message": "未识别到有效链接（支持 magnet:? / thunder:// / ed2k:// / http(s)://）"}, 400)
            try:
                res = push_links_to_xunlei(links)
                return self._send_json(res)
            except Exception as e:
                add_log(f"投递异常: {e}")
                return self._send_json({"ok": False, "message": f"投递失败：{e}"}, 500)
        elif p == "/api/click":
            x, y = int(data.get("x", 0)), int(data.get("y", 0))
            with OP_LOCK:
                pve_vminput(["click", str(x), str(y)], timeout=20)
            add_log(f"远程点击 ({x}, {y})")
            return self._send_json({"ok": True})
        elif p == "/api/key":
            k = str(data.get("key", "esc"))
            if not re.match(r"^[a-z0-9_-]+$", k):
                return self._send_json({"ok": False, "error": "Invalid key"}, 400)
            with OP_LOCK:
                pve_vminput(["key", k], timeout=20)
            add_log(f"发送按键 {k}")
            return self._send_json({"ok": True})
        else:
            self.send_error(404)


class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


if __name__ == "__main__":
    add_log(f"迅雷批量投递服务启动，监听 0.0.0.0:{PORT}")
    ThreadedServer(("0.0.0.0", PORT), Handler).serve_forever()
