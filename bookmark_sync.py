# -*- coding: utf-8 -*-
"""
Chrome 书签 -> 书签网页  单向同步

原理：直接读 Chrome 的 Bookmarks 文件（只读，绝不写入），
      把「工作」这一栏解析出来，通过本地地址 http://127.0.0.1:8731/ 提供给网页。
      网页每 2 秒取一次数据，Chrome 里有改动，网页自己就变了。

反方向不做任何事：网页上的增删改只存在浏览器 localStorage 里，
本脚本从不写 Chrome 的 Bookmarks 文件，也不调用任何 Chrome 接口。

用法（一般不用手敲，双击 启动同步.bat 即可）：
    python bookmark_sync.py                    启动服务并自动打开网页
    python bookmark_sync.py --once             只把数据写进 bookmarks.html 后退出
    python bookmark_sync.py --no-open          启动服务，不自动开浏览器
    python bookmark_sync.py --port 8800        换端口
    python bookmark_sync.py --root "书签栏/工作"  指定要同步的文件夹
    python bookmark_sync.py --bookmarks D:\\x\\Bookmarks   指定书签文件（调试用）
"""
import argparse
import io
import json
import os
import re
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DEFAULT_PORT = 8731
DEFAULT_ROOT = "工作"
SKIP_SCHEMES = ("javascript:", "data:", "place:", "chrome://", "chrome-extension://", "about:", "edge://")

HERE = os.path.dirname(os.path.abspath(__file__))
HTML_NAME = "bookmarks.html"

# 工作台「前沿瞭望」产出的日报目录（digest2html.py 写到这里）
DEFAULT_DIGEST_DIR = r"C:\Users\11415\AcademicWorkbench\09_工作台程序\data\frontier"
DIGEST_NAME_RE = re.compile(r"^(?:\d{4}-\d{2}-\d{2}|\d{4}-W\d{2})$")


# ---------------------------------------------------------------- 基础工具

def say(msg=""):
    try:
        print(msg, flush=True)
    except Exception:
        pass


def find_bookmarks_file():
    """按 Chrome / Chrome Beta / Edge 的顺序找 Bookmarks 文件"""
    local = os.environ.get("LOCALAPPDATA", "")
    cands = []
    for brand in ("Google\\Chrome", "Google\\Chrome Beta", "Microsoft\\Edge"):
        base = os.path.join(local, brand, "User Data")
        if not os.path.isdir(base):
            continue
        # Default 优先，其次 Profile 1..N
        cands.append(os.path.join(base, "Default", "Bookmarks"))
        for i in range(1, 9):
            cands.append(os.path.join(base, "Profile %d" % i, "Bookmarks"))
    for p in cands:
        if os.path.isfile(p) and os.path.getsize(p) > 20:
            return p
    return None


def read_json_with_retry(path, tries=4, wait=0.08):
    """Chrome 正在写文件时可能读到半截 JSON，重试几次"""
    last = None
    for i in range(tries):
        try:
            with io.open(path, "r", encoding="utf-8", errors="strict") as f:
                return json.load(f)
        except Exception as e:          # noqa: BLE001
            last = e
            time.sleep(wait)
    raise last


def norm_url(u):
    return re.sub(r"/+$", "", str(u or "").strip()).lower()


def is_skippable(url):
    low = str(url or "").strip().lower()
    if not low:
        return True
    return any(low.startswith(s) for s in SKIP_SCHEMES)


SESSION_KEYS = ("sessionid", "sessionenc", "jsessionid", "phpsessid", "sid_token", "showsession")


def clean_url(url):
    """去掉会过期的会话参数，避免书签里存着几小时后就失效的地址。
       只做最小改动：网页本身的正常参数一律保留。"""
    u = str(url or "").strip()
    if not u:
        return u
    u = re.sub(r";jsessionid=[^/?#]*", "", u, flags=re.I)
    try:
        sp = urlsplit(u)
    except Exception:                       # noqa: BLE001
        return u
    if not sp.query:
        return u
    pairs = parse_qsl(sp.query, keep_blank_values=True)
    host = (sp.hostname or "").lower()

    # 网页邮箱：带 sid 的就是登录会话，直接回到站点首页
    if host.startswith("mail.") and any(k.lower() == "sid" for k, _ in pairs):
        return "%s://%s/" % (sp.scheme or "https", sp.netloc)

    kept = [(k, v) for k, v in pairs if k.lower() not in SESSION_KEYS]
    if len(kept) == len(pairs):
        return u
    return urlunsplit((sp.scheme, sp.netloc, sp.path, urlencode(kept), sp.fragment))


