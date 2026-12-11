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
  INTERVAL_MIN     检查间隔分钟，默认 60；设 0 只跑一次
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

ALIST_URL = os.getenv("ALIST_URL", "http://192.168.110.200:5244").rstrip("/")
ALIST_MOUNT = "/" + os.getenv("ALIST_MOUNT", "/115").strip("/")
ALIST_TOKEN = os.getenv("ALIST_TOKEN", "").strip()
STRM_DIR = os.getenv("STRM_DIR", "/data")
INTERVAL_MIN = int(os.getenv("INTERVAL_MIN", "60"))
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


def find_latest_tree() -> str | None:
    """列 AList 挂载根目录，挑最新的一份 *_目录树.txt。"""
    data = http_json(f"{ALIST_URL}/api/fs/list",
                     {"path": ALIST_MOUNT, "refresh": True})
    if data.get("code") != 200:
        raise RuntimeError(f"AList 列目录失败：{data.get('message')}")
    items = (data.get("data") or {}).get("content") or []
    trees = [
        it for it in items
        if not it.get("is_dir")
        and str(it.get("name", "")).endswith("目录树.txt")
    ]
    if not trees:
        return None

    def sort_key(it: dict) -> tuple:
        name = str(it.get("name", ""))
        digits = re.findall(r"\d{8,}", name)
        return (digits[-1] if digits else "", str(it.get("modified", "")))

    trees.sort(key=sort_key)
    return str(trees[-1]["name"])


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


def sync_once() -> None:
    global _last_tree_key
    tree_name = find_latest_tree()
    if not tree_name:
        log(f"{ALIST_MOUNT} 根目录下没找到 *_目录树.txt，先在 115 里生成一份")
        return
    url = (f"{ALIST_URL}/d{ALIST_MOUNT}/"
           + urllib.parse.quote(tree_name))
    raw = http_get(url)
    key = f"{tree_name}:{len(raw)}"
    if key == _last_tree_key:
        log(f"目录树没变化（{tree_name}），跳过")
        return
    text = None
    for enc in ("utf-8-sig", "gb18030", "utf-8"):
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
        content = (f"{ALIST_URL}/d{ALIST_MOUNT}/"
                   + urllib.parse.quote(rel))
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
    log(f"已同步 {tree_name}：共 {len(generated)} 个 STRM，"
        f"新建/更新 {count}，删除 {deleted}")


def main() -> None:
    log(f"115-strm-auto 启动：AList {ALIST_URL}，挂载 {ALIST_MOUNT}，"
        f"输出 {STRM_DIR}，间隔 {INTERVAL_MIN} 分钟")
    while True:
        try:
            sync_once()
        except Exception as exc:  # 单次失败不退出，下个周期重试
            log(f"同步失败：{exc}")
        if INTERVAL_MIN <= 0:
            break
        time.sleep(INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
