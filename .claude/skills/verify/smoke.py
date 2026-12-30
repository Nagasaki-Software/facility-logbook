"""facility-logbook の自動確認。成功は終了コード 0、失敗は 1。

使い方: .venv\\Scripts\\python.exe .claude\\skills\\verify\\smoke.py
Git で管理しているファイルだけを一時フォルダへ写し、空いているポートで動かす。
本番の data・uploads・backup・output・config.json は、更新時刻と大きさを見るだけで開かない。
"""
import ctypes
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import sysconfig
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PROTECTED = ["data", "uploads", "backup", "output", "config.json"]
DAY = "2026-01-15"
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(("[OK] " if ok else "[NG] ") + name + ("" if ok else f"  … {str(detail)[:600]}"), flush=True)


# ── 黒い画面（コンソール）に実際に出ている文字を読む ─────────────────

def read_console(pid):
    """別プロセスとして呼ばれ、pid の黒い画面の文字を UTF-8 で標準出力へ書く。"""
    from ctypes import wintypes as w

    class Info(ctypes.Structure):
        _fields_ = [("size", w._COORD), ("cursor", w._COORD), ("attr", w.WORD),
                    ("window", w.SMALL_RECT), ("max", w._COORD)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE]
    k.GetConsoleScreenBufferInfo.argtypes = [w.HANDLE, ctypes.POINTER(Info)]
    k.ReadConsoleOutputCharacterW.argtypes = [w.HANDLE, w.LPWSTR, w.DWORD, w._COORD, w.LPDWORD]
    k.FreeConsole()
    if not k.AttachConsole(pid):
        return 1
    h = k.CreateFileW("CONOUT$", 0xC0000000, 3, None, 3, 0, None)
    info = Info()
    if not k.GetConsoleScreenBufferInfo(h, ctypes.byref(info)):
        return 1
    lines = []
    for y in range(info.cursor.Y + 1):
        buf = ctypes.create_unicode_buffer(info.size.X + 1)
        n = w.DWORD()
        k.ReadConsoleOutputCharacterW(h, buf, info.size.X, w._COORD(0, y), ctypes.byref(n))
        lines.append(buf[:n.value].rstrip(" \0"))
    sys.stdout.buffer.write("\n".join(lines).encode("utf-8", "replace"))
    return 0


class Bat:
    """bat を新しい黒い画面で動かす（ダブルクリックと同じ文字コードの条件にする）。"""

    def __init__(self, folder, name):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PYTHON")}
        si = subprocess.STARTUPINFO()
        si.dwFlags, si.wShowWindow = subprocess.STARTF_USESHOWWINDOW, 0
        # 入出力を必ず新しい画面につなぐ（CON）。.\ が無いと、環境によっては今のフォルダの bat が見つからない
        self.proc = subprocess.Popen(f'cmd.exe /c "".\\{name}" <CON >CON 2>&1"', cwd=folder, env=env, startupinfo=si,
                                     creationflags=subprocess.CREATE_NEW_CONSOLE)

    def screen(self):
        r = subprocess.run([sys.executable, __file__, "--read-console", str(self.proc.pid)],
                           capture_output=True)
        return r.stdout.decode("utf-8")

    def wait_text(self, word, timeout=40):
        end, text = time.time() + timeout, ""
        while time.time() < end:
            text = self.screen() or text
            if word in text or self.proc.poll() is not None:
                break
            time.sleep(0.4)
        return text

    def close(self):
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True)
        self.proc.wait(10)


# ── 準備 ─────────────────────────────────────────────

def git(*args):
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, check=True).stdout.decode("utf-8")


def copy_app(dst):
    for rel in git("ls-files", "-z", "-co", "--exclude-standard").split("\0"):
        src = ROOT / rel
        if rel and src.is_file() and not rel.startswith(".claude/"):
            (dst / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst / rel)


def make_venv(folder):
    # 部品は入れ直さず、今の .venv のものを読むだけにする
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(folder / ".venv")], check=True)
    (folder / ".venv/Lib/site-packages/verify.pth").write_text(sysconfig.get_path("purelib"), encoding="utf-8")


def snapshot():
    """作業用コピー（worktree）で動かしたときも、本体フォルダの側まで見る。"""
    main = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).parent
    found = {}
    for base in {ROOT, main}:
        for name in PROTECTED:
            p = base / name
            for f in ([p] if p.is_file() else p.rglob("*") if p.is_dir() else []):
                if f.is_file():
                    st = f.stat()
                    found[str(f)] = (st.st_size, st.st_mtime_ns)
    return found


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def write_config(folder, port, flag="false"):
    (folder / "config.json").write_text(
        f'{{\n  "port": {port},\n  "checklist_test_mode": {flag}\n}}\n', encoding="utf-8")


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def __call__(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data, {"Content-Type": "application/json"}, method=method)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def json(self, method, path, body=None):
        status, raw = self(method, path, body)
        try:
            return status, json.loads(raw)
        except ValueError:
            return status, {}


