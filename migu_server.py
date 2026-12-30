# -*- coding: utf-8 -*-
"""咪咕直播本地自动刷新服务（免登录 720P）。

仅用 Python 标准库，兼容 Python 3.8+（Win7 可用）。

功能：
  在本机起一个 HTTP 服务，对外提供一份"永远新鲜"的咪咕直播 m3u：
  - OK影视 直播订阅填 http://本机IP:8200/live.m3u ，App 里点刷新即拿最新令牌；
  - 令牌超过 TTL（默认 2 小时）后，下次有人来取会自动重新生成；
  - 频道列表缓存在本地 channels_cache.json，重启服务不用重拉。

用法：
  python migu_server.py            # 默认端口 8200
  python migu_server.py 9000       # 指定端口
  浏览器打开 http://127.0.0.1:8200/ 可看状态页。
"""

import datetime
import hashlib
import json
import os
import random
import socket
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ---------------- 可按需修改的配置 ----------------
PORT = 8200                 # 服务端口
TTL_HOURS = 2.0             # 令牌刷新间隔（小时）：超过后下次取用自动重签
CACHE_FILE = "migu_live_cache.m3u"
CHANNELS_CACHE = "channels_cache.json"
# 想要的分类；留空列表表示全部
WANT_CATEGORIES = ["央视", "卫视", "地方", "新闻", "教育", "少儿", "纪实", "影视", "体育", "综艺", "熊猫"]
# --------------------------------------------------

APP_VERSION = "2600034600"
APP_VERSION_SHORT = APP_VERSION[:8]
CLIENT_CHANNEL_ID = "2600034600-99000-201600010010028"
SIGN_SECRET = "2cac4f2c6c3346a5b34e085725ef7e33migu"
PLAY_URL_BASE = "https://play.miguvideo.com/playurl/v1/play/playurl"
CHANNEL_LIST_BASE = "https://program-sc.miguvideo.com/live/v2/tv-data/"
TOP_CATEGORY_ID = "1ff892f2b5ab4a79be6e25b69d2f5d05"

UA = ("Mozilla/5.0 (Linux; Android 13; SM-G9910) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/89.0.4343.0 Mobile Safari/537.36")

_lock = threading.Lock()
_state = {"content": None, "built_at": 0.0, "building": False, "ok": 0, "total": 0, "err": ""}


def md5_hex(text):
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def http_get_json(url, headers=None, timeout=25):
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "ignore"))


def build_playurl_request(pid, rate_type=3):
    timestamp = str(int(time.time() * 1000))
    salt = "%06d25" % random.randint(0, 999999)
    md5_ = md5_hex(timestamp + pid + APP_VERSION_SHORT)
    sign = md5_hex(md5_ + SIGN_SECRET + salt[:4])
    params = ("?sign=%s&rateType=%d&contId=%s&timestamp=%s&salt=%s"
              "&flvEnable=true&super4k=true&4kvivid=true&2Kvivid=true&vivid=2"
              % (sign, rate_type, pid, timestamp, salt))
    # 不能带 appCode 头，咪咕已拉黑旧版 AppVersion + appCode 组合（BLACK_APP_OR_TERMINAL）
    headers = {
        "AppVersion": APP_VERSION,
        "TerminalId": "android",
        "X-UP-CLIENT-CHANNEL-ID": CLIENT_CHANNEL_ID,
        "ClientId": md5_hex(str(int(time.time() * 1000))),
    }
    return PLAY_URL_BASE + params, headers


