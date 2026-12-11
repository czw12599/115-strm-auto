#!/usr/bin/env python3
"""115-strm-auto：自动找 115 最新目录树，生成 STRM 文件。

115 网盘生成的目录树文件名带时间戳（如 根目录20261211152900_目录树.txt），
每次都不一样。本程序通过 AList 接口列出 115 挂载根目录，自动挑最新的一份
*_目录树.txt 下载解析，按里面的路径/文件名在本地生成 .strm 文件，
内容指向 AList 直链，供 Emby 扫描播放。不用手动改名。

环境变量：
  ALIST_URL        AList 地址，默认 http://192.168.110.200:5244
  ALIST_MOUNT      115 在 AList 中的挂载路径，默认 /115
  ALIST_TOKEN      可选，AList 没开 guest 时填令牌
  STRM_DIR         STRM 输出目录，默认 /data
  INTERVAL_MIN     定时同步间隔分钟，默认 0 不定时，面板手动生成
  EXCLUDE_LEVELS   生成路径时去掉目录树前几层，默认 1（去掉根目录层）
  DELETE_ABSENT    是否删除目录树里已不存在的 .strm，默认 1
  MEDIA_EXTENSIONS 媒体后缀，逗号分隔
"""

import json
import os
import re
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "1.3.3"
ALIST_URL = os.getenv("ALIST_URL", "http://192.168.110.200:5244").rstrip("/")
ALIST_MOUNT = "/" + os.getenv("ALIST_MOUNT", "/115").strip("/")
ALIST_TOKEN = os.getenv("ALIST_TOKEN", "").strip()
STRM_DIR = os.getenv("STRM_DIR", "/data")
INTERVAL_MIN = int(os.getenv("INTERVAL_MIN", "0"))  # 0=不定时，面板手动生成
EXCLUDE_LEVELS = int(os.getenv("EXCLUDE_LEVELS", "1"))
DELETE_ABSENT = os.getenv("DELETE_ABSENT", "1") not in ("0", "false", "no")
MEDIA_EXTENSIONS = {
    e.strip().lower().lstrip(".")
    for e in os.getenv(
        "MEDIA_EXTENSIONS",
        "mp4,mkv,avi,mov,wmv,flv,webm,mpg,mpeg,vob,iso,ts,m2ts,"
        "mp3,flac,wav,aac,ogg,wma,m4a,ape",
    ).split(",")
    if e.strip()
}