# ---------------------------------------------------------------- 解析书签树

def count_urls(node):
    if node.get("type") == "url":
        return 1
    return sum(count_urls(c) for c in node.get("children", []) or [])


def find_folder(node, name, trail=()):
    """深度优先找名字匹配的文件夹，返回 (节点, 路径元组)"""
    if node.get("type") != "folder":
        return None
    here = trail + (str(node.get("name", "")).strip(),)
    if str(node.get("name", "")).strip() == name:
        return node, here
    for c in node.get("children", []) or []:
        got = find_folder(c, name, here)
        if got:
            return got
    return None


def locate_root(data, root_spec):
    """root_spec 可以是 '工作'，也可以是 '书签栏/工作' 这样的路径"""
    roots = data.get("roots", {}) or {}
    parts = [p for p in str(root_spec).replace("\\", "/").split("/") if p.strip()]
    bar_names = {"书签栏", "Bookmarks bar", "Bookmarks Toolbar", "收藏夹栏", "书籤列", "書籤列"}
    if len(parts) >= 2 and parts[0] in bar_names:
        parts = parts[1:]
    order = ["bookmark_bar", "other", "synced"]
    for key in order:
        node = roots.get(key)
        if not node:
            continue
        cur = node
        trail = (str(node.get("name", "")).strip(),)
        ok = True
        for p in parts:
            nxt = None
            for c in cur.get("children", []) or []:
                if c.get("type") == "folder" and str(c.get("name", "")).strip() == p:
                    nxt = c
                    break
            if not nxt:
                ok = False
                break
            cur = nxt
            trail += (p,)
        if ok and parts:
            return cur, trail
    # 退路：全树搜索第一个同名的
    for key in order:
        node = roots.get(key)
        if node:
            got = find_folder(node, parts[0] if parts else root_spec)
            if got:
                return got
    return None, None


def flatten(folder):
    """把文件夹变成 (cats, sites)。category = 根下的第一层文件夹名，sub = 再往里的路径

    去重只按「同一分类同一子组内完全相同」来算。同一个网址出现在两个文件夹里是
    正常用法（例如同一个检索系统既归"明清史相关"又归"文献目录"），必须都保留。
    每条给出稳定 id：网址首次出现用网址本身，重复出现加 \\u0001序号。
    """
    cats, sites = [], []
    seen = {}           # (cat, sub, norm_url) -> 1  同一个坑里不重复列
    dup_n = {}          # norm_url -> 已出现次数

    def add(title, url, cat, sub):
        if is_skippable(url):
            return
        url = clean_url(url)
        k = norm_url(url)
        bk = (cat or "", sub or "", k)
        if bk in seen:
            return
        seen[bk] = 1
        n = dup_n.get(k, 0) + 1
        dup_n[k] = n
        sites.append({
            "id": k if n == 1 else "%s\u0001%d" % (k, n),
            "title": (title or "").strip() or url,
            "url": url.strip(),
            "category": cat,
            "sub": sub,
            "tags": [],
        })

    def walk(node, cat, path):
        for c in node.get("children", []) or []:
            if c.get("type") == "url":
                add(c.get("name", ""), c.get("url", ""), cat, "/".join(path))
            elif c.get("type") == "folder":
                walk(c, cat, path + [str(c.get("name", "")).strip()])

    for child in folder.get("children", []) or []:
        if child.get("type") == "folder":
            cat = str(child.get("name", "")).strip() or "未分类"
            if cat not in cats:
                cats.append(cat)
            walk(child, cat, [])
        elif child.get("type") == "url":
            if "未分类" not in cats:
                cats.insert(0, "未分类")
            add(child.get("name", ""), child.get("url", ""), "未分类", "")

    return cats, sites


_state_cache = {"key": None, "state": None}
_state_lock = threading.Lock()


def build_state(bookmarks_path, root_spec):
    st = os.stat(bookmarks_path)
    key = (bookmarks_path, st.st_mtime_ns, st.st_size, root_spec)
    with _state_lock:
        if _state_cache["key"] == key:
            return _state_cache["state"]

    data = read_json_with_retry(bookmarks_path)
    node, trail = locate_root(data, root_spec)
    if node is None:
        raise RuntimeError("书签文件里找不到文件夹「%s」" % root_spec)
    cats, sites = flatten(node)
    state = {
        "ver": "%d-%d-%d" % (st.st_mtime_ns, st.st_size, len(sites)),
        "cats": cats,
        "sites": sites,
        "root": "/".join(trail),
        "path": bookmarks_path,
        "at": time.strftime("%H:%M:%S"),
        "mtime": st.st_mtime_ns,
    }
    with _state_lock:
        _state_cache["key"] = key
        _state_cache["state"] = state
    return state


