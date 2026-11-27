"""합금 설계 실험실 웹사이트 서버 (파이썬 표준 라이브러리만 사용).

  python server.py                         → http://127.0.0.1:8000 (이 컴퓨터에서만)
  python server.py --host 0.0.0.0 --port 8000 --secure-cookies   (배포: HTTPS 리버스 프록시 뒤에서)

기능
- site/ 폴더의 화면(빌드 결과)을 보여 줌. 강도 예측·AI 설계는 브라우저가 직접 계산
- 회원가입·로그인·로그아웃 (비밀번호 PBKDF2-SHA256 해시, 세션 쿠키 HttpOnly·SameSite=Lax)
- 내 설계 저장·목록·삭제 (SQLite, data/site.db)
- 새 조성 CALPHAD 상평형 계산 (로그인 사용자만, 동시에 1건)

보안 메모: 공개 인터넷에 올릴 때는 반드시 HTTPS(예: Caddy, nginx) 뒤에 두고 --secure-cookies를 켜세요.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import sys
import threading
import time
import traceback
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
SITE = ROOT / "site"
DB_PATH = ROOT / "data" / "site.db"
STAGE3 = ROOT.parent / "합금설계_3단계"

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8")

PBKDF2_ITER = 240_000
SESSION_DAYS = 14
MAX_BODY = 64 * 1024
MAX_DESIGNS = 300
USERNAME_RE = re.compile(r"^[A-Za-z0-9_가-힣]{3,20}$")
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".json": "application/json; charset=utf-8", ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                                "font-src 'self' https://cdn.jsdelivr.net data:; img-src 'self' data:; connect-src 'self'; "
                                "object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"),
}
OPTS = {"secure": False}


# ---------------------------------------------------------------------------
# 데이터베이스
# ---------------------------------------------------------------------------
_local = threading.local()


def db() -> sqlite3.Connection:
    if getattr(_local, "con", None) is None:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(DB_PATH, timeout=10)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA foreign_keys = ON")
        con.execute("PRAGMA journal_mode = WAL")
        _local.con = con
    return _local.con


def init_db():
    con = db()
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users (
      id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL COLLATE NOCASE, nickname TEXT NOT NULL,
      pw_salt BLOB NOT NULL, pw_hash BLOB NOT NULL, created REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS sessions (
      token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, expires REAL NOT NULL);
    CREATE TABLE IF NOT EXISTS designs (
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
      name TEXT NOT NULL, data TEXT NOT NULL, created REAL NOT NULL);
    CREATE INDEX IF NOT EXISTS designs_user ON designs(user_id, created DESC);
    """)
    con.execute("DELETE FROM sessions WHERE expires < ?", (time.time(),))
    con.commit()


def hash_pw(password: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PBKDF2_ITER)


def token_hash(tok: str) -> str:
    return hashlib.sha256(tok.encode()).hexdigest()


# ---------------------------------------------------------------------------
# 로그인 시도 제한 (IP와 아이디별 15분에 8번 실패까지)
# ---------------------------------------------------------------------------
_fails: dict[str, deque] = defaultdict(deque)
_fail_lock = threading.Lock()
FAIL_WINDOW, FAIL_MAX = 15 * 60, 8


def too_many(*keys: str) -> bool:
    now = time.time()
    with _fail_lock:
        for k in keys:
            q = _fails[k]
            while q and now - q[0] > FAIL_WINDOW:
                q.popleft()
            if len(q) >= FAIL_MAX:
                return True
    return False


def record_fail(*keys: str):
    with _fail_lock:
        for k in keys:
            _fails[k].append(time.time())


# ---------------------------------------------------------------------------
# 상평형 (무거운 계산: 로그인 사용자만, 동시에 1건)
# ---------------------------------------------------------------------------
_phase_sem = threading.Semaphore(1)
_phase_mod = None