_last_tree_key = ""
PANEL_PORT = int(os.getenv("PANEL_PORT", "3200"))
_state = {"last_sync": "", "last_result": "尚未同步", "tree": "", "running": False}


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def http_json(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": ALIST_TOKEN} if ALIST_TOKEN else {})},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def http_get(url: str) -> bytes:
    req = urllib.request.Request(
        url,
        headers={"Authorization": ALIST_TOKEN} if ALIST_TOKEN else {},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return resp.read()


def list_dir(path: str) -> list[dict]:
    data = http_json(f"{ALIST_URL}/api/fs/list",
                     {"path": path, "refresh": True})
    if data.get("code") != 200:
        raise RuntimeError(f"AList 列目录失败（{path}）：{data.get('message')}")
    return (data.get("data") or {}).get("content") or []


def find_tree_candidates() -> list[str]:
    """根目录+二级文件夹里全部目录树相对路径，最新在前。"""
    """在挂载根目录及其二级文件夹里找最新的一份 *_目录树.txt，返回相对路径。"""
    candidates: list[tuple[str, dict]] = []

    def collect(prefix: str, items: list[dict]) -> None:
        for it in items:
            name = str(it.get("name", ""))
            if not it.get("is_dir") and name.endswith("目录树.txt"):
                candidates.append((f"{prefix}/{name}" if prefix else name, it))

    root_items = list_dir(ALIST_MOUNT)
    collect("", root_items)
    for it in root_items:
        if it.get("is_dir"):
            sub = str(it.get("name", ""))
            try:
                collect(sub, list_dir(f"{ALIST_MOUNT}/{sub}"))
            except Exception as exc:
                log(f"列二级文件夹 {sub} 失败，跳过：{exc}")
    if not candidates:
        return []

    def sort_key(pair: tuple[str, dict]) -> tuple:
        _rel, it = pair
        digits = re.findall(r"\d{8,}", str(it.get("name", "")))
        return (digits[-1] if digits else "", str(it.get("modified", "")))

    candidates.sort(key=sort_key, reverse=True)
    return [rel for rel, _it in candidates]


def find_latest_tree() -> str | None:
    found = find_tree_candidates()
    return found[0] if found else None


def parse_tree(text: str) -> list[str]:
    """解析 115 目录树，返回全部条目的相对路径列表。"""
    paths: list[str] = []
    stack: list[str] = []
    for raw in text.splitlines():
        line = raw.lstrip("\ufeff").strip()
        if not line:
            continue
        depth = line.count("|")
        name = line.split("|-")[-1].strip()
        if not name:
            continue
        while len(stack) > depth:
            stack.pop()
        if len(stack) == depth and stack:
            stack.pop()
        stack.append(name)
        paths.append("/".join(stack))
    return paths


def sync_once(tree_name: str | None = None) -> None:
    global _last_tree_key
    tree_name = tree_name or find_latest_tree()
    if not tree_name:
        log(f"{ALIST_MOUNT} 根目录及二级文件夹里没找到 *_目录树.txt，先在 115 里生成一份")
        return
    url = (f"{ALIST_URL}/d" + urllib.parse.quote(ALIST_MOUNT) + "/"
           + urllib.parse.quote(tree_name))  # 中文路径必须编码
    raw = http_get(url)
    key = f"{tree_name}:{len(raw)}"
    if key == _last_tree_key:
        log(f"目录树没变化（{tree_name}），跳过")
        return
    text = None
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in raw[:200]:
        text = raw.decode("utf-16", "replace")
    for enc in (() if text else ("utf-8-sig", "gb18030", "utf-8")):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", "replace")
    paths = parse_tree(text)
    generated: set[str] = set()
    count = 0
    for path in paths:
        parts = path.split("/")
        if len(parts) <= EXCLUDE_LEVELS:
            continue
        rel = "/".join(parts[EXCLUDE_LEVELS:])
        ext = rel.rsplit(".", 1)[-1].lower() if "." in rel else ""
        if ext not in MEDIA_EXTENSIONS:
            continue
        strm_path = os.path.join(STRM_DIR, rel + ".strm")
        os.makedirs(os.path.dirname(strm_path), exist_ok=True)
        content = (f"{ALIST_URL}/d" + urllib.parse.quote(ALIST_MOUNT)
                   + "/" + urllib.parse.quote(rel))
        old = ""
        if os.path.exists(strm_path):
            with open(strm_path, encoding="utf-8") as f:
                old = f.read()
        if old != content:
            with open(strm_path, "w", encoding="utf-8") as f:
                f.write(content)
            count += 1
        generated.add(os.path.abspath(strm_path))
    deleted = 0
    if DELETE_ABSENT and os.path.isdir(STRM_DIR):
        for root, _dirs, files in os.walk(STRM_DIR, topdown=False):
            for fn in files:
                if fn.endswith(".strm"):
                    full = os.path.abspath(os.path.join(root, fn))
                    if full not in generated:
                        os.remove(full)
                        deleted += 1
            if root != STRM_DIR and not os.listdir(root):
                os.rmdir(root)
    _last_tree_key = key
    msg = (f"已同步 {tree_name}：解析 {len(paths)} 条，"
           f"共 {len(generated)} 个 STRM，"
           f"新建/更新 {count}，删除 {deleted}")
    _state.update(last_sync=time.strftime("%Y-%m-%d %H:%M:%S"),
                  last_result=msg, tree=tree_name)
    log(msg)


PANEL_HTML = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>115-STRM 自动生成</title>
<link rel="icon" type="image/svg+xml" href="/favicon.ico">
<style>
*{box-sizing:border-box}
body{font-family:system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif;
margin:0;min-height:100vh;display:flex;flex-direction:column;align-items:center;
justify-content:center;padding:32px 16px;color:#e2e8f0;
background:radial-gradient(900px 500px at 20% -10%,#1d4ed855,transparent),
radial-gradient(800px 500px at 90% 110%,#0ea5e955,transparent),#0b1220}
.card{background:linear-gradient(160deg,#1e293bcc,#0f172acc);backdrop-filter:blur(12px);
border:1px solid #ffffff1f;border-radius:20px;padding:30px 28px;max-width:540px;width:100%;
box-shadow:0 24px 60px #0009}
.head{display:flex;align-items:center;gap:14px;margin-bottom:4px}
.logo{width:46px;height:46px;border-radius:13px;flex:none;display:grid;place-items:center;
background:linear-gradient(135deg,#2563eb,#0ea5e9);box-shadow:0 8px 20px #2563eb66}
h1{font-size:21px;margin:0;letter-spacing:.5px}
.sub{color:#94a3b8;font-size:13px;margin:2px 0 0}
.ver{background:#2563eb33;color:#93c5fd;border:1px solid #2563eb66;border-radius:999px;
padding:1px 9px;font-size:12px;margin-left:6px;vertical-align:2px}
.row{display:flex;justify-content:space-between;gap:16px;padding:10px 2px;
border-bottom:1px solid #ffffff14;font-size:14px}
.row span{color:#94a3b8;flex:none}
.row b{color:#dbeafe;font-weight:500;text-align:right;word-break:break-all}
label{display:block;color:#94a3b8;font-size:13px;margin:18px 0 8px}
select{width:100%;padding:12px;border-radius:12px;background:#0b1220;color:#e2e8f0;
border:1px solid #334155;font-size:14px;outline:none}
select:focus{border-color:#2563eb}
button{background:linear-gradient(135deg,#2563eb,#0284c7);color:#fff;border:0;
border-radius:12px;padding:14px 22px;font-size:16px;font-weight:600;cursor:pointer;
width:100%;margin-top:14px;transition:.15s;box-shadow:0 10px 24px #2563eb55}
button:hover:not(:disabled){filter:brightness(1.12);transform:translateY(-1px)}
button:disabled{background:#475569;cursor:wait;box-shadow:none}
#msg{margin-top:14px;font-size:14px;color:#a5b4fc;min-height:20px;line-height:1.6}
footer{margin-top:22px;text-align:center;color:#64748b;font-size:13px;line-height:1.9}
footer a{color:#93c5fd;text-decoration:none}
footer a:hover{text-decoration:underline}
</style></head><body>
<div class="card">
<div class="head">
<div class="logo"><svg width="24" height="24" viewBox="0 0 24 24"><path d="M8 5v14l11-7z" fill="white"/></svg></div>
<div><h1>115-STRM 自动生成<span class="ver" id="ver"></span></h1>
<p class="sub">自动找 115 最新目录树，按文件名生成 STRM</p></div></div>
<div class="row"><span>AList</span><b id="alist">-</b></div>
<div class="row"><span>115 挂载路径</span><b id="mount">-</b></div>
<div class="row"><span>当前目录树</span><b id="tree">-</b></div>
<div class="row"><span>上次同步</span><b id="last">-</b></div>
<div class="row"><span>结果</span><b id="result">-</b></div>
<label>选择目录树文件</label>
<select id="treeSel"></select>
<button id="btn" onclick="sync()">立即生成 STRM</button>
<button id="updBtn" onclick="checkUpdate()" style="background:#1e293b;
border:1px solid #334155;box-shadow:none">检测版本</button>
<div id="msg"></div>
<div id="upd" style="margin-top:6px;font-size:13px;color:#fbbf24"></div>
</div>
<footer>115-strm-auto<br>
<a href="https://github.com/czw12599/115-strm-auto" target="_blank" rel="noopener">github.com/czw12599/115-strm-auto</a>
</footer>
<script>
async function refresh(){
  const j=await (await fetch('/api/status')).json();
  ver.textContent='v'+j.version; alist.textContent=j.alist; mount.textContent=j.mount;
  tree.textContent=j.tree||'未同步'; last.textContent=j.last_sync||'-';
  result.textContent=j.last_result;
  btn.disabled=j.running; btn.textContent=j.running?'生成中…':'立即生成 STRM';
}
async function loadTrees(){
  try{
    const j=await (await fetch('/api/trees')).json();
    treeSel.innerHTML=j.trees.map(t=>'<option>'+t+'</option>').join('')
      ||'<option value="">没找到目录树文件</option>';
  }catch(e){ treeSel.innerHTML='<option value="">读取失败</option>'; }
}
async function sync(){
  btn.disabled=true; btn.textContent='生成中…'; msg.textContent='';
  try{
    const j=await (await fetch('/api/sync',{method:'POST',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({tree:treeSel.value})})).json();
    msg.textContent=j.message;
  }catch(e){ msg.textContent='请求失败：'+e; }
  refresh();
}
refresh(); loadTrees();
async function checkUpdate(){
  updBtn.disabled=true; updBtn.textContent='检测中…'; upd.textContent='';
  try{
    const j=await (await fetch('/api/update-check')).json();
    upd.textContent=!j.latest?'检测失败，网络不通':
      j.has_update?'有新版本 v'+j.latest+'，拉取镜像更新':
      '已是最新版本 v'+j.current;
  }catch(e){ upd.textContent='检测失败：'+e; }
  updBtn.disabled=false; updBtn.textContent='检测版本';
} setInterval(refresh,5000);
</script></body></html>"""


class PanelHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, code, body, ctype="application/json"):
        data = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/api/status":
            self._send(200, json.dumps({
                "version": VERSION, "alist": ALIST_URL, "mount": ALIST_MOUNT, **_state},
                ensure_ascii=False))
        elif self.path == "/api/trees":
            try:
                trees = find_tree_candidates()
                self._send(200, json.dumps({"trees": trees},
                                           ensure_ascii=False))
            except Exception as exc:
                self._send(200, json.dumps(
                    {"trees": [], "message": f"读取失败：{exc}"},
                    ensure_ascii=False))
        elif self.path == "/api/update-check":
            latest = ""
            for url in (
                "https://raw.githubusercontent.com/czw12599/"
                "115-strm-auto/main/main.py",
                "https://ghfast.top/https://raw.githubusercontent.com/"
                "czw12599/115-strm-auto/main/main.py",
            ):
                try:
                    req = urllib.request.Request(
                        url, headers={"User-Agent": "115-strm-auto"})
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        head = resp.read(4096).decode("utf-8", "replace")
                    m = re.search(r'VERSION = "([0-9.]+)"', head)
                    if m:
                        latest = m.group(1)
                        break
                except Exception:
                    continue
            self._send(200, json.dumps(
                {"current": VERSION, "latest": latest,
                 "has_update": bool(latest) and latest != VERSION},
                ensure_ascii=False))
        elif self.path == "/favicon.ico":
            svg = ("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>"
                   "<rect width='64' height='64' rx='14' fill='#2563eb'/>"
                   "<path d='M26 20l20 12-20 12z' fill='white'/></svg>")
            self._send(200, svg, "image/svg+xml")
        elif self.path in ("/", "/index.html"):
            self._send(200, PANEL_HTML, "text/html")
        else:
            self._send(404, json.dumps({"message": "not found"}))

    def do_POST(self):
        if self.path != "/api/sync":
            self._send(404, json.dumps({"message": "not found"}))
            return
        if _state["running"]:
            self._send(200, json.dumps(
                {"ok": False, "message": "正在同步中，请稍等"},
                ensure_ascii=False))
            return
        _state["running"] = True
        try:
            global _last_tree_key
            _last_tree_key = ""  # 手动点击强制重新同步
            length = int(self.headers.get("Content-Length") or 0)
            chosen = ""
            if length:
                try:
                    chosen = json.loads(
                        self.rfile.read(length).decode()).get("tree", "")
                except Exception:
                    chosen = ""
            sync_once(chosen or None)
            self._send(200, json.dumps(
                {"ok": True, "message": _state["last_result"]},
                ensure_ascii=False))
        except Exception as exc:
            _state["last_result"] = f"同步失败：{exc}"
            self._send(200, json.dumps(
                {"ok": False, "message": _state["last_result"]},
                ensure_ascii=False))
        finally:
            _state["running"] = False


def start_panel() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PANEL_PORT), PanelHandler)
    log(f"面板已启动：http://0.0.0.0:{PANEL_PORT}")
    server.serve_forever()


def main() -> None:
    log(f"115-strm-auto v{VERSION} 启动：AList {ALIST_URL}，挂载 {ALIST_MOUNT}，"
        f"输出 {STRM_DIR}，间隔 {INTERVAL_MIN} 分钟")
    if INTERVAL_MIN <= 0:
        log("定时同步已关闭，面板手动生成")
        start_panel()  # 只跑面板，不自动同步
        return
    import threading
    threading.Thread(target=start_panel, daemon=True).start()
    while True:
        try:
            sync_once()
        except Exception as exc:  # 单次失败不退出，下个周期重试
            log(f"同步失败：{exc}")
        time.sleep(INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
