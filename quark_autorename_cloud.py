# -*- coding: utf-8 -*-
"""
夸克综艺自动改名 —— 云端单文件版（无 AList 依赖）

环境变量：
  QUARK_COOKIE   夸克网盘 cookie（必填）
  ROOTS          扫描根目录，逗号分隔，默认 /影视
  DRY_RUN        设为 1 则只打印不改名
"""
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

API = "https://drive-pc.quark.cn/1/clouddrive"
COOKIE = os.environ.get("QUARK_COOKIE", "").strip()
ROOTS = [x.strip() for x in os.environ.get("ROOTS", "/影视").split(",") if x.strip()]
DRY = os.environ.get("DRY_RUN", "") == "1"

SKIP_WORDS = ("加更", "花絮", "特辑", "纯享", "预告", "先导", "彩蛋", "幕后")
CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8,
      "九": 9, "十": 10, "十一": 11, "十二": 12, "十三": 13, "十四": 14,
      "十五": 15, "十六": 16, "十七": 17, "十八": 18, "十九": 19, "二十": 20}


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def to_int(s):
    s = s.strip()
    return int(s) if s.isdigit() else CN.get(s)


class Quark:
    def __init__(self, cookie):
        self.h = {"Cookie": cookie,
                  "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                  "Referer": "https://pan.quark.cn/",
                  "Content-Type": "application/json"}

    def _req(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, headers=self.h,
                                     method="POST" if data else "GET")
        with urllib.request.urlopen(req, timeout=25) as r:
            return json.loads(r.read().decode())

    def ls(self, fid):
        q = urllib.parse.urlencode({"pr": "ucpro", "fr": "pc", "pdir_fid": fid,
                                    "_page": "1", "_size": "200", "_fetch_total": "1",
                                    "_sort": "file_type:asc,updated_at:desc"})
        try:
            return (self._req("/file/sort?" + q).get("data") or {}).get("list") or []
        except Exception:
            return []

    def rename(self, fid, name):
        if DRY:
            log("  [DRY] " + name)
            return True
        q = urllib.parse.urlencode({"pr": "ucpro", "fr": "pc"})
        try:
            return self._req("/file/rename?" + q, {"fid": fid, "file_name": name}).get("code") == 0
        except Exception:
            return False

    def resolve(self, path):
        fid = "0"
        for p in [x for x in path.strip("/").split("/") if x]:
            nxt = next((i["fid"] for i in self.ls(fid)
                        if i.get("file_name") == p and i.get("dir")), None)
            if not nxt:
                return None
            fid = nxt
        return fid


def guess_season(*texts):
    for t in texts:
        if not t:
            continue
        m = re.search(r"[Ss]eason\s*(\d{1,2})", t, re.I) or re.search(r"[Ss](\d{1,2})(?:[Ee]\d+)?", t)
        if m:
            return int(m.group(1))
        m = re.search(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*[季部]", t)
        if m and to_int(m.group(1)):
            return to_int(m.group(1))
    return None


def clean_name(d):
    s = re.sub(r"[Ss]eason\s*\d{1,2}", "", d, flags=re.I)
    s = re.sub(r"[Ss]\d{1,2}(?!\d)", "", s)
    s = re.sub(r"第\s*[0-9一二三四五六七八九十]{1,3}\s*[季部]", "", s)
    s = re.sub(r"[\(（]?\s*(19|20)\d{2}\s*[\)）]?", "", s)
    s = re.sub(r"[\[【].*?[\]】]", "", s)
    s = re.sub(r"[（(]\s*[)）]", "", s)
    s = re.sub(r"[\\/:*?\"<>|]", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" .-_()（）")
    return s or d


def parse_ep(fn):
    stem = os.path.splitext(fn)[0]
    m = re.search(r"第\s*([0-9]{1,3}|[一二三四五六七八九十]{1,3})\s*期\s*(上|下)?", stem)
    if not m:
        return None
    n = to_int(m.group(1))
    return (n, m.group(2), m.end(), stem) if n else None


def make_title(stem, pos):
    t = stem[pos:].lstrip("：: 　-·、")
    t = re.sub(r"[\(（]\d+[\)）]$", "", t).strip()
    return re.sub(r"[\\/:*?\"<>|]", "", t)[:60]


def scan(q, fid, depth=0):
    out = []
    for it in q.ls(fid):
        if it.get("dir"):
            if depth < 2:
                for s in scan(q, it["fid"], depth + 1):
                    out.append((s[0], s[1], it["file_name"]))
        else:
            out.append((it["fid"], it["file_name"], None))
    return out


def process(q, dirname, fid):
    files = scan(q, fid)
    hits, season_from_files = [], None
    for f in files:
        m = re.search(r"S(\d{1,2})E(\d{1,3})", f[1], re.I)
        if m:
            season_from_files = season_from_files or int(m.group(1))
            continue
        if any(w in f[1] for w in SKIP_WORDS):
            continue
        r = parse_ep(f[1])
        if r:
            hits.append((f, r))
    if not hits:
        return 0

    show = clean_name(dirname)
    season = (guess_season(dirname) or season_from_files
              or guess_season(*[h[0][2] for h in hits if h[0][2]])
              or guess_season(*[h[0][1] for h in hits]))
    if not season:
        log("[%s] 推断不出季号，跳过" % dirname)
        return 0

    log("[%s] %s 第%d季，%d 个待处理" % (dirname, show, season, len(hits)))
    done, seen = 0, {}
    for (fid_, fname, _s), (n, part, pos, stem) in hits:
        ep = n * 2 if part == "下" else n * 2 - 1
        if ep in seen:
            log("  ! 第%d集重复：%s" % (ep, fname))
            continue
        seen[ep] = fname
        title = make_title(stem, pos)
        ext = os.path.splitext(fname)[1].lower() or ".mkv"
        new = "%s.S%02dE%02d" % (show, season, ep) + ("." + title if title else "") + ext
        if new == fname:
            continue
        if q.rename(fid_, new):
            log("  OK %s -> %s" % (fname, new))
            done += 1
        else:
            log("  FAIL %s" % fname)
    return done


def main():
    if not COOKIE:
        log("错误：未设置 QUARK_COOKIE")
        return 1
    q = Quark(COOKIE)
    total = 0
    for root in ROOTS:
        rfid = q.resolve(root)
        if not rfid:
            log("根目录不存在：%s" % root)
            continue
        for it in q.ls(rfid):
            if it.get("dir"):
                total += process(q, it["file_name"], it["fid"])
    log("完成，共改名 %d 个" % total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