# ── 確認 ─────────────────────────────────────────────

def check_work(c):
    for path in ("/", "/work/history", "/work/buttons"):
        s, raw = c("GET", path)
        check(f"画面 {path} が開く", s == 200 and "</html>" in raw.decode("utf-8"), s)
    check("運転記録: 日付なしは断る", c("POST", "/work/api/records", {"title": "x"})[0] == 400)

    s, rec = c.json("POST", "/work/api/records", {"title": "確認用①", "record_date": DAY})
    rid = rec.get("id")
    check("運転記録: 作成できる", s == 201 and rid, (s, rec))
    c("POST", f"/work/api/records/{rid}/entries", {"time_text": "08:30", "content": "点火～確認"})
    _, m = c.json("GET", "/work/api/manuals")
    manual = m["manuals"][0]
    _, steps = c.json("GET", "/work/api/manual_steps?manual=" + urllib.parse.quote(manual))
    s, _ = c.json("POST", f"/work/api/records/{rid}/manual_steps",
                  {"manual": manual, "step_key": steps["steps"][0]["key"], "time_text": "08:40"})
    _, e = c.json("GET", f"/work/api/records/{rid}/entries")
    got = [(x["time_text"], x["content"]) for x in e["entries"]]
    want = [("08:30", "点火～確認"), ("08:40", steps["steps"][0]["record_text"])]
    check("運転記録: 手入力と手順表の行が読み戻せる", s == 201 and got == want, (s, got))
    _, f = c.json("GET", "/work/api/search?q=" + urllib.parse.quote("点火～"))
    check("運転記録: 検索で見つかる", [r["id"] for r in f.get("records", [])] == [rid], f)

    import openpyxl
    s, raw = c("GET", f"/work/api/records/{rid}/export")
    cells = [str(v) for ws in openpyxl.load_workbook(io.BytesIO(raw)) for r in ws.values for v in r] if s == 200 else []
    check("運転記録: Excel に内容が入る", any("点火～確認" in v for v in cells), (s, cells))
    s, raw = c("GET", f"/work/api/records/{rid}/pdf")
    check("運転記録: PDF が作れる", s == 200 and raw.startswith(b"%PDF"), s)

    c("POST", f"/work/api/records/{rid}/finish")
    s, _ = c("POST", f"/work/api/records/{rid}/entries", {"content": "確定後"})
    s2, _ = c("DELETE", f"/work/api/records/{rid}")
    _, e = c.json("GET", f"/work/api/records/{rid}/entries")
    check("運転記録: 確定後は追加も削除も断る", (s, s2, len(e.get("entries", []))) == (403, 403, 2), (s, s2, e))


def check_inspection(c):
    key, api = "sample_boiler", "/check/api/inspections"
    for path in ("/check/", f"/check/history/{key}", f"/check/layout/{key}"):
        s, raw = c("GET", path)
        check(f"画面 {path} が開く", s == 200 and "</html>" in raw.decode("utf-8"), s)
    s, raw = c("GET", f"/check/layout/{key}/page/0.png")
    check("点検: 様式の画像が作れる", s == 200 and raw.startswith(b"\x89PNG"), s)
    body = {"equipment_key": key, "inspection_date": DAY, "inspector": "確認 太郎", "values": {
        "蒸気圧力": {"number": "0.5"}, "給水温度": {"number": "95"},
        "オイルメータ指示値": {"before": "100.1", "after": "112.4"}}}
    check("点検: 実在しない日付は断る", c("POST", api, {**body, "inspection_date": "2026-02-30"})[0] == 400)
    check("点検: 数値欄の文字は断る", c("POST", api, {**body, "values": {"蒸気圧力": {"number": "abc"}}})[0] == 400)
    check("点検: 無い設備は断る", c("POST", api, {**body, "equipment_key": "no_such"})[0] == 404)
    s, r = c.json("POST", api, body)
    iid = r.get("id")
    check("点検: 保存できる", s == 200 and iid, (s, r))
    _, d = c.json("GET", f"{api}/{iid}")
    items = {i["item_name"]: i for i in d.get("items", [])}
    judged = [items.get(n, {}).get("judgement") for n in ("蒸気圧力", "給水温度")]
    check("点検: 範囲内は OK、範囲外は NG と判定する", judged == ["OK", "NG"], judged)
    check("点検: 同じ日の2回目は断る", c("POST", api, body)[0] == 409)
    check("点検: 解除していない点検の上書きは断る", c("PUT", f"{api}/{iid}", body)[0] == 403)
    s, raw = c("GET", f"/check/detail/{iid}")
    check("点検: 詳細画面が開く", s == 200 and "確認 太郎" in raw.decode("utf-8"), s)

    import pypdf
    for name, path in (("1件", f"{api}/{iid}/pdf"), ("まとめ", f"{api}/bulk-pdf?key={key}")):
        s, raw = c("GET", path)
        pages = len(pypdf.PdfReader(io.BytesIO(raw)).pages) if s == 200 else 0
        check(f"点検: PDF（{name}）が作れて開ける", pages >= 1, s)
    s, raw = c("GET", f"{api}/usage-csv?key={key}")
    check("点検: 使用量CSVが Excel で化けない形で、使用量 12.3 が入る",
          raw.startswith(b"\xef\xbb\xbf") and ",12.3," in raw.decode("utf-8"), raw.decode("utf-8", "replace"))