# ---------------------------------------------------------------- 写回 HTML

def seed_payload(state):
    cats = json.dumps(state["cats"], ensure_ascii=False)
    lines = []
    for s in state["sites"]:
        lines.append(json.dumps(s, ensure_ascii=False, separators=(",", ":")))
    body = '{"cats":' + cats + ',\n"sites":[\n' + ",\n".join(lines) + "]}"
    return body.replace("</", "<\\/")


def patch_html(html_path, state):
    """把最新数据塞进 bookmarks.html 的内嵌 seed，供 file:// 直接打开时使用"""
    if not os.path.isfile(html_path):
        return False
    with io.open(html_path, "r", encoding="utf-8") as f:
        txt = f.read()
    m = re.search(r'(<script type="application/json" id="seed">)(.*?)(</script>)', txt, re.S)
    if not m:
        say("！bookmarks.html 里找不到 seed 数据块，跳过写入")
        return False
    new = txt[:m.start(2)] + "\n" + seed_payload(state) + "\n" + txt[m.end(2):]
    new = re.sub(r'(<html[^>]*?)\sdata-snap="[^"]*"', r"\1", new, count=1)
    new = new.replace("<html ", '<html data-snap="%s" ' % state["ver"], 1)
    if new == txt:
        return False
    tmp = html_path + ".tmp"
    with io.open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(new)
    os.replace(tmp, html_path)
    return True


# ---------------------------------------------------------------- 前沿日报