def ddcalcu_720p(video_url, pid):
    pu_data = video_url.split("&puData=")[1]
    keys = "cdabyzwxkl"
    day_key = keys[int(datetime.date.today().strftime("%Y%m%d")[2])]
    pid_key = keys[int(pid[6])]
    out = []
    for i in range(len(pu_data) // 2):
        out.append(pu_data[len(pu_data) - i - 1])
        out.append(pu_data[i])
        if i == 1:
            out.append("v")
        elif i == 2:
            out.append(day_key)
        elif i == 3:
            out.append(pid_key)
        elif i == 4:
            out.append("a")
    return "%s&ddCalcu=%s&sv=10004&ct=android" % (video_url, "".join(out))


def fetch_channels_all():
    """拉全部分类下的频道，带本地缓存。返回 [(name, pid, group)]。"""
    if os.path.exists(CHANNELS_CACHE):
        try:
            with open(CHANNELS_CACHE, "r", encoding="utf-8") as f:
                return [tuple(c) for c in json.load(f)]
        except Exception:
            pass
    cats = http_get_json(CHANNEL_LIST_BASE + TOP_CATEGORY_ID)
    live_list = (cats.get("body") or {}).get("liveList", [])
    channels, seen = [], set()
    for c in live_list:
        if not c.get("vomsID"):
            continue
        name = c.get("name") or ""
        if WANT_CATEGORIES and name not in WANT_CATEGORIES:
            continue
        try:
            data = http_get_json(CHANNEL_LIST_BASE + c["vomsID"])
        except Exception as e:
            print("  分类 %s 拉取失败: %s" % (name, e))
            continue
        for ch in (data.get("body") or {}).get("dataList", []):
            cname, pid = ch.get("name"), str(ch.get("pID") or "")
            if cname and pid and pid not in seen:
                seen.add(pid)
                channels.append((cname, pid, name or "直播"))
        time.sleep(0.3)
    if channels:
        with open(CHANNELS_CACHE, "w", encoding="utf-8") as f:
            json.dump([list(c) for c in channels], f, ensure_ascii=False)
    return channels


def resolve_playurl(pid, rate_type=3, retries=1):
    for attempt in range(retries + 1):
        try:
            url, headers = build_playurl_request(pid, rate_type=rate_type)
            obj = http_get_json(url, headers=headers)
            body = obj.get("body") or {}
            if obj.get("rid") != "SUCCESS":
                raise RuntimeError("rid=%s %s" % (obj.get("rid"), obj.get("msg") or obj.get("message")))
            video_url = (body.get("urlInfo") or {}).get("url")
            if not video_url:
                raise RuntimeError("playurl 未返回播放地址")
            real_pid = str((body.get("content") or {}).get("contId") or pid)
            return ddcalcu_720p(video_url, real_pid)
        except Exception:
            if attempt >= retries:
                return None
            time.sleep(1)


def build_m3u():
    channels = fetch_channels_all()
    lines = ["#EXTM3U"]
    ok = 0
    for idx, (name, pid, group) in enumerate(channels, 1):
        url = resolve_playurl(pid)
        if url:
            ok += 1
            lines.append('#EXTINF:-1 tvg-id="%s" tvg-name="%s" group-title="%s",%s' % (name, name, group, name))
            lines.append("#EXTVLCOPT:http-user-agent=okhttp/4.9.1")
            lines.append(url)
        if idx % 20 == 0:
            print("  生成进度 %d/%d（成功 %d）" % (idx, len(channels), ok))
        time.sleep(0.2)
    content = "\n".join(lines) + "\n"
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        f.write(content)
    return content, ok, len(channels)


def refresh_if_needed(force=False):
    """过期或强制时在后台重新生成；返回是否发起了刷新。"""
    with _lock:
        expired = (not _state["content"]) or (time.time() - _state["built_at"] > TTL_HOURS * 3600)
        if _state["building"] or not (expired or force):
            return False
        _state["building"] = True
    def worker():
        try:
            print("开始重新生成直播列表 ...")
            content, ok, total = build_m3u()
            with _lock:
                _state.update(content=content, built_at=time.time(), ok=ok, total=total, err="")
            print("生成完成：成功 %d / %d" % (ok, total))
        except Exception as e:
            with _lock:
                _state["err"] = str(e)
            print("生成失败: %s" % e)
        finally:
            with _lock:
                _state["building"] = False
    threading.Thread(target=worker, daemon=True).start()
    return True


def load_cache():
    """启动时先加载磁盘缓存，避免重启就空窗。"""
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                _state["content"] = f.read()
            _state["built_at"] = os.path.getmtime(CACHE_FILE)
            print("已加载缓存（生成于 %s）" % datetime.datetime.fromtimestamp(_state["built_at"]).strftime("%H:%M"))
        except Exception:
            pass


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("223.5.5.5", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path in ("/live.m3u", "/live", "/m3u"):
            with _lock:
                content = _state["content"]
                building = _state["building"]
                built_at = _state["built_at"]
            if content:
                # 过期就顺手触发后台刷新，本次先给旧的（还能撑一会儿）
                refresh_if_needed()
                self._send(200, content, "audio/x-mpegurl; charset=utf-8")
            elif building:
                self._send(503, "正在生成直播列表，请 1 分钟后重试（首次约 2-3 分钟）")
            else:
                refresh_if_needed(force=True)
                self._send(503, "正在生成直播列表，请 1 分钟后重试")
            return
        if path == "/refresh":
            started = refresh_if_needed(force=True)
            self._send(200, "已开始刷新" if started else "刷新进行中或列表仍新鲜")
            return
        # 状态页
        with _lock:
            built = datetime.datetime.fromtimestamp(_state["built_at"]).strftime("%Y-%m-%d %H:%M:%S") if _state["built_at"] else "无"
            ok, total, building, err = _state["ok"], _state["total"], _state["building"], _state["err"]
        html = ("<!DOCTYPE html><html><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>咪咕直播服务</title></head><body style='font-family:sans-serif'>"
                "<h3>咪咕直播本地服务</h3><p>订阅地址：http://%s:%d/live.m3u</p>"
                "<p>上次生成：%s（每 %.0f 小时自动重签）</p>"
                "<p>频道：成功 %s / 共 %s %s</p><p><a href='/refresh'>强制刷新</a></p></body></html>"
                % (local_ip(), PORT, built, TTL_HOURS,
                   ("%d" % ok) if ok else ("生成中" if building else "—"),
                   ("%d" % total) if total else "—",
                   ("<br>最近错误：%s" % err) if err else ""))
        self._send(200, html, "text/html; charset=utf-8")

    def log_message(self, fmt, *args):
        pass


def main():
    if len(sys.argv) > 1 and sys.argv[1].isdigit():
        global PORT
        PORT = int(sys.argv[1])
    load_cache()
    refresh_if_needed()  # 启动即后台生成
    ip = local_ip()
    print("=" * 46)
    print("咪咕直播本地服务已启动")
    print("OK影视 直播订阅填：http://%s:%d/live.m3u" % (ip, PORT))
    print("状态页：http://127.0.0.1:%d/   Ctrl+C 退出" % PORT)
    print("=" * 46)
    try:
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
    except KeyboardInterrupt:
        print("已退出")


if __name__ == "__main__":
    main()
