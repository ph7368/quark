# -*- coding: utf-8 -*-
"""
夸克综艺/剧集 智能改名 —— 按元数据匹配（云端版）

思路：
  1. 目录名 = 剧名 → 去 TMDB 搜索，拿到剧集 ID 和季列表
  2. 拉取该季所有集：集号 / 中文标题 / 播出日期
  3. 每个视频文件，按下面顺序匹配集号：
     a) 文件名带日期            → 匹配 air_date
     b) 文件名带「第N期上/下」  → 匹配集标题（TMDB 标题就叫「第8期上：…」）
     c) 文件名带「第N期」       → 匹配集标题前缀
     d) 都匹配不上              → 跳过并记日志，不瞎改
  4. 改名为 剧名.SxxExx.原副标题.mkv

环境变量：
  QUARK_COOKIE     必填
  ROOTS            扫描根目录，默认 /影视
  TMDB_API_KEY     可选，有 key 走官方 API，没有则抓网页
  DRY_RUN=1        只打印不改名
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
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
DRY = os.environ.get("DRY_RUN", "") == "1"

SKIP_WORDS = ("预告", "先导", "彩蛋", "幕后", "花絮")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def log(m):
    print(time.strftime("%H:%M:%S"), m, flush=True)


def http(url, data=None, headers=None, timeout=30):
    h = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    if TMDB_KEY.startswith("eyJ"):
        # v4 Read Access Token（JWT）
        h["Authorization"] = "Bearer " + TMDB_KEY
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, data=data, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "ignore")


class Quark:
    def __init__(self, cookie):
        self.h = {"Cookie": cookie, "User-Agent": UA,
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
            log("  [DRY] -> " + name)
            return True
        q = urllib.parse.urlencode({"pr": "ucpro", "fr": "pc"})
        try:
            return self._req("/file/rename?" + q,
                             {"fid": fid, "file_name": name}).get("code") == 0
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


def tmdb_q(**kw):
    """v4 JWT 走 header，v3 key 走 api_key 参数"""
    if TMDB_KEY and not TMDB_KEY.startswith("eyJ"):
        kw["api_key"] = TMDB_KEY
    return urllib.parse.urlencode(kw)


def tmdb_search(show):
    if TMDB_KEY:
        q = tmdb_q(query=show, language="zh-CN", include_adult="false")
        d = json.loads(http("https://api.themoviedb.org/3/search/tv?" + q))
        return [(r["id"], r.get("name") or r.get("original_name"),
                 (r.get("first_air_date") or "")[:4]) for r in d.get("results", [])]
    q = urllib.parse.urlencode({"query": show, "language": "zh-CN"})
    html = http("https://www.themoviedb.org/search/tv?" + q)
    out, seen = [], set()
    for m in re.finditer(r'href="(/tv/(\d+)[^"]*)"', html):
        tid = m.group(2)
        if tid in seen:
            continue
        seen.add(tid)
        out.append((tid, "", ""))
    return out


def tmdb_seasons(tv_id):
    if TMDB_KEY:
        q = tmdb_q(language="zh-CN")
        d = json.loads(http("https://api.themoviedb.org/3/tv/%s?" % tv_id + q))
        return [(s["season_number"], s.get("episode_count", 0))
                for s in d.get("seasons", []) if s.get("season_number", 0) > 0]
    html = http("https://www.themoviedb.org/tv/%s/seasons?language=zh-CN" % tv_id)
    out = []
    for m in re.finditer(r"/tv/%s/season/(\d+)" % tv_id, html):
        n = int(m.group(1))
        if n > 0 and n not in [x[0] for x in out]:
            out.append((n, 0))
    return out


def tmdb_episodes(tv_id, season):
    if TMDB_KEY:
        q = tmdb_q(language="zh-CN")
        d = json.loads(http("https://api.themoviedb.org/3/tv/%s/season/%d?" % (tv_id, season) + q))
        return [(e["episode_number"], e.get("name") or "", e.get("air_date") or "")
                for e in d.get("episodes", [])]
    html = http("https://www.themoviedb.org/tv/%s/season/%d?language=zh-CN" % (tv_id, season))
    out = []
    for m in re.finditer(r'/tv/%s/season/%d/episode/(\d+)[^>]*>(.*?)</a>'
                         % (tv_id, season), html, re.S):
        ep = int(m.group(1))
        title = re.sub(r"<[^>]+>", "", m.group(2)).strip()
        tail = html[m.end():m.end() + 1500]
        dm = re.search(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日", tail)
        if dm:
            date = "%s-%02d-%02d" % (dm.group(1), int(dm.group(2)), int(dm.group(3)))
        else:
            dm2 = re.search(r"(\d{4})-(\d{2})-(\d{2})", tail)
            date = "-".join(dm2.groups()) if dm2 else ""
        out.append((ep, title, date))
    return out


def file_date(fn):
    m = re.search(r"(20\d{2})[-._]?(\d{1,2})[-._]?(\d{1,2})", fn)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return "%04d-%02d-%02d" % (y, mo, d)
    return None


def file_period(fn):
    m = re.search(r"第\s*(\d{1,3})\s*期\s*(上|下)?", fn)
    return "第%d期%s" % (int(m.group(1)), m.group(2) or "") if m else None


def show_name_of(dirname):
    s = dirname
    s = re.sub(r"[Ss]eason\s*\d{1,2}", "", s, flags=re.I)
    s = re.sub(r"[Ss]\d{1,2}(?!\d)", "", s)
    s = re.sub(r"第\s*[0-9一二三四五六七八九十]{1,3}\s*[季部]", "", s)
    s = re.sub(r"[\(（]?\s*(19|20)\d{2}\s*[\)）]?", "", s)
    s = re.sub(r"[\[【].*?[\]】]", "", s)
    s = re.sub(r"[（(]\s*[)）]", "", s)
    s = re.sub(r"[\\/:*?\"<>|]", "", s)
    return re.sub(r"\s{2,}", " ", s).strip(" .-_()（）") or dirname


def season_of(dirname):
    m = re.search(r"[Ss]eason\s*(\d{1,2})|[Ss](\d{1,2})(?!\d)", dirname)
    if m:
        return int(m.group(1) or m.group(2))
    m = re.search(r"第\s*([0-9]{1,2}|[一二三四五六七八九十]{1,3})\s*[季部]", dirname)
    if m:
        s = m.group(1)
        cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7,
              "八": 8, "九": 9, "十": 10, "十一": 11, "十二": 12}
        return int(s) if s.isdigit() else cn.get(s)
    return None


def pick_show(show, want_season):
    cands = tmdb_search(show)
    if not cands:
        return None
    best = None
    for tid, _n, _y in cands[:4]:
        try:
            seasons = tmdb_seasons(tid)
        except Exception:
            continue
        if not seasons:
            continue
        if want_season and want_season in [s[0] for s in seasons]:
            return tid, want_season
        if best is None:
            best = (tid, max(seasons, key=lambda x: x[1] or x[0])[0])
    return best


def process_folder(q, dirname, fid):
    files = [f for f in q.ls(fid) if not f.get("dir")]
    if not files:
        return 0

    todo = []
    for f in files:
        fn = f["file_name"]
        if re.search(r"S\d{1,2}E\d{1,3}", fn, re.I):
            continue
        if any(w in fn for w in SKIP_WORDS):
            continue
        if not (file_date(fn) or file_period(fn)):
            continue
        todo.append(f)
    if not todo:
        return 0

    show = show_name_of(dirname)
    want_season = season_of(dirname)

    picked = pick_show(show, want_season)
    if not picked:
        log("[%s] TMDB 搜不到，跳过" % dirname)
        return 0
    tv_id, season = picked

    try:
        eps = tmdb_episodes(tv_id, season)
    except Exception as e:
        log("[%s] 拉取第%d季失败：%r" % (dirname, season, e))
        return 0
    if not eps:
        log("[%s] 第%d季没有分集数据，跳过" % (dirname, season))
        return 0

    by_date = {e[2]: e[0] for e in eps if e[2]}
    log("[%s] TMDB %s 第%d季，%d 集；待处理 %d 个文件"
        % (dirname, tv_id, season, len(eps), len(todo)))

    done, used = 0, set()
    for f in todo:
        fn = f["file_name"]
        ep, why = None, ""

        d = file_date(fn)
        if d and d in by_date:
            ep, why = by_date[d], "日期 " + d

        if ep is None:
            p = file_period(fn)
            if p:
                for e_no, e_title, _x in eps:
                    if p.replace(" ", "") in e_title.replace(" ", ""):
                        ep, why = e_no, "期号 " + p
                        break

        if ep is None:
            m = re.search(r"第\s*(\d{1,3})\s*期", fn)
            if m:
                tag = "第%d期" % int(m.group(1))
                hit = [e[0] for e in eps if tag in e[1].replace(" ", "")]
                if hit:
                    ep, why = hit[0], "期号(模糊) " + tag

        if ep is None:
            log("  ? 匹配不到：%s" % fn)
            continue
        if ep in used:
            log("  ! 第%d集已占用，跳过：%s" % (ep, fn))
            continue
        used.add(ep)

        stem = os.path.splitext(fn)[0]
        title = re.sub(r"^(20\d{2})[-._]?\d{1,2}[-._]?\d{1,2}\s*", "", stem)
        title = re.sub(r"^.*?第\s*\d{1,3}\s*期\s*[上下]?", "", title, count=1)
        title = title.lstrip("：: 　-·、").strip()
        title = re.sub(r"[\(（]\d+[\)）]$", "", title)
        title = re.sub(r"[\\/:*?\"<>|]", "", title)[:50]

        ext = os.path.splitext(fn)[1].lower() or ".mkv"
        new = "%s.S%02dE%02d" % (show, season, ep) + ("." + title if title else "") + ext
        if new == fn:
            continue
        if q.rename(f["fid"], new):
            log("  OK [%s] %s -> %s" % (why, fn, new))
            done += 1
        else:
            log("  FAIL %s" % fn)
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
                total += process_folder(q, it["file_name"], it["fid"])
    log("完成，共改名 %d 个" % total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