def phase_module():
    global _phase_mod
    if _phase_mod is None:
        sys.path.insert(0, str(STAGE3))
        sys.path.insert(0, str(STAGE3.parent / "합금설계_2단계"))
        import app as stage3_app  # 3단계 app.py의 phase() 재사용
        _phase_mod = stage3_app
    return _phase_mod


class ApiError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status = status


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    server_version = "AlloyLab"
    sys_version = ""

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.client_ip()} {fmt % args}\n")

    def client_ip(self) -> str:
        if OPTS.get("trust_proxy"):
            fwd = self.headers.get("X-Forwarded-For", "")
            if fwd:
                return fwd.split(",")[0].strip()
        return self.client_address[0]

    # ---- 응답
    def send(self, status: int, body: bytes, ctype: str, extra: dict | None = None, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in SECURITY_HEADERS.items():
            self.send_header(k, v)
        if OPTS["secure"]:
            self.send_header("Strict-Transport-Security", "max-age=31536000")
        for k, v in (extra or {}).items():
            if isinstance(v, list):
                for vv in v:
                    self.send_header(k, vv)
            else:
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status: int, obj, extra: dict | None = None):
        self.send(status, json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                  "application/json; charset=utf-8", extra)

    # ---- 세션
    def cookie(self, name: str) -> str | None:
        for part in self.headers.get("Cookie", "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == name:
                return v
        return None

    def current_user(self):
        tok = self.cookie("sid")
        if not tok or len(tok) > 100:
            return None
        row = db().execute("SELECT u.id, u.username, u.nickname FROM sessions s JOIN users u ON u.id = s.user_id "
                           "WHERE s.token_hash = ? AND s.expires > ?", (token_hash(tok), time.time())).fetchone()
        return dict(row) if row else None

    def session_cookie(self, tok: str, max_age: int) -> str:
        c = f"sid={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"
        return c + "; Secure" if OPTS["secure"] else c

    def new_session(self, user_id: int) -> str:
        tok = secrets.token_urlsafe(32)
        db().execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash(tok), user_id, time.time() + SESSION_DAYS * 86400))
        db().commit()
        return self.session_cookie(tok, SESSION_DAYS * 86400)

    # ---- 요청 본문과 출처 확인
    def body(self) -> dict:
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            raise ApiError(415, "JSON 요청만 받습니다.")
        n = int(self.headers.get("Content-Length") or 0)
        if n > MAX_BODY:
            raise ApiError(413, "요청이 너무 큽니다.")
        try:
            data = json.loads(self.rfile.read(n) or b"{}")
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise ApiError(400, "요청 형식이 잘못되었습니다.")
        if not isinstance(data, dict):
            raise ApiError(400, "요청 형식이 잘못되었습니다.")
        return data

    def check_origin(self):
        """다른 사이트에서 몰래 보내는 요청(CSRF) 막기: Origin이 있으면 같은 호스트여야 함."""
        origin = self.headers.get("Origin")
        if origin and origin != "null":
            host = self.headers.get("X-Forwarded-Host") if OPTS.get("trust_proxy") else None
            host = host or self.headers.get("Host", "")
            if urlsplit(origin).netloc != host:
                raise ApiError(403, "다른 사이트에서 온 요청은 받지 않습니다.")

    # ---- 라우팅
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if path == "/api/me":
                return self.json(200, {"user": self.current_user()})
            if path == "/api/designs":
                return self.api_designs_list()
            if path.startswith("/api/"):
                raise ApiError(404, "없는 주소입니다.")
            return self.static(path)
        except ApiError as e:
            self.json(e.status, {"error": str(e)})

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            self.check_origin()
            routes = {"/api/signup": self.api_signup, "/api/login": self.api_login, "/api/logout": self.api_logout,
                      "/api/designs": self.api_designs_add, "/api/phase": self.api_phase}
            if path not in routes:
                raise ApiError(404, "없는 주소입니다.")
            routes[path]()
        except ApiError as e:
            self.json(e.status, {"error": str(e)})
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            self.json(500, {"error": "서버 오류가 났습니다."})

    def do_DELETE(self):
        path = urlsplit(self.path).path
        try:
            self.check_origin()
            m = re.fullmatch(r"/api/designs/(\d{1,12})", path)
            if not m:
                raise ApiError(404, "없는 주소입니다.")
            user = self.require_user()
            cur = db().execute("DELETE FROM designs WHERE id = ? AND user_id = ?", (int(m.group(1)), user["id"]))
            db().commit()
            if not cur.rowcount:
                raise ApiError(404, "설계를 찾을 수 없습니다.")
            self.json(200, {"ok": True})
        except ApiError as e:
            self.json(e.status, {"error": str(e)})

    # ---- 정적 파일 (site/ 안의 파일만)
    def static(self, path: str):
        if path in ("", "/"):
            path = "/index.html"
        target = (SITE / path.lstrip("/")).resolve()
        if SITE.resolve() not in target.parents or not target.is_file() or target.suffix not in CONTENT_TYPES:
            raise ApiError(404, "없는 페이지입니다.")
        cache = "no-cache" if target.suffix == ".html" else "public, max-age=3600"
        self.send(200, target.read_bytes(), CONTENT_TYPES[target.suffix], cache=cache)

    # ---- 계정
    def require_user(self):
        user = self.current_user()
        if not user:
            raise ApiError(401, "로그인이 필요합니다.")
        return user

    def api_signup(self):
        d = self.body()
        username, password = str(d.get("username", "")).strip(), str(d.get("password", ""))
        nickname = str(d.get("nickname", "")).strip()[:20] or username
        if not USERNAME_RE.fullmatch(username):
            raise ApiError(400, "아이디는 영문·숫자·한글·밑줄(_)로 3~20자여야 합니다.")
        if not (8 <= len(password) <= 128):
            raise ApiError(400, "비밀번호는 8자 이상이어야 합니다.")
        if password.lower() == username.lower() or len(set(password)) < 4:
            raise ApiError(400, "아이디와 다르고 너무 단순하지 않은 비밀번호를 써 주세요.")
        if too_many("signup:" + self.client_ip()):
            raise ApiError(429, "가입 시도가 너무 많습니다. 잠시 뒤에 다시 해 주세요.")
        record_fail("signup:" + self.client_ip())   # 가입도 IP당 15분에 8번까지
        salt = secrets.token_bytes(16)
        try:
            cur = db().execute("INSERT INTO users (username, nickname, pw_salt, pw_hash, created) VALUES (?, ?, ?, ?, ?)",
                               (username, nickname, salt, hash_pw(password, salt), time.time()))
            db().commit()
        except sqlite3.IntegrityError:
            raise ApiError(409, "이미 있는 아이디입니다.")
        uid = cur.lastrowid
        self.json(200, {"user": {"id": uid, "username": username, "nickname": nickname}}, {"Set-Cookie": self.new_session(uid)})

    def api_login(self):
        d = self.body()
        username, password = str(d.get("username", "")).strip(), str(d.get("password", ""))
        keys = ("ip:" + self.client_ip(), "user:" + username.lower())
        if too_many(*keys):
            raise ApiError(429, "로그인 실패가 너무 많습니다. 15분 뒤에 다시 해 주세요.")
        row = db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone() if username else None
        # 아이디가 없어도 같은 시간이 걸리게 해서 아이디 존재 여부가 드러나지 않게 함
        salt = row["pw_salt"] if row else b"\0" * 16
        ok = hmac.compare_digest(hash_pw(password[:128], salt), row["pw_hash"] if row else b"\0" * 32)
        if not (row and ok):
            record_fail(*keys)
            raise ApiError(401, "아이디나 비밀번호가 맞지 않습니다.")
        self.json(200, {"user": {"id": row["id"], "username": row["username"], "nickname": row["nickname"]}},
                  {"Set-Cookie": self.new_session(row["id"])})

    def api_logout(self):
        tok = self.cookie("sid")
        if tok:
            db().execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(tok),))
            db().commit()
        self.json(200, {"ok": True}, {"Set-Cookie": self.session_cookie("", 0)})

    # ---- 내 설계
    def api_designs_list(self):
        user = self.require_user()
        rows = db().execute("SELECT id, name, data, created FROM designs WHERE user_id = ? ORDER BY created DESC LIMIT ?",
                            (user["id"], MAX_DESIGNS)).fetchall()
        self.json(200, {"designs": [{"id": r["id"], "name": r["name"], "data": json.loads(r["data"]),
                                     "created": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(r["created"]))} for r in rows]})

    def api_designs_add(self):
        user = self.require_user()
        d = self.body()
        name = str(d.get("name", "")).strip()[:40]
        data = d.get("data")
        if not name or not isinstance(data, dict):
            raise ApiError(400, "이름과 설계 내용이 필요합니다.")
        clean = self.clean_design(data)
        n = db().execute("SELECT COUNT(*) FROM designs WHERE user_id = ?", (user["id"],)).fetchone()[0]
        if n >= MAX_DESIGNS:
            raise ApiError(400, f"설계는 {MAX_DESIGNS}개까지 저장할 수 있습니다. 오래된 것을 지워 주세요.")
        cur = db().execute("INSERT INTO designs (user_id, name, data, created) VALUES (?, ?, ?, ?)",
                           (user["id"], name, json.dumps(clean, ensure_ascii=False), time.time()))
        db().commit()
        self.json(200, {"id": cur.lastrowid})

    @staticmethod
    def clean_design(data: dict) -> dict:
        """저장 내용은 숫자 필드만 골라 담는다(임의 데이터·스크립트 저장 방지)."""
        num = lambda v: float(v) if isinstance(v, (int, float)) and abs(v) < 1e6 else 0.0
        comp = {k: num(v) for k, v in (data.get("comp") or {}).items() if isinstance(k, str) and re.fullmatch(r"[A-Z][a-z]?", k)}
        proc = {k: num((data.get("proc") or {}).get(k)) for k in ("cooling", "aust_T", "temper_T", "temper_h", "size_mm")}
        pred = {k: num((data.get("pred") or {}).get(k)) for k in ("YS", "UTS", "elong")}
        text = str(data.get("process_text", ""))[:200]
        return {"comp": comp, "proc": proc, "pred": pred, "cost": num(data.get("cost")), "process_text": text}

    # ---- 상평형
    def api_phase(self):
        self.require_user()
        body = self.body()
        if not _phase_sem.acquire(timeout=1):
            raise ApiError(429, "다른 상평형 계산이 진행 중입니다. 잠시 뒤에 다시 눌러 주세요.")
        try:
            mod = phase_module()
            res = mod._nan_to_none(mod.phase(body))
        except ValueError as e:
            raise ApiError(400, str(e))
        finally:
            _phase_sem.release()
        self.json(200, res)


def main():
    ap = argparse.ArgumentParser(description="합금 설계 실험실 웹사이트 서버")
    ap.add_argument("--host", default="127.0.0.1", help="외부에 공개하려면 0.0.0.0 (HTTPS 프록시 뒤에서)")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--secure-cookies", action="store_true", help="HTTPS로 서비스할 때 켜기 (쿠키에 Secure, HSTS)")
    ap.add_argument("--trust-proxy", action="store_true", help="리버스 프록시의 X-Forwarded-For/Host를 믿음")
    args = ap.parse_args()
    OPTS["secure"], OPTS["trust_proxy"] = args.secure_cookies, args.trust_proxy
    if not (SITE / "index.html").exists():
        sys.exit("site/index.html이 없습니다. 먼저 `python ..\\합금설계_3단계\\build_html.py --site`로 화면을 만드세요.")
    init_db()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"합금 설계 실험실: http://{'127.0.0.1' if args.host in ('0.0.0.0', '') else args.host}:{args.port}/  (끝내려면 Ctrl+C)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