def list_digests(digest_dir):
    """列出日报 HTML。文件名就是日期（2026-11-29.html / 2026-W48.html）。"""
    out = {"dir": digest_dir, "ok": False, "latest": "", "items": []}
    if not digest_dir or not os.path.isdir(digest_dir):
        out["error"] = "没找到日报目录：%s" % digest_dir
        return out
    try:
        names = os.listdir(digest_dir)
    except OSError as e:
        out["error"] = "读不了日报目录：%s" % e
        return out

    items = []
    for name in names:
        stem, ext = os.path.splitext(name)
        if ext.lower() != ".html" or not DIGEST_NAME_RE.match(stem):
            continue
        fp = os.path.join(digest_dir, name)
        try:
            stt = os.stat(fp)
        except OSError:
            continue
        items.append({"d": stem, "size": stt.st_size,
                      "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(stt.st_mtime))})
    # 日报在前、周报在后，各自按名称倒序（2026-11-29 > 2026-11-28 > 2026-W48）
    for it in items:
        it["kind"] = "week" if "-W" in it["d"] else "day"
    days = sorted([x for x in items if x["kind"] == "day"], key=lambda x: x["d"], reverse=True)
    weeks = sorted([x for x in items if x["kind"] == "week"], key=lambda x: x["d"], reverse=True)
    out["items"] = days + weeks
    out["ok"] = True
    out["latest"] = (days or weeks or [{"d": ""}])[0]["d"]
    out["today"] = ""
    today = time.strftime("%Y-%m-%d")
    if any(x["d"] == today for x in days):
        out["today"] = today
    return out


def read_digest(digest_dir, name):
    """按日期名取一份日报的 HTML；名字不合法一律当不存在。"""
    if not DIGEST_NAME_RE.match(name or ""):
        return None
    fp = os.path.join(digest_dir, name + ".html")
    try:
        if not os.path.isfile(fp):
            return None
        with io.open(fp, "rb") as f:
            return f.read()
    except OSError:
        return None


# ---------------------------------------------------------------- HTTP 服务

def make_handler(html_path, bookmarks_path, root_spec, digest_dir=None):
    digest_dir = digest_dir or DEFAULT_DIGEST_DIR
    class Handler(BaseHTTPRequestHandler):
        server_version = "BookmarkSync/1.0"

        def log_message(self, fmt, *args):   # 安静点
            pass

        def _send(self, code, body=b"", ctype="text/plain; charset=utf-8"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
            self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            try:
                self.wfile.write(body)
            except Exception:
                pass

        def do_HEAD(self):
            self._send(200)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/state":
                try:
                    st = build_state(bookmarks_path, root_spec)
                    body = json.dumps({
                        "v": st["ver"],
                        "n": len(st["sites"]),
                        "cats": st["cats"],
                        "sites": st["sites"],
                        "root": st["root"],
                        "at": st["at"],
                    }, ensure_ascii=False).encode("utf-8")
                    self._send(200, body, "application/json; charset=utf-8")
                except Exception as e:      # noqa: BLE001
                    body = json.dumps({"error": str(e)}, ensure_ascii=False).encode("utf-8")
                    self._send(500, body, "application/json; charset=utf-8")
                return
            if path == "/api/digests":
                body = json.dumps(list_digests(digest_dir), ensure_ascii=False).encode("utf-8")
                self._send(200, body, "application/json; charset=utf-8")
                return
            if path.startswith("/digest/"):
                name = path[len("/digest/"):].split("?")[0].strip("/")
                body = read_digest(digest_dir, name)
                if body is None:
                    self._send(404, "没有这一期日报".encode("utf-8"))
                else:
                    self._send(200, body, "text/html; charset=utf-8")
                return
            if path in ("/", "/index.html", "/bookmarks.html"):
                try:
                    with io.open(html_path, "rb") as f:
                        body = f.read()
                    self._send(200, body, "text/html; charset=utf-8")
                except Exception as e:       # noqa: BLE001
                    self._send(500, str(e).encode("utf-8"))
                return
            if path == "/favicon.ico":
                self._send(204)
                return
            # 允许读取同目录下的静态文件（方便查看、也方便放图标）
            name = os.path.basename(path)
            if name and not name.startswith(".") and name != HTML_NAME:
                fp = os.path.join(os.path.dirname(os.path.abspath(html_path)), name)
                if os.path.isfile(fp) and os.path.abspath(fp).startswith(os.path.abspath(HERE)):
                    ext = os.path.splitext(name)[1].lower()
                    ctype = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                             ".js": "application/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
                             ".png": "image/png", ".jpg": "image/jpeg", ".svg": "image/svg+xml",
                             ".ico": "image/x-icon", ".txt": "text/plain; charset=utf-8"}.get(ext)
                    if ctype:
                        with io.open(fp, "rb") as f:
                            self._send(200, f.read(), ctype)
                        return
            self._send(404, b"404")

    return Handler


def pick_port(start):
    for p in range(start, start + 40):
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(("127.0.0.1", p))
            s.close()
            return p
        except OSError:
            s.close()
    raise RuntimeError("8731-8770 都被占用了")


_MUTEX_HANDLES = []     # 保持互斥体句柄存活，进程退出时系统自动释放


def acquire_single_instance(port):
    """用 Windows 命名互斥体保证「同时只有一份」。

    开机自启走两个入口（启动文件夹快捷方式 + 注册表 Run），两者几乎同时启动，
    没有互斥体就可能抢同一个端口、甚至出现两个监听者。抢不到的直接退出，不报错。
    """
    if os.name != "nt":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        name = "Local\\BookmarkSync_%d" % int(port)
        h = kernel32.CreateMutexW(None, True, name)
        if not h:
            return True
        if ctypes.get_last_error() == 183:      # ERROR_ALREADY_EXISTS
            return False
        _MUTEX_HANDLES.append(h)
        return True
    except Exception:                           # noqa: BLE001
        return True


def already_running(port):
    """重复双击时不要开第二个实例，否则网页地址（端口）变了，本地改动会接不上"""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/state" % port, timeout=1.2) as r:
            data = json.loads(r.read().decode("utf-8"))
        return isinstance(data.get("sites"), list)
    except Exception:                       # noqa: BLE001
        return False


# ---------------------------------------------------------------- 监视

def watch(bookmarks_path, html_path, root_spec, stop=None):
    try:
        last = os.stat(bookmarks_path).st_mtime_ns
    except OSError:
        last = None
    while not (stop and stop.is_set()):
        try:
            m = os.stat(bookmarks_path).st_mtime_ns
            if m != last:
                last = m
                st = build_state(bookmarks_path, root_spec)
                changed = patch_html(html_path, st)
                say("· %s  Chrome 有变动，已更新 %d 条%s" % (
                    time.strftime("%H:%M:%S"), len(st["sites"]), "" if changed else "（网页内容无变化）"))
        except Exception as e:              # noqa: BLE001
            say("· 读取书签失败，稍后重试：%s" % e)
            time.sleep(1.0)
        time.sleep(0.6)


# ---------------------------------------------------------------- 入口

def main(argv=None):
    ap = argparse.ArgumentParser(description="Chrome 书签单向同步到书签网页")
    ap.add_argument("--bookmarks", help="Bookmarks 文件路径（默认自动查找）")
    ap.add_argument("--root", default=DEFAULT_ROOT, help="要同步的文件夹，默认 工作")
    ap.add_argument("--html", default=os.path.join(HERE, HTML_NAME), help="书签网页路径")
    ap.add_argument("--digest-dir", default=DEFAULT_DIGEST_DIR,
                    help="前沿日报目录（工作台 data\\frontier）")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--once", action="store_true", help="只更新 html 后退出")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--no-serve", action="store_true", help="不开服务，只监视并更新 html")
    ap.add_argument("--log", help="把运行记录写到这个文件（后台静默运行时用）")
    args = ap.parse_args(argv)

    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if args.log:
        lp = args.log if os.path.isabs(args.log) else os.path.join(HERE, args.log)
        try:
            lf = io.open(lp, "a", encoding="utf-8", buffering=1)
            lf.write("\n=== %s 启动 ===\n" % time.strftime("%Y-%m-%d %H:%M:%S"))
            sys.stdout = lf
            sys.stderr = lf
        except Exception:                   # noqa: BLE001
            pass

    pidfile = os.path.join(HERE, "sync.pid")

    def write_pid(port):
        # 只给正式端口记录进程号，免得调试实例把它覆盖掉，害"停止"脚本杀错进程
        if port != DEFAULT_PORT:
            return
        try:
            with io.open(pidfile, "w", encoding="utf-8") as f:
                f.write("%d,%d\n" % (os.getpid(), port))
        except Exception:                   # noqa: BLE001
            pass

    def drop_pid():
        try:
            if port_used[0] != DEFAULT_PORT:
                return
            if os.path.isfile(pidfile):
                os.remove(pidfile)
        except Exception:                   # noqa: BLE001
            pass

    port_used = [None]

    # 先占坑：占不到说明已经有一份在跑（两处自启动同时触发时就是这种情况）
    if not args.once and not args.no_serve and not acquire_single_instance(args.port):
        say("同步服务已经在运行了，不重复开：http://127.0.0.1:%d/" % args.port)
        if not args.no_open:
            webbrowser.open("http://127.0.0.1:%d/" % args.port)
        return 0

    bk = args.bookmarks or find_bookmarks_file()
    if not bk or not os.path.isfile(bk):
        say("没找到 Chrome 的 Bookmarks 文件。")
        say("请确认 Chrome 至少启动过一次，或用 --bookmarks 手动指定路径。")
        return 2

    try:
        st = build_state(bk, args.root)
    except Exception as e:                  # noqa: BLE001
        say("解析书签失败：%s" % e)
        return 3

    say("书签文件：%s" % bk)
    say("同步范围：%s　%d 条 · %d 类" % (st["root"], len(st["sites"]), len(st["cats"])))
    patch_html(args.html, st)

    if args.once:
        say("已写入 %s" % args.html)
        return 0

    th = threading.Thread(target=watch, args=(bk, args.html, args.root), daemon=True)
    th.start()

    if args.no_serve:
        say("只监视模式，Ctrl+C 退出。")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return 0

    if already_running(args.port):
        url = "http://127.0.0.1:%d/" % args.port
        say("同步服务已经在运行了，不重复开：%s" % url)
        if not args.no_open:
            webbrowser.open(url)
        return 0

    # 固定用 8731：换端口会让书签里存的地址失效，比"起不来"更难排查
    port = args.port
    url = "http://127.0.0.1:%d/" % port
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), make_handler(args.html, bk, args.root, args.digest_dir))
    except OSError as e:                      # noqa: BLE001
        say("端口 %d 被别的程序占用了：%s" % (port, e))
        say("关掉占用它的程序再试，或临时换个端口：--port 8800")
        return 4
    srv.daemon_threads = True
    port_used[0] = port
    write_pid(port)
    say("")
    say("网页地址：%s" % url)
    say("Chrome 里改书签 -> 网页 2 秒内自动跟着变；网页上的改动只留在网页，不回写 Chrome。")
    say("关掉这个窗口就停止同步。")
    say("")

    if not args.no_open:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()

    try:
        srv.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        drop_pid()
    return 0


if __name__ == "__main__":
    sys.exit(main())
