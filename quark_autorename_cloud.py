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
  SETTLE_SEC       文件变动后多久才开始处理，默认 300 秒（5 分钟），0 表示不等待
"""
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API_PC = "https://drive-pc.quark.cn/1/clouddrive"
API_M = "https://drive-m.quark.cn/1/clouddrive"
API_Q = "https://drive.quark.cn/1/clouddrive"
API = API_PC
COOKIE = os.environ.get("QUARK_COOKIE", "").strip()
ROOTS = [x.strip() for x in os.environ.get("ROOTS", "/影视").split(",") if x.strip()]
TMDB_KEY = os.environ.get("TMDB_API_KEY", "").strip()
DRY = os.environ.get("DRY_RUN", "") == "1"
# 变动缓冲：文件最后变动不足这么多秒就先不动它，避免改名改到还在转存/上传的半截文件
SETTLE = int(os.environ.get("SETTLE_SEC", "300") or 0)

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
    HOSTS = [(API_PC, "pc"), (API_M, "android"), (API_Q, "pc")]

    def __init__(self, cookie):
        self.h = {"Cookie": cookie, "User-Agent": UA,
                  "Referer": "https://pan.quark.cn/",
                  "Origin": "https://pan.quark.cn",
                  "Accept": "application/json, text/plain, */*",
                  "Accept-Language": "zh-CN,zh;q=0.9",
                  "sec-ch-ua": '"Chromium";v="131", "Not_A Brand";v="24"',
                  "sec-ch-ua-mobile": "?0",
                  "sec-ch-ua-platform": '"Windows"',
                  "X-Requested-With": "XMLHttpRequest",
                  "Content-Type": "application/json"}
        self.host = self.HOSTS[0]      # (域名, fr)

    def _req(self, path, params=None, body=None, verbose=False):
        """按通道顺序试。GET 通常能通，POST 若被风控会挂到超时，就换下一个域名。"""
        data = json.dumps(body).encode() if body is not None else None
        order = [self.host] + [x for x in self.HOSTS if x[0] != self.host[0]]
        for host, fr in order:
            p = dict(params or {})
            p.update({"pr": "ucpro", "fr": fr, "_t": int(time.time() * 1000)})
            url = host + path + "?" + urllib.parse.urlencode(p)
            req = urllib.request.Request(url, data=data, headers=self.h,
                                         method="POST" if data else "GET")
            try:
                with urllib.request.urlopen(req, timeout=15) as r:
                    raw = r.read().decode("utf-8", "ignore")
            except urllib.error.HTTPError as e:
                try:
                    b = e.read().decode("utf-8", "ignore")[:300]
                except Exception:
                    b = ""
                log("    HTTP %s %s | %s" % (e.code, host.split("/")[2], b))
                self.host = (host, fr)
                return {"code": -1}
            except (socket.timeout, TimeoutError):
                log("    超时 15s：%s %s" % (host.split("/")[2], path))
                continue
            except Exception as e:
                log("    网络异常 %s：%r" % (host.split("/")[2], e))
                continue

            if self.host != (host, fr):
                log("    通道可用：%s" % host.split("/")[2])
                self.host = (host, fr)
            try:
                d = json.loads(raw)
            except Exception:
                log("    返回非 JSON：%s" % raw[:200])
                return {"code": -1}
            if verbose:
                log("    响应 code=%s message=%s"
                    % (d.get("code"), d.get("message") or d.get("error") or ""))
            return d
        log("    所有通道都不通，放弃本次请求")
        return {"code": -1}

    def ls(self, fid):
        d = self._req("/file/sort", params={
            "pdir_fid": fid, "_page": "1", "_size": "200",
            "_fetch_total": "1", "_sort": "file_type:asc,updated_at:desc"})
        return (d.get("data") or {}).get("list") or []

    def rename(self, fid, name):
        if DRY:
            return True
        d = self._req("/file/rename",
                      body={"fid": fid, "file_name": name, "format_type": ""},
                      verbose=True)
        return d.get("code") == 0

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


_EPS_CACHE = {}
_FAIL = [0]          # 连续改名失败计数，>=2 就直接收工，别把额度耗在超时上


def tmdb_episodes(tv_id, season):
    key = (str(tv_id), int(season))
    if key in _EPS_CACHE:
        return _EPS_CACHE[key]
    if TMDB_KEY:
        q = tmdb_q(language="zh-CN")
        d = json.loads(http("https://api.themoviedb.org/3/tv/%s/season/%d?" % (tv_id, season) + q))
        out = [(e["episode_number"], e.get("name") or "", e.get("air_date") or "")
               for e in d.get("episodes", [])]
        _EPS_CACHE[key] = out
        return out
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
    _EPS_CACHE[key] = out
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


def pick_show(show, want_season, dates, periods):
    """选剧 + 选季。

    dates   ：文件名里出现的日期集合，例如 {"2026-11-28"}
    periods ：文件名里出现的期号集合，例如 {"第8期上"}

    规则（按优先级）：
      1. 目录名里写明了季号 → 直接用（用户显式指定，最可信）
      2. 拿文件日期比对各季的播出日期，命中最多的那季胜出
      3. 日期全不中（TMDB 还没更新/文件名无日期）→ 拿期号比对各季的集标题
      4. 两种信号都为 0 → 放弃，不猜
    """
    dates = {d for d in dates if d}
    periods = {p for p in periods if p}

    if not dates and not periods:
        return None

    best = None          # (score, season, tid, why)
    for tid, _n, _y in tmdb_search(show)[:4]:
        try:
            seasons = tmdb_seasons(tid)
        except Exception:
            continue
        nums = sorted([s[0] for s in seasons if s[0] > 0], reverse=True)
        if not nums:
            continue

        if want_season and want_season in nums:
            return tid, want_season, "目录指定第%d季" % want_season

        for sn in nums:
            try:
                eps = tmdb_episodes(tid, sn)
            except Exception:
                continue
            if not eps:
                continue

            season_dates = {e[2] for e in eps if e[2]}
            dh = len(dates & season_dates)

            ph = 0
            if periods:
                titles = [e[1].replace(" ", "") for e in eps]
                for p in periods:
                    key = p.replace(" ", "")
                    if any(key in t for t in titles):
                        ph += 1

            score = dh * 2 + ph          # 日期权重更高
            better = (score > 0 and (best is None or score > best[0]
                                     or (score == best[0] and best[2] == tid
                                         and sn > best[1])))
            if better:
                if dh:
                    why = "日期命中 %d/%d" % (dh, len(dates))
                else:
                    why = "期号命中 %d/%d" % (ph, len(periods))
                best = (score, sn, tid, why)
            if best and best[0] == len(dates) * 2 + len(periods):
                break
        if best and best[0] == len(dates) * 2 + len(periods):
            break

    if not best:
        return None
    return best[2], best[1], best[3]


def file_age(f):
    """文件最后一次变动距今多少秒（夸克给的是毫秒时间戳）。拿不到返回 None。

    注意：l_updated_at 是「转存前原文件的创建时间」，不能用来判断刚转存；
    真正代表这次上传/转存动作的是 updated_at。
    """
    ts = f.get("updated_at") or f.get("l_updated_at")
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        return None
    if ts > 1e11:          # 毫秒
        ts //= 1000
    return max(0, int(time.time()) - ts)


def process_folder(q, dirname, fid):
    files = [f for f in q.ls(fid) if not f.get("dir")]
    if not files:
        return 0

    todo, waiting = [], 0
    for f in files:
        fn = f["file_name"]
        if re.search(r"S\d{1,2}E\d{1,3}", fn, re.I):
            continue
        if any(w in fn for w in SKIP_WORDS):
            continue
        if not (file_date(fn) or file_period(fn)):
            continue
        age = file_age(f)
        if SETTLE > 0 and age is not None and age < SETTLE:
            waiting += 1
            log("[%s] 刚变动 %d 秒，还差 %d 秒才处理：%s"
                % (dirname, age, SETTLE - age, fn))
            continue
        todo.append(f)
    if waiting:
        log("[%s] %d 个文件还在缓冲期，下次运行再处理" % (dirname, waiting))
    if not todo:
        return 0

    show = show_name_of(dirname)
    want_season = season_of(dirname)

    dates = {file_date(f["file_name"]) for f in todo}
    dates.discard(None)
    periods = {file_period(f["file_name"]) for f in todo}
    periods.discard(None)

    picked = pick_show(show, want_season, dates, periods)
    if not picked:
        log("[%s] TMDB 搜不到，或文件名里的日期/期号跟任何一季都对不上，跳过" % dirname)
        return 0
    tv_id, season, season_why = picked

    try:
        eps = tmdb_episodes(tv_id, season)
    except Exception as e:
        log("[%s] 拉取第%d季失败：%r" % (dirname, season, e))
        return 0
    if not eps:
        log("[%s] 第%d季没有分集数据，跳过" % (dirname, season))
        return 0

    by_date = {e[2]: e[0] for e in eps if e[2]}
    log("[%s] TMDB %s 第%d季（%s），%d 集；待处理 %d 个文件"
        % (dirname, tv_id, season, season_why, len(eps), len(todo)))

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
            log("  %s [%s] %s -> %s" % ("DRY" if DRY else "OK", why, fn, new))
            done += 1
            _FAIL[0] = 0
        else:
            log("  FAIL %s" % fn)
            _FAIL[0] += 1
            if _FAIL[0] >= 2:
                log("  改名连续失败 2 次，多半是夸克风控或网络拦截，本次提前结束")
                break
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
                try:
                    total += process_folder(q, it["file_name"], it["fid"])
                except Exception as e:
                    log("[%s] 处理出错，跳过这个目录：%r" % (it["file_name"], e))
            if _FAIL[0] >= 2:
                break
        if _FAIL[0] >= 2:
            break
    if DRY:
        log("完成（DRY 预览模式），可改名 %d 个，实际未改动任何文件" % total)
    else:
        log("完成，共改名 %d 个" % total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