def run(tmp):
    app = tmp / "記録帳 確認用"  # 日本語と空白の入った場所でも動くことを兼ねて見る
    app.mkdir()
    copy_app(app)

    for bat in sorted(app.glob("*.bat")):
        raw = bat.read_bytes()
        try:
            raw.decode("cp932")
            ok = raw.count(b"\n") == raw.count(b"\r\n")
        except UnicodeDecodeError:
            ok = False
        check(f"{bat.name} の文字コードと改行が正しい", ok, "Shift-JIS・CRLF で保存し直す")

    bat = Bat(app, "起動.bat")
    text = bat.wait_text("実行してください")
    bat.close()
    check("起動.bat: セットアップ前は案内を出す", "先に「初回セットアップ.bat」を実行してください" in text, text)

    make_venv(app)
    port = free_port()
    write_config(app, port, "False")
    bat = Bat(app, "起動.bat")
    text = bat.wait_text("もう一度この")
    bat.close()
    check("起動.bat: config.json の誤りを日本語で知らせる",
          "config.json の 3 行目が読めません" in text and "Traceback" not in text, text)

    write_config(app, port)
    server = Bat(app, "起動.bat")
    try:
        text = server.wait_text(f"127.0.0.1:{port}/")
        print("---- 起動.bat の画面 ----\n" + text.strip() + "\n-------------------------")
        version = next(l.split('"')[1] for l in (app / "run.py").read_text(encoding="utf-8").splitlines()
                       if l.startswith("APP_VERSION"))
        check("起動.bat: 日本語が化けず、版数が出る",
              "サーバを起動しています" in text and f"バージョン {version}" in text and "停止するには" in text, text)
        c = Client(port)
        for _ in range(40):
            try:
                c("GET", "/")
                break
            except OSError:
                time.sleep(0.5)
        check_work(c)
        check_inspection(c)

        second = Bat(app, "起動.bat")
        text = second.wait_text("もう一度この")
        second.close()
        check("起動.bat: 2重起動を断る", f"ポート {port} は既に使用中です" in text, text)
        check("2重起動を断ったあとも、元のサーバは動いている", c("GET", "/work/")[0] == 200)
    finally:
        server.close()

    names = [p.name.split("_")[0] for p in (app / "backup").glob("*.db")]
    check("起動時に両方の記録のバックアップができる", sorted(names) == ["check", "records"], names)
    log = (app / "data/audit_log.csv").read_bytes()
    check("編集ログが Excel で化けない形で残る",
          log.startswith(b"\xef\xbb\xbf") and "点検保存" in log.decode("utf-8-sig"), log[:200])

    new = tmp / "新しい版"
    new.mkdir()
    copy_app(new)
    r = subprocess.run([sys.executable, "-I", str(new / "migrate.py"), str(app)],
                       capture_output=True, stdin=subprocess.DEVNULL)
    same = all((new / "data" / n).is_file() and
               (new / "data" / n).read_bytes() == (app / "data" / n).read_bytes() for n in ("work.db", "check.db"))
    check("データ引き継ぎで記録が写る", r.returncode == 0 and same, r.stdout.decode("cp932", "replace"))


def main():
    before = snapshot()
    tmp = Path(tempfile.mkdtemp(prefix="facility-logbook-verify-"))
    try:
        run(tmp)
    except Exception as e:
        check("途中で止まらずに最後まで進む", False, repr(e))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)  # この確認が作った一時フォルダだけ
    if tmp.exists():
        print(f"[注意] 一時フォルダが残りました: {tmp}")
    check(f"本番のデータと設定（{len(before)} ファイル）が変わっていない", snapshot() == before,
          "本番のアプリを使用中なら、その操作による変化の可能性もある")
    print(f"\n{len(results)} 件中 {sum(results)} 件 OK")
    return 0 if all(results) else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["--read-console"]:
        sys.exit(read_console(int(sys.argv[2])))
    sys.exit(main())
