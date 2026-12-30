# -*- coding: utf-8 -*-
"""咪咕直播 m3u 生成器（免登录 720P）。

仅用 Python 标准库，兼容 Python 3.8+（Win7 可用）。
用法：python migu_live.py [输出文件.m3u]
默认输出 migu_live.m3u。令牌有时效，过期后重跑本脚本即可刷新。
"""

import datetime
import hashlib
import json
import random
import sys
import time
import urllib.request

APP_VERSION = "2600034600"
APP_VERSION_SHORT = APP_VERSION[:8]
CLIENT_CHANNEL_ID = "2600034600-99000-201600010010028"
SIGN_SECRET = "2cac4f2c6c3346a5b34e085725ef7e33migu"
PLAY_URL_BASE = "https://play.miguvideo.com/playurl/v1/play/playurl"
CHANNEL_LIST_BASE = "https://program-sc.miguvideo.com/live/v2/tv-data/"
TOP_CATEGORY_ID = "1ff892f2b5ab4a79be6e25b69d2f5d05"

UA = ("Mozilla/5.0 (Linux; Android 13; SM-G9910) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/89.0.4343.0 Mobile Safari/537.36")

# 想要的分类（与咪咕返回的 name 对应）；留空列表表示全部分类
WANT_CATEGORIES = ["央视", "卫视", "地方", "新闻", "教育", "少儿", "纪实", "影视", "体育", "综艺", "熊猫"]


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
    """构造免登录 playurl 请求（720P）。返回 (完整URL, 请求头)。"""
    timestamp = str(int(time.time() * 1000))
    salt = "%06d25" % random.randint(0, 999999)
    md5_ = md5_hex(timestamp + pid + APP_VERSION_SHORT)
    sign = md5_hex(md5_ + SIGN_SECRET + salt[:4])
    params = ("?sign=%s&rateType=%d&contId=%s&timestamp=%s&salt=%s"
              "&flvEnable=true&super4k=true&4kvivid=true&2Kvivid=true&vivid=2"
              % (sign, rate_type, pid, timestamp, salt))
    # 注意：不能带 appCode 头，咪咕已拉黑旧版 AppVersion + appCode 组合（BLACK_APP_OR_TERMINAL）
    headers = {
        "AppVersion": APP_VERSION,
        "TerminalId": "android",
        "X-UP-CLIENT-CHANNEL-ID": CLIENT_CHANNEL_ID,
        "ClientId": md5_hex(str(int(time.time() * 1000))),
    }
    return PLAY_URL_BASE + params, headers


def ddcalcu_720p(video_url, pid):
    """旧版 720p ddCalcu 加密（纯字符串算法，日键取 yyyyMMdd 第 3 位）。"""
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


def fetch_categories():
    data = http_get_json(CHANNEL_LIST_BASE + TOP_CATEGORY_ID)
    return [c for c in (data.get("body") or {}).get("liveList", []) if c.get("vomsID")]


def fetch_channels(voms_id):
    data = http_get_json(CHANNEL_LIST_BASE + voms_id)
    result = []
    for ch in (data.get("body") or {}).get("dataList", []):
        name = ch.get("name")
        pid = str(ch.get("pID") or "")
        if name and pid:
            result.append({"name": name, "pID": pid})
    return result


def resolve_playurl(pid, rate_type=3, retries=1):
    """解析频道播放地址（已带 ddCalcu）。失败返回 None。"""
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
        except Exception as e:
            if attempt >= retries:
                print("  [失败] pid=%s: %s" % (pid, e))
                return None
            time.sleep(1)


def main():
    out_path = sys.argv[1] if len(sys.argv) > 1 else "migu_live.m3u"
    print("拉取频道分类 ...")
    cats = fetch_categories()
    channels = []          # [(name, pid, group)]
    seen = set()
    for c in cats:
        name = c.get("name") or ""
        if WANT_CATEGORIES and name not in WANT_CATEGORIES:
            continue
        voms = c["vomsID"]
        try:
            chs = fetch_channels(voms)
        except Exception as e:
            print("分类 %s 拉取失败: %s" % (name, e))
            continue
        print("分类 %s: %d 个频道" % (name, len(chs)))
        for ch in chs:
            key = ch["pID"]
            if key in seen:
                continue
            seen.add(key)
            channels.append((ch["name"], ch["pID"], name or "直播"))
        time.sleep(0.3)

    print("共 %d 个频道，开始解析播放地址 ..." % len(channels))
    lines = ["#EXTM3U"]
    ok = 0
    for idx, (name, pid, group) in enumerate(channels, 1):
        url = resolve_playurl(pid)
        if url:
            ok += 1
            lines.append('#EXTINF:-1 tvg-id="%s" tvg-name="%s" group-title="%s",%s' % (name, name, group, name))
            lines.append(url)
        if idx % 10 == 0:
            print("进度 %d/%d（成功 %d）" % (idx, len(channels), ok))
        time.sleep(0.2)

    with open(out_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print("完成：成功 %d / 共 %d，已写入 %s" % (ok, len(channels), out_path))


if __name__ == "__main__":
    main()
