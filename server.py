#!/usr/bin/env python3
"""QNA / Hulkenstein multi-portal invoicing.
Store: Postgres when DATABASE_URL is set (TrueNAS), else private GitHub
repo JSON / local data.json (Render fallback). Login: portal chooser +
username/password, roles admin/user. Design system: unslop by @heydamir."""
import base64, hashlib, hmac, json, os, secrets, threading, time
import urllib.request, urllib.error, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PIN = os.environ.get("APP_PIN", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
DATA_REPO = os.environ.get("DATA_REPO", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")
ADMIN_USER = os.environ.get("ADMIN_USER", "admin")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
PORT = int(os.environ.get("PORT", "8000"))
SECRET = os.environ.get("SESSION_SECRET") or hashlib.sha256(
    ("portal-secret:" + (ADMIN_PASSWORD or PIN or DATABASE_URL or "dev")).encode()).hexdigest()
LOCK = threading.Lock()

PORTALS = {
 "qna": {"id": "qna", "name": "QNA Publication", "title": "QNA PUBLICATION",
   "address": "15 Dhakeshwari Road, Lalbag, Dhaka", "cell": "01787852989",
   "email": "QNAPUBLICATIONS@GMAIL.COM", "web": "WWW.HULKENSTEIN.COM/QNAPUBLICATION",
   "sign": "For QNA Publication", "firstMemo": 4832},
 "hulkenstein": {"id": "hulkenstein", "name": "Hulkenstein", "title": "HULKENSTEIN LIMITED",
   "address": "15 Dhakeshwari Road, Lalbag, Dhaka", "cell": "01787852989",
   "email": "QNAPUBLICATIONS@GMAIL.COM", "web": "WWW.HULKENSTEIN.COM",
   "sign": "For Hulkenstein Limited", "firstMemo": 1},
}
SEED = [
 {"memoNo":4829,"date":"2026-12-27","name":"OnnoRokom Web Service","cell":"","address":"","items":[
  {"code":"183","name":"HSC MCQ Math 2nd","qty":20,"rate":338},{"code":"184","name":"HSC MCQ Math 1st","qty":20,"rate":338},
  {"code":"188","name":"HSC MCQ Chemistry 2nd","qty":20,"rate":338},{"code":"191","name":"HSC MCQ Physics 2nd","qty":20,"rate":338},
  {"code":"195","name":"Book 195","qty":17,"rate":584.5},{"code":"254","name":"SSC Business","qty":9,"rate":649.5},
  {"code":"255","name":"HSC MCQ Physics","qty":20,"rate":338},{"code":"192","name":"Book 192","qty":14,"rate":584.5}]},
 {"memoNo":4830,"date":"2026-12-28","name":"OnnoRokom Web Service","cell":"","address":"","items":[
  {"code":"060","name":"Eng Math","qty":1,"rate":455},{"code":"435","name":"Bangla 2nd Paper","qty":239,"rate":221},
  {"code":"700","name":"SUST Highlight","qty":3,"rate":149},{"code":"176","name":"SSC MCQ Physics","qty":3,"rate":357},
  {"code":"177","name":"SSC MCQ H. Math","qty":1,"rate":357},{"code":"183","name":"HSC MCQ Biology 2","qty":2,"rate":338},
  {"code":"617","name":"HSC Biology Bundle","qty":4,"rate":676},{"code":"621","name":"SSC MCQ Bundle","qty":10,"rate":1787}]},
 {"memoNo":4831,"date":"2026-12-28","name":"Nupur Book Center","cell":"","address":"","items":[
  {"code":"","name":"Bangla 2nd Paper","qty":100,"rate":221}]}]

def load_catalog_seed():
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "catalog_seed.json"), encoding="utf-8") as f:
            rows = json.load(f)
    except Exception:
        return []
    out = []
    for r in rows:
        title = str(r.get("title", "")).strip()
        if not title: continue
        cover = float(r.get("coverPrice") or r.get("sellingPrice") or 0)
        out.append({"id": "rk-" + hashlib.sha1(title.encode()).hexdigest()[:12],
                    "code": "", "title": title, "author": str(r.get("author", "")),
                    "rate": cover, "coverPrice": cover,
                    "sellingPrice": float(r.get("sellingPrice") or cover),
                    "source": "Rokomari"})
    return out
CATALOG_SEED = load_catalog_seed()
def norm_title(t): return " ".join(str(t).lower().split())

# ---------- helpers ----------
ONES = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
TENS = ["","","twenty","thirty","forty","fifty","sixty","seventy","eighty","ninety"]
def words(n):
    n = int(n)
    if n < 20: return ONES[n]
    if n < 100: return TENS[n // 10] + ("" if n % 10 == 0 else " " + ONES[n % 10])
    if n < 1000: return ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + words(n % 100))
    for div, name in [(10**7, "crore"), (10**5, "lakh"), (1000, "thousand")]:
        if n >= div:
            return words(n // div) + " " + name + ("" if n % div == 0 else " " + words(n % div))
    return str(n)
def in_words(amount):
    taka = int(amount); paisa = round((amount - taka) * 100)
    s = words(taka).capitalize() + " taka"
    if paisa: s += " and " + words(paisa) + " paisa"
    return s + " only"
CUSTOMER_CATEGORIES = {"rokomari": "Rokomari", "nupur": "Nupur Book Center",
                       "others": "Others"}
def infer_category(name):
    n = str(name or "").strip().lower()
    if "onnorokom" in n or "rokomari" in n: return "rokomari"
    if "nupur" in n: return "nupur"
    return "others"
def clean_invoice(raw, portal, existing_id=None):
    items = []
    for it in raw.get("items", []):
        name = str(it.get("name", "")).strip(); code = str(it.get("code", "")).strip()
        if not name: continue
        raw_qty = it.get("qty")
        # Blank qty or qty 0 means 1 — the rate itself is the amount
        # (Apon: "rate tai amount dhor"). Only negative/non-numeric
        # qty is an error; float() raises on non-numeric.
        qty = 1.0 if raw_qty is None or str(raw_qty).strip() == "" else float(raw_qty)
        if qty == 0:
            qty = 1.0
        if qty < 0:
            raise ValueError("Quantity cannot be negative for " + name)
        rate = float(it.get("rate") or 0)
        disc = float(it.get("discount") or 0)
        if disc < 0 or disc > 100:
            raise ValueError("Discount must be between 0 and 100 percent")
        items.append({"code": code, "name": name, "qty": qty, "rate": rate,
                      "discount": disc,
                      "amount": round(qty * rate * (1 - disc / 100), 2)})
    if not items: raise ValueError("Add at least one book line" if portal=="qna" else "Add at least one item line")
    total_qty = sum(i["qty"] for i in items)
    total = round(sum(i["amount"] for i in items), 2)
    name = str(raw.get("name", "")).strip()
    category = str(raw.get("customerCategory") or raw.get("category") or "").strip().lower()
    if category not in CUSTOMER_CATEGORIES:
        category = infer_category(name)
    if portal == "qna":
        if category in ("rokomari", "nupur") and not name:
            name = CUSTOMER_CATEGORIES[category]
        if category == "others" and not name:
            raise ValueError("Type the customer name for Others")
    else:
        category = "others"
    image = ""
    if portal == "hulkenstein":
        image = str(raw.get("image") or "").strip()
        if image:
            import re as _re
            m = _re.match(r"^data:image/(jpeg|png|webp);base64,([A-Za-z0-9+/=]+)$", image)
            if not m:
                raise ValueError("Attached file must be an image (JPG, PNG or WebP)")
            if len(m.group(2)) * 3 // 4 > 1_500_000:
                raise ValueError("Image is too large — keep it under 1.5 MB")
    return {"id": existing_id or uuid.uuid4().hex[:12], "portal": portal,
            "memoNo": int(raw["memoNo"]), "date": str(raw["date"]),
            "name": name, "customerCategory": category,
            "cell": str(raw.get("cell", "")).strip(),
            "address": str(raw.get("address", "")).strip(), "items": items,
            "image": image,
            "totalQty": total_qty, "total": total, "inWords": in_words(total)}
def audit_entry(user, portal, action, memo_no="", customer="", total="", detail=""):
    import datetime
    return {"id": uuid.uuid4().hex[:12],
            "ts": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "user": user["username"] if user else "", "role": user["role"] if user else "",
            "portal": portal or "", "action": action, "memoNo": memo_no,
            "customer": customer or "", "total": total, "detail": detail or ""}
def hash_pw(pw):
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)
    return "pbkdf2$200000$" + base64.b64encode(salt).decode() + "$" + base64.b64encode(dk).decode()
def check_pw(pw, stored):
    try:
        _, iters, salt, dk = stored.split("$")
        got = hashlib.pbkdf2_hmac("sha256", pw.encode(), base64.b64decode(salt), int(iters))
        return hmac.compare_digest(got, base64.b64decode(dk))
    except Exception:
        return False
def make_session(user, portal):
    payload = base64.urlsafe_b64encode(json.dumps(
        {"u": user, "p": portal, "exp": int(time.time()) + 30 * 86400}).encode()).decode()
    sig = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
    return payload + "." + sig
def read_session(handler):
    for part in handler.headers.get("Cookie", "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == "portal" and "." in v:
                payload, sig = v.rsplit(".", 1)
                want = hmac.new(SECRET.encode(), payload.encode(), hashlib.sha256).hexdigest()
                if hmac.compare_digest(sig, want):
                    try:
                        d = json.loads(base64.urlsafe_b64decode(payload))
                        if d["exp"] > time.time(): return d
                    except Exception: pass
    return None
_fails = {}
def locked(key):
    rec = _fails.get(key)
    return bool(rec and rec[0] >= 5 and time.time() - rec[1] < 600)
def note_fail(key):
    n, _ = _fails.get(key, (0, 0)); _fails[key] = (n + 1, time.time())
def clear_fail(key): _fails.pop(key, None)

# ---------- JSON store (Render fallback) ----------
_cache = {"data": None, "sha": None, "at": 0}
def gh(method, path, body=None):
    req = urllib.request.Request("https://api.github.com" + path,
        data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={"Authorization": "Bearer " + GH_TOKEN, "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": "qna-invoice"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read() or b"{}")
def json_load(force=False):
    if _cache["data"] is not None and not force and time.time() - _cache["at"] < 20:
        return _cache["data"]
    if GH_TOKEN and DATA_REPO:
        try:
            _, d = gh("GET", f"/repos/{DATA_REPO}/contents/invoices.json")
            data = json.loads(base64.b64decode(d["content"]).decode())
            _cache.update(data=data, sha=d["sha"], at=time.time()); return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _cache.update(data={"invoices": []}, sha=None, at=time.time()); return _cache["data"]
            raise
    try:
        with open(os.path.join(os.path.dirname(__file__), "data.json")) as f: data = json.load(f)
    except Exception: data = {"invoices": []}
    _cache.update(data=data, sha=None, at=time.time()); return data
def json_save(data):
    if GH_TOKEN and DATA_REPO:
        body = {"message": "invoice update",
                "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=1).encode()).decode()}
        if _cache["sha"]: body["sha"] = _cache["sha"]
        _, d = gh("PUT", f"/repos/{DATA_REPO}/contents/invoices.json", body)
        _cache.update(data=data, sha=d["content"]["sha"], at=time.time())
    else:
        with open(os.path.join(os.path.dirname(__file__), "data.json"), "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        _cache.update(data=data, at=time.time())
def migrate_json(data):
    data.setdefault("portals", json.loads(json.dumps(PORTALS)))
    data.setdefault("users", [])
    data.setdefault("catalog", [])
    data.setdefault("audit", [])
    for inv in data.get("invoices", []):
        inv.setdefault("portal", "qna")
        if inv.get("customerCategory") not in CUSTOMER_CATEGORIES:
            inv["customerCategory"] = infer_category(inv.get("name", ""))
    return data
class JsonStore:
    kind = "json"
    def init(self):
        with LOCK:
            data = migrate_json(json_load(force=True))
            changed = self._bootstrap(data)
            have = {norm_title(c.get("title", "")) for c in data["catalog"]}
            for entry in CATALOG_SEED:
                if norm_title(entry["title"]) not in have:
                    data["catalog"].append(dict(entry)); changed = True
            if changed: json_save(data)
    def _bootstrap(self, data):
        if data["users"]: return False
        pw = ADMIN_PASSWORD or PIN
        if not pw: return False
        data["users"].append({"username": ADMIN_USER, "pw": hash_pw(pw), "role": "admin",
                              "portals": list(PORTALS), "active": True})
        return True
    def _mutate(self, fn):
        with LOCK:
            for attempt in range(4):
                data = migrate_json(json.loads(json.dumps(json_load(force=attempt > 0))))
                result = fn(data)
                try: json_save(data); return result
                except urllib.error.HTTPError as e:
                    if e.code in (409, 422) and attempt < 3: continue
                    raise
    def portals(self): return migrate_json(json_load())["portals"]
    def set_portal(self, pid, fields):
        def fn(data):
            data["portals"][pid].update(fields); return data["portals"][pid]
        return self._mutate(fn)
    def get_user(self, username):
        for u in migrate_json(json_load())["users"]:
            if u["username"] == username: return u
        return None
    def list_users(self):
        return [{k: u[k] for k in ("username", "role", "portals", "active")}
                for u in migrate_json(json_load())["users"]]
    def upsert_user(self, user):
        def fn(data):
            for i, u in enumerate(data["users"]):
                if u["username"] == user["username"]:
                    data["users"][i] = {**u, **user}; return True
            data["users"].append(user); return True
        return self._mutate(fn)
    def delete_user(self, username):
        def fn(data):
            before = len(data["users"])
            data["users"] = [u for u in data["users"] if u["username"] != username]
            if len(data["users"]) == before: raise KeyError("user not found")
            return {"deleted": username}
        return self._mutate(fn)
    def invoices(self, portal):
        return [i for i in migrate_json(json_load())["invoices"] if i["portal"] == portal]
    def add_invoice(self, inv):
        def fn(data):
            if any(i["portal"] == inv["portal"] and i["memoNo"] == inv["memoNo"] for i in data["invoices"]):
                raise ValueError(f"Memo {inv['memoNo']} already exists in this portal")
            data["invoices"].append(inv); return inv
        return self._mutate(fn)
    def update_invoice(self, inv):
        def fn(data):
            if any(i["portal"] == inv["portal"] and i["memoNo"] == inv["memoNo"] and i["id"] != inv["id"]
                   for i in data["invoices"]):
                raise ValueError(f"Memo {inv['memoNo']} already exists in this portal")
            for idx, old in enumerate(data["invoices"]):
                if old["id"] == inv["id"] and old["portal"] == inv["portal"]:
                    data["invoices"][idx] = inv; return inv
            raise KeyError("invoice not found")
        return self._mutate(fn)
    def delete_invoice(self, portal, iid):
        def fn(data):
            before = len(data["invoices"])
            data["invoices"] = [i for i in data["invoices"]
                                if not (i["id"] == iid and i["portal"] == portal)]
            if len(data["invoices"]) == before: raise KeyError("invoice not found")
            return {"deleted": iid}
        return self._mutate(fn)
    def catalog(self):
        return sorted(migrate_json(json_load())["catalog"],
                      key=lambda c: c.get("title", ""))
    def upsert_catalog(self, entry):
        def fn(data):
            for i, c in enumerate(data["catalog"]):
                if c.get("id") == entry["id"]:
                    data["catalog"][i] = {**c, **entry}; return data["catalog"][i]
            if any(norm_title(c.get("title", "")) == norm_title(entry["title"])
                   for c in data["catalog"]):
                raise ValueError("A book with this exact name already exists")
            data["catalog"].append(entry); return entry
        return self._mutate(fn)
    def add_audit(self, entry):
        def fn(data):
            data.setdefault("audit", []).append(entry)
            data["audit"] = data["audit"][-2000:]
            return entry
        return self._mutate(fn)
    def audit(self):
        return list(reversed(migrate_json(json_load()).get("audit", [])))
    def bulk_catalog(self, updates=None, percent=None):
        def fn(data):
            n = 0
            if percent is not None:
                for c in data["catalog"]:
                    cover = float(c.get("coverPrice") or c.get("rate") or 0)
                    c["rate"] = round(cover * percent / 100, 2); n += 1
            for u in updates or []:
                for c in data["catalog"]:
                    if c.get("id") == u["id"]:
                        c["code"] = u["code"]; c["rate"] = u["rate"]; n += 1
            return {"updated": n}
        return self._mutate(fn)
    def delete_catalog(self, cid):
        def fn(data):
            before = len(data["catalog"])
            data["catalog"] = [c for c in data["catalog"] if c.get("id") != cid]
            if len(data["catalog"]) == before: raise KeyError("book not found")
            return {"deleted": cid}
        return self._mutate(fn)

# ---------- Postgres store ----------
class PgStore:
    kind = "postgres"
    def __init__(self, url):
        import psycopg
        self.psycopg = psycopg; self.url = url
    def conn(self):
        return self.psycopg.connect(self.url, autocommit=True)
    def init(self):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""CREATE TABLE IF NOT EXISTS portals(
              id TEXT PRIMARY KEY, name TEXT, title TEXT, address TEXT, cell TEXT,
              email TEXT, web TEXT, sign TEXT, first_memo INTEGER)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS app_users(
              id SERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL, pw TEXT NOT NULL,
              role TEXT NOT NULL DEFAULT 'user', portals TEXT[] NOT NULL DEFAULT '{}',
              active BOOLEAN NOT NULL DEFAULT TRUE)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS portal_invoices(
              id TEXT PRIMARY KEY, portal_id TEXT NOT NULL REFERENCES portals(id),
              memo_no INTEGER NOT NULL, date DATE NOT NULL, name TEXT, cell TEXT, address TEXT,
              total_qty NUMERIC, total NUMERIC, UNIQUE(portal_id, memo_no))""")
            cur.execute("""CREATE TABLE IF NOT EXISTS portal_invoice_items(
              id SERIAL PRIMARY KEY, invoice_id TEXT NOT NULL
                REFERENCES portal_invoices(id) ON DELETE CASCADE,
              code TEXT, name TEXT, qty NUMERIC, rate NUMERIC, amount NUMERIC,
              discount NUMERIC NOT NULL DEFAULT 0)""")
            cur.execute("""ALTER TABLE portal_invoice_items
              ADD COLUMN IF NOT EXISTS discount NUMERIC NOT NULL DEFAULT 0""")
            cur.execute("ALTER TABLE portal_invoices ADD COLUMN IF NOT EXISTS created_by TEXT DEFAULT ''")
            cur.execute("ALTER TABLE portal_invoices ADD COLUMN IF NOT EXISTS updated_by TEXT DEFAULT ''")
            cur.execute("ALTER TABLE portal_invoices ADD COLUMN IF NOT EXISTS customer_category TEXT DEFAULT 'others'")
            cur.execute("ALTER TABLE portal_invoices ADD COLUMN IF NOT EXISTS image TEXT DEFAULT ''")
            cur.execute("""UPDATE portal_invoices SET customer_category='rokomari'
              WHERE portal_id='qna' AND (lower(name) LIKE '%onnorokom%' OR lower(name) LIKE '%rokomari%')""")
            cur.execute("""UPDATE portal_invoices SET customer_category='nupur'
              WHERE portal_id='qna' AND lower(name) LIKE '%nupur%'""")
            cur.execute("""CREATE TABLE IF NOT EXISTS audit_log(
              id TEXT PRIMARY KEY, ts TIMESTAMPTZ NOT NULL DEFAULT now(),
              username TEXT, role TEXT, portal TEXT, action TEXT, memo_no TEXT,
              customer TEXT, total TEXT, detail TEXT)""")
            cur.execute("""CREATE TABLE IF NOT EXISTS book_catalog(
              id TEXT PRIMARY KEY, code TEXT DEFAULT '', title TEXT UNIQUE NOT NULL,
              author TEXT DEFAULT '', rate NUMERIC NOT NULL DEFAULT 0,
              cover_price NUMERIC, selling_price NUMERIC, source TEXT DEFAULT '')""")
            for entry in CATALOG_SEED:
                cur.execute("""INSERT INTO book_catalog
                  (id,code,title,author,rate,cover_price,selling_price,source)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (title) DO NOTHING""",
                  (entry["id"], entry["code"], entry["title"], entry["author"],
                   entry["rate"], entry["coverPrice"], entry["sellingPrice"],
                   entry["source"]))
            for p in PORTALS.values():
                cur.execute("""INSERT INTO portals VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                  ON CONFLICT (id) DO NOTHING""",
                  (p["id"], p["name"], p["title"], p["address"], p["cell"], p["email"],
                   p["web"], p["sign"], p["firstMemo"]))
            cur.execute("SELECT count(*) FROM app_users")
            if cur.fetchone()[0] == 0 and (ADMIN_PASSWORD or PIN):
                cur.execute("INSERT INTO app_users(username,pw,role,portals) VALUES (%s,%s,'admin',%s)",
                            (ADMIN_USER, hash_pw(ADMIN_PASSWORD or PIN), list(PORTALS)))
            cur.execute("SELECT count(*) FROM portal_invoices WHERE portal_id='qna'")
            if cur.fetchone()[0] == 0:
                imported = self._import_legacy(cur)
                if not imported:
                    for raw in SEED:
                        self._insert(cur, clean_invoice(raw, "qna", existing_id=f"seed{raw['memoNo']}"))
    def _import_legacy(self, cur):
        """Import Apon's hand-made invoices/invoice_items tables into QNA portal."""
        cur.execute("""SELECT count(*) FROM information_schema.tables
                       WHERE table_schema='public' AND table_name='invoices'""")
        if cur.fetchone()[0] == 0: return False
        cur.execute("SELECT memo_no, date, name, cell, address FROM invoices ORDER BY memo_no")
        rows = cur.fetchall()
        if not rows: return False
        for memo_no, date, name, cell, address in rows:
            cur.execute("""SELECT sl_no, particular, quantity, rate FROM invoice_items
                           WHERE memo_no=%s ORDER BY id""", (memo_no,))
            items = [{"code": r[0] or "", "name": r[1], "qty": float(r[2]), "rate": float(r[3])}
                     for r in cur.fetchall()]
            inv = clean_invoice({"memoNo": memo_no, "date": str(date), "name": name or "",
                                 "cell": cell or "", "address": address or "", "items": items},
                                "qna", existing_id=f"seed{memo_no}")
            self._insert(cur, inv)
        return True
    def _insert(self, cur, inv):
        cur.execute("""INSERT INTO portal_invoices(id,portal_id,memo_no,date,name,cell,address,total_qty,total,created_by,updated_by,customer_category,image)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (inv["id"], inv["portal"], inv["memoNo"], inv["date"], inv["name"],
                     inv["cell"], inv["address"], inv["totalQty"], inv["total"],
                     inv.get("createdBy", ""), inv.get("updatedBy", ""),
                     inv.get("customerCategory", "others"), inv.get("image", "")))
        for it in inv["items"]:
            cur.execute("""INSERT INTO portal_invoice_items(invoice_id,code,name,qty,rate,amount,discount)
                           VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                        (inv["id"], it["code"], it["name"], it["qty"], it["rate"], it["amount"],
                         it.get("discount", 0)))
    def portals(self):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("SELECT id,name,title,address,cell,email,web,sign,first_memo FROM portals")
            return {r[0]: {"id": r[0], "name": r[1], "title": r[2], "address": r[3], "cell": r[4],
                           "email": r[5], "web": r[6], "sign": r[7], "firstMemo": r[8]}
                    for r in cur.fetchall()}
    def set_portal(self, pid, f):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""UPDATE portals SET title=%s,address=%s,cell=%s,email=%s,web=%s,sign=%s
                           WHERE id=%s""", (f["title"], f["address"], f["cell"], f["email"],
                                            f["web"], f["sign"], pid))
        return self.portals()[pid]
    def get_user(self, username):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("SELECT username,pw,role,portals,active FROM app_users WHERE username=%s",
                        (username,))
            r = cur.fetchone()
            return {"username": r[0], "pw": r[1], "role": r[2], "portals": list(r[3]),
                    "active": r[4]} if r else None
    def list_users(self):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("SELECT username,role,portals,active FROM app_users ORDER BY username")
            return [{"username": r[0], "role": r[1], "portals": list(r[2]), "active": r[3]}
                    for r in cur.fetchall()]
    def upsert_user(self, user):
        with self.conn() as c, c.cursor() as cur:
            if "pw" in user:
                cur.execute("""INSERT INTO app_users(username,pw,role,portals,active)
                  VALUES (%s,%s,%s,%s,%s) ON CONFLICT (username) DO UPDATE
                  SET pw=EXCLUDED.pw, role=EXCLUDED.role, portals=EXCLUDED.portals,
                      active=EXCLUDED.active""",
                  (user["username"], user["pw"], user["role"], user["portals"], user["active"]))
            else:
                cur.execute("""UPDATE app_users SET role=%s, portals=%s, active=%s
                               WHERE username=%s""",
                            (user["role"], user["portals"], user["active"], user["username"]))
        return True
    def delete_user(self, username):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("DELETE FROM app_users WHERE username=%s", (username,))
            if cur.rowcount == 0: raise KeyError("user not found")
        return {"deleted": username}
    def invoices(self, portal):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""SELECT id,memo_no,date,name,cell,address,total_qty,total,
                           COALESCE(created_by,''),COALESCE(updated_by,''),
                           COALESCE(customer_category,'others'),COALESCE(image,'')
                           FROM portal_invoices WHERE portal_id=%s ORDER BY memo_no""", (portal,))
            out = []
            for r in cur.fetchall():
                cur.execute("""SELECT code,name,qty,rate,amount,discount FROM portal_invoice_items
                               WHERE invoice_id=%s ORDER BY id""", (r[0],))
                items = [{"code": i[0] or "", "name": i[1], "qty": float(i[2]),
                          "rate": float(i[3]), "amount": float(i[4]),
                          "discount": float(i[5] or 0)} for i in cur.fetchall()]
                out.append({"id": r[0], "portal": portal, "memoNo": r[1], "date": str(r[2]),
                            "name": r[3] or "", "cell": r[4] or "", "address": r[5] or "",
                            "items": items, "totalQty": float(r[6]), "total": float(r[7]),
                            "createdBy": r[8], "updatedBy": r[9],
                            "customerCategory": r[10] if r[10] in CUSTOMER_CATEGORIES else infer_category(r[3]),
                            "image": r[11] or "",
                            "inWords": in_words(float(r[7]))})
            return out
    def add_invoice(self, inv):
        try:
            with self.conn() as c, c.cursor() as cur: self._insert(cur, inv)
        except self.psycopg.errors.UniqueViolation:
            raise ValueError(f"Memo {inv['memoNo']} already exists in this portal")
        return inv
    def update_invoice(self, inv):
        try:
            with self.conn() as c, c.cursor() as cur:
                cur.execute("""UPDATE portal_invoices SET memo_no=%s,date=%s,name=%s,cell=%s,
                  address=%s,total_qty=%s,total=%s,created_by=%s,updated_by=%s,customer_category=%s,image=%s
                  WHERE id=%s AND portal_id=%s""",
                  (inv["memoNo"], inv["date"], inv["name"], inv["cell"], inv["address"],
                   inv["totalQty"], inv["total"], inv.get("createdBy", ""),
                   inv.get("updatedBy", ""), inv.get("customerCategory", "others"),
                   inv.get("image", ""), inv["id"], inv["portal"]))
                if cur.rowcount == 0: raise KeyError("invoice not found")
                cur.execute("DELETE FROM portal_invoice_items WHERE invoice_id=%s", (inv["id"],))
                for it in inv["items"]:
                    cur.execute("""INSERT INTO portal_invoice_items(invoice_id,code,name,qty,rate,amount,discount)
                                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                                (inv["id"], it["code"], it["name"], it["qty"], it["rate"], it["amount"],
                                 it.get("discount", 0)))
        except self.psycopg.errors.UniqueViolation:
            raise ValueError(f"Memo {inv['memoNo']} already exists in this portal")
        return inv
    def delete_invoice(self, portal, iid):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("DELETE FROM portal_invoices WHERE id=%s AND portal_id=%s", (iid, portal))
            if cur.rowcount == 0: raise KeyError("invoice not found")
        return {"deleted": iid}
    def catalog(self):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""SELECT id,code,title,author,rate,cover_price,selling_price,source
                           FROM book_catalog ORDER BY title""")
            return [{"id": r[0], "code": r[1] or "", "title": r[2], "author": r[3] or "",
                     "rate": float(r[4]), "coverPrice": float(r[5] or r[4]),
                     "sellingPrice": float(r[6] or r[4]), "source": r[7] or ""}
                    for r in cur.fetchall()]
    def upsert_catalog(self, entry):
        try:
            with self.conn() as c, c.cursor() as cur:
                cur.execute("""INSERT INTO book_catalog
                  (id,code,title,author,rate,cover_price,selling_price,source)
                  VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                  ON CONFLICT (id) DO UPDATE SET code=EXCLUDED.code,
                    title=EXCLUDED.title, author=EXCLUDED.author, rate=EXCLUDED.rate,
                    cover_price=EXCLUDED.cover_price,
                    selling_price=EXCLUDED.selling_price, source=EXCLUDED.source""",
                  (entry["id"], entry["code"], entry["title"], entry["author"],
                   entry["rate"], entry["coverPrice"], entry["sellingPrice"],
                   entry["source"]))
        except self.psycopg.errors.UniqueViolation:
            raise ValueError("A book with this exact name already exists")
        return entry
    def add_audit(self, entry):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""INSERT INTO audit_log(id,ts,username,role,portal,action,memo_no,customer,total,detail)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
              (entry["id"], entry["ts"], entry["user"], entry["role"], entry["portal"],
               entry["action"], str(entry["memoNo"]), entry["customer"],
               str(entry["total"]), entry["detail"]))
        return entry
    def audit(self):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("""SELECT id,ts,username,role,portal,action,memo_no,customer,total,detail
              FROM audit_log ORDER BY ts DESC LIMIT 2000""")
            return [{"id": r[0], "ts": r[1].isoformat(), "user": r[2], "role": r[3],
                     "portal": r[4], "action": r[5], "memoNo": r[6], "customer": r[7],
                     "total": r[8], "detail": r[9]} for r in cur.fetchall()]
    def bulk_catalog(self, updates=None, percent=None):
        n = 0
        with self.conn() as c, c.cursor() as cur:
            if percent is not None:
                cur.execute("UPDATE book_catalog SET rate=round(COALESCE(cover_price,rate)*%s/100,2)", (percent,))
                n = cur.rowcount
            for u in updates or []:
                cur.execute("UPDATE book_catalog SET code=%s, rate=%s WHERE id=%s",
                            (u["code"], u["rate"], u["id"])); n += cur.rowcount
        return {"updated": n}
    def delete_catalog(self, cid):
        with self.conn() as c, c.cursor() as cur:
            cur.execute("DELETE FROM book_catalog WHERE id=%s", (cid,))
            if cur.rowcount == 0: raise KeyError("book not found")
        return {"deleted": cid}

STORE = PgStore(DATABASE_URL) if DATABASE_URL else JsonStore()

PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Invoice Portal</title>
<style>
@font-face{font-family:"Kalpurush";src:url("/font/kalpurush.woff2") format("woff2");
font-weight:400 700;font-display:swap}
:root{--bg:#0b0d0c;--card:#141716;--raised:#1c201e;--ink:#f2f4f2;--ink2:#b7beb9;--muted:#8a938d;
--line:rgba(255,255,255,.09);--accent:#22c55e;--accent-ink:#06130a;--danger:#f87171;--r:12px}
body[data-portal=hulkenstein]{--accent:#22c55e}
body[data-portal=qna]{--accent:#e7e5e4;--accent-ink:#111}
*{box-sizing:border-box}html,body{overflow-x:clip}body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.55 -apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,"Kalpurush",sans-serif}
input,textarea,select,button,.sug,.inv b,td,th{font-family:inherit}
.bn,.c-name,#bookListBox b{font-family:"Kalpurush",-apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.wrap{max-width:1180px;margin:0 auto;padding:0 20px 64px;display:grid;grid-template-columns:230px 1fr;gap:0 32px}
.side{position:sticky;top:0;height:100vh;overflow-y:auto;min-width:0;padding:22px 0;border-right:1px solid var(--line);display:flex;flex-direction:column}
.main{min-width:0;padding-top:8px}
@media(max-width:820px){.wrap{grid-template-columns:1fr}.side{position:static;height:auto;border-right:0;padding:14px 0 0}}
header{padding:6px 18px 18px 0;display:block}
header .logo{height:52px;width:auto;max-width:160px;object-fit:contain;background:#fff;border-radius:8px;padding:5px}
header .hmain{flex:1;min-width:0}
.who{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-top:8px;font-size:14px}
.who select{padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--card);font:inherit;min-height:44px}
.role{background:var(--raised);border-radius:999px;padding:2px 10px;font-size:12.5px;color:var(--ink2)}
@media(max-width:560px){header .logo{height:44px;max-width:110px}header h1{font-size:21px}}
header h1{font-size:19px;margin:12px 0 0;font-weight:600;letter-spacing:.01em}
header p{margin:2px 0 0;color:var(--ink2);font-size:13.5px;overflow-wrap:anywhere}
.who a{color:var(--ink2);display:inline-flex;align-items:center;min-height:44px;padding:0 6px}
select{color:var(--ink)}
select.field{width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);
background:var(--card);font:inherit;font-size:16px;min-height:48px}
.splitrow{display:flex;justify-content:space-between;gap:12px;padding:12px 4px;border-bottom:1px solid var(--line)}
.splitrow:last-child{border-bottom:0}.splitrow b{font-weight:600}
.splitrow small{color:var(--muted);display:block}
.splitrow .amt{font-weight:650;font-variant-numeric:tabular-nums;text-align:right;white-space:nowrap}
.splitrow.total{border-top:2px solid var(--line);margin-top:4px}
nav{display:flex;flex-direction:column;gap:2px;margin:18px 18px 0 0}
.navlabel{font-size:11.5px;color:var(--muted);margin:14px 10px 6px}
@media(max-width:820px){nav{flex-direction:row;overflow-x:auto;margin:12px 0}.navlabel{display:none}}
nav::-webkit-scrollbar{display:none}
nav button{text-align:left;padding:11px 12px;border:0;background:transparent;
border-radius:var(--r);font:inherit;font-weight:500;color:var(--ink2);cursor:pointer;min-height:48px;white-space:nowrap;transition:background .18s,color .18s}
nav button.on{background:var(--raised);color:var(--ink)}
nav button:hover{background:var(--raised);color:var(--ink)}
label{display:block;font-size:13px;color:var(--ink2);margin:12px 0 4px}
input,textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);
background:var(--card);font:inherit;font-size:16px;color:var(--ink);min-height:48px}
input:focus,textarea:focus,select:focus,button:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:1px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}
@media(max-width:560px){.grid{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;margin-top:8px}
th{font-size:12.5px;font-weight:500;color:var(--muted);text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}
td{padding:6px;vertical-align:top}td input{padding:10px 8px;min-height:44px}
.num{text-align:right;font-variant-numeric:tabular-nums}
td.amt{padding-top:16px;font-weight:500}
.del{background:none;border:0;color:var(--danger);font-size:22px;cursor:pointer;min-width:44px;min-height:44px}
.btn{display:inline-block;padding:13px 20px;border-radius:var(--r);border:1px solid var(--line);
background:var(--raised);color:var(--ink);font:inherit;font-weight:500;cursor:pointer;min-height:50px;transition:background .18s}
.btn.ghost{background:var(--card);color:var(--ink);border-color:var(--line)}
.btn.green{background:var(--accent);border-color:var(--accent);color:var(--accent-ink);font-weight:600}
.btn:active{transform:scale(.98)}
.row{display:flex;gap:10px;flex-wrap:wrap;margin-top:20px}
.totals{margin-top:20px;border-top:1px solid var(--line);padding-top:12px}
.greet{overflow-wrap:anywhere;font-size:clamp(28px,4.5vw,40px);font-weight:650;margin:18px 0 4px;letter-spacing:-.01em}
.sub{color:var(--muted);margin:0 0 22px}
.panel{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:20px;margin-bottom:16px}
.panel h2{font-size:16px;margin:0 0 14px;font-weight:600}
.chart{display:flex;align-items:flex-end;gap:6px;height:140px;border-bottom:1px solid var(--line);padding-top:8px}
.bar{flex:1;min-width:0;background:var(--accent);border-radius:4px 4px 0 0;min-height:3px;opacity:.85}
.bar.zero{background:var(--raised)}
.chartx{display:flex;gap:6px;color:var(--muted);font-size:11px;margin-top:6px}
.chartx span{flex:1;text-align:center;overflow:hidden}
.bigfig{font-size:clamp(30px,5vw,44px);font-weight:650;font-variant-numeric:tabular-nums;letter-spacing:-.01em}
@media(max-width:700px){.totals{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:12px 14px}}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;margin-bottom:16px}
.kpi{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:14px}
.kpi{min-width:0}.kpi b{font-size:22px;display:block;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
.kpi span{color:var(--muted);font-size:13px}
.inv:hover{background:var(--raised)}
.prow{display:grid;grid-template-columns:minmax(0,1fr) 90px 120px auto;gap:10px;align-items:center;
padding:12px 4px;border-bottom:1px solid var(--line)}
.prow b{font-weight:600;overflow-wrap:anywhere}.prow small{color:var(--muted);display:block}
.prow input{margin:0}.prow .btn{white-space:nowrap}
@media(max-width:640px){.prow{grid-template-columns:1fr 1fr}
.prow>div:first-child{grid-column:1/3}.prow .btn{grid-column:1/3}}
@media(max-width:640px){
 #viewNew table thead{display:none}
 .kpi b{font-size:18px}
 #items tr{display:grid;grid-template-columns:80px 1fr 1fr 44px;gap:8px;padding:10px 0;border-bottom:1px solid var(--line)}
 #items td{padding:0}
 #items td.c1{grid-column:1;grid-row:1}
 #items td.c2{grid-column:2/4;grid-row:1}
 #items td.c7{grid-column:4;grid-row:1}
 #items td.c3{grid-column:1;grid-row:2}
 #items td.c4{grid-column:2;grid-row:2}
 #items td.c6{grid-column:3/5;grid-row:2;text-align:right;align-self:center}
 body[data-portal=hulkenstein] #items tr{grid-template-columns:1fr 1fr 1fr 44px}
 body[data-portal=hulkenstein] #items td.c2{grid-column:1/4;grid-row:1}
 body[data-portal=hulkenstein] #items td.c7{grid-column:4;grid-row:1}
 body[data-portal=hulkenstein] #items td.c3{grid-column:1;grid-row:2}
 body[data-portal=hulkenstein] #items td.c4{grid-column:2;grid-row:2}
 body[data-portal=hulkenstein] #items td.c6{grid-column:3/5;grid-row:2;text-align:right}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}
.totals .big{font-size:24px;font-weight:600;font-variant-numeric:tabular-nums}
.totals p{margin:4px 0;color:var(--ink2)}
.inv{display:flex;justify-content:space-between;gap:12px;min-width:0;padding:14px 4px;border-bottom:1px solid var(--line);cursor:pointer}
.inv>div:first-child{min-width:0;overflow-wrap:anywhere}.inv b{font-weight:600}.inv small{color:var(--muted);display:block}
.inv .thumb{width:52px;height:52px;object-fit:cover;border-radius:8px;border:1px solid var(--line);flex:none}
.imgbox{margin-top:20px}
.imgbox .prev{display:none;align-items:flex-start;gap:14px;margin-top:10px}
.imgbox .prev img{max-width:min(320px,100%);max-height:240px;border-radius:12px;border:1px solid var(--line);cursor:pointer}
.inv .amt{font-weight:600;font-variant-numeric:tabular-nums;text-align:right}
.inv .amt small{font-weight:400}
.msg{padding:12px;border-radius:var(--r);margin:12px 0;display:none}
.msg.err{display:block;background:rgba(248,113,113,.12);color:var(--danger)}
.msg.ok{display:block;background:rgba(34,197,94,.12);color:#4ade80}
.sugbox{position:fixed;z-index:999;background:var(--raised);border:1px solid var(--line);
border-radius:14px;box-shadow:0 18px 44px rgba(0,0,0,.55);max-height:min(320px,46vh);
overflow-y:auto;-webkit-overflow-scrolling:touch;overscroll-behavior:contain;display:none;padding:6px;
touch-action:pan-y}
.sugbox.open{display:block}
.sug{display:flex;align-items:center;justify-content:space-between;gap:12px;width:100%;
min-height:52px;padding:10px 12px;border:0;border-radius:10px;background:transparent;
color:var(--ink);font:inherit;font-size:15.5px;text-align:left;cursor:pointer;touch-action:pan-y}
.sug .t{flex:1;min-width:0;overflow-wrap:anywhere;line-height:1.35}
.sug .t small{display:block;color:var(--muted);font-size:12.5px}
.sug .p{flex:none;color:var(--ink2);font-variant-numeric:tabular-nums;font-weight:600}
.sug:active,.sug.hot{background:var(--card)}
.sugnone{padding:14px 12px;color:var(--muted);font-size:14.5px}
footer{margin-top:40px;color:var(--muted);font-size:12.5px;border-top:1px solid var(--line);padding-top:12px}
#printArea{display:none}
@media print{
 html,body{background:#fff!important}
 body>*{display:none!important}
 #printArea{display:block!important;color:#000;font:14px/1.5 Georgia,"Times New Roman","Kalpurush",serif}
 @page{size:A4;margin:10mm}
 .p-head{text-align:center;border-bottom:2.5px solid #000;padding-bottom:8px;position:relative}
 .p-head img{height:50px;width:auto;object-fit:contain}
 .p-head h1{font-size:24px;margin:0;letter-spacing:.04em}
 .p-head p{margin:1px 0;font-size:12.5px}
 .p-meta{display:flex;justify-content:space-between;margin:10px 0 2px;font-size:14px}
 .p-cust{margin:4px 0 8px}
 #printArea table{width:100%;border-collapse:collapse}
 #printArea thead{display:table-header-group}
 #printArea tr{break-inside:avoid}
 .p-sign{break-inside:avoid}
 #printArea th,#printArea td{border:1px solid #444;padding:4px 7px;font-size:13px}
 #printArea .num{text-align:right}
 .p-words{margin-top:10px;font-style:italic}
 .p-sign{display:flex;justify-content:space-between;margin-top:44px;font-size:13px}
 .p-sign span{border-top:1px solid #000;padding-top:4px;width:200px;text-align:center}
 /* Hulkenstein cash memo (reference design) */
 .h-memo{font:14px/1.45 Arial,Helvetica,"Kalpurush",sans-serif;color:#14301d;
  -webkit-print-color-adjust:exact;print-color-adjust:exact}
 .h-bar{height:7px;background:#12a94b}
 .h-memo{position:relative}
 .h-wm{position:absolute;left:50%;top:54%;transform:translate(-50%,-50%);
  width:430px;max-width:72%;opacity:.07;z-index:0;pointer-events:none}
 .h-memo>*:not(.h-wm){position:relative;z-index:1}
 #printArea{position:relative}
 .p-wm{position:absolute;left:50%;top:52%;transform:translate(-50%,-50%);
  width:440px;max-width:75%;opacity:.06;z-index:0;pointer-events:none}
 #printArea>*:not(.p-wm){position:relative;z-index:1}
 .h-top{display:flex;justify-content:space-between;align-items:flex-start;gap:24px;padding:12px 4px 2px}
 .h-top img{width:108px;height:auto;object-fit:contain}
 .h-title{text-align:right;flex:1}
 .h-title h1{margin:2px 0 8px;font-size:38px;line-height:1;font-weight:800;letter-spacing:.01em;color:#0a6e30}
 .h-md{display:flex;justify-content:flex-end;align-items:baseline;gap:14px;margin:6px 0;font-size:14.5px}
 .h-md b{color:#14301d;white-space:nowrap}
 .h-md span{display:inline-block;width:220px;border-bottom:1px solid #7d8a80;text-align:left;padding:0 4px 2px}
 .h-rule{border-top:2.5px solid #12a94b;margin:8px 0 10px}
 .h-line{display:flex;align-items:baseline;gap:16px;margin:9px 0;font-size:14.5px}
 .h-line b{color:#0a6e30;width:86px;flex:none}
 .h-line span{flex:1;border-bottom:1px solid #7d8a80;padding:0 4px 2px;min-height:17px}
 #printArea .h-memo table{margin-top:12px}
 #printArea .h-memo th{background:#0b7a34;color:#fff;border:1px solid #0b7a34;
  padding:7px 8px;font-size:13.5px;letter-spacing:.03em;text-align:center}
 #printArea .h-memo td{border:1px solid #9db3a4;padding:4px 8px;font-size:13px;height:18px;vertical-align:middle}
 #printArea .h-memo td.ctr{text-align:center}
 .h-total{display:flex;align-items:stretch;gap:22px;margin-top:0}
 .h-words{flex:1;display:flex;align-items:baseline;gap:14px;padding-top:10px;font-size:13.5px}
 .h-words b{color:#0a6e30;white-space:nowrap}
 .h-words span{flex:1;border-bottom:1px solid #7d8a80;padding-bottom:3px}
 .h-box{display:flex;width:35%;flex:none;background:#e6f4ea;border:1px solid #9db3a4;border-top:none}
 .h-box div{flex:1;padding:8px 10px;font-size:15.5px;font-weight:800;color:#0a6e30;text-align:center}
 .h-box div+div{border-left:1px solid #9db3a4;color:#14301d;text-align:right}
 .h-box small{display:block;font-size:11px;font-weight:600;color:#4c6a56}
 .h-sign{display:flex;justify-content:space-between;margin-top:44px}
 .h-sign span{width:32%;border-top:1px solid #5d7264;padding-top:8px;text-align:center;
  color:#0a6e30;font-size:14px}
 .h-foot{display:flex;gap:28px;margin:2px 0 10px;font-size:13px}
 .h-foot div{display:flex;align-items:baseline;gap:10px}
 .h-foot div:first-child{flex:none;width:36%}
 .h-foot div:last-child{flex:1}
 .h-foot span{flex:1;border-bottom:1px solid #7d8a80;padding:0 4px 3px}
}
</style></head><body><div class="wrap">
<aside class="side"><header><img class="logo" id="hLogo" alt="Portal logo">
<div class="hmain"><h1 id="hTitle">Invoice</h1><p id="hAddr"></p><p id="hContact"></p>
<div class="who"><span id="who"></span><span class="role" id="whoRole"></span>
<select id="portalSwitch" aria-label="Switch portal" onchange="switchTo(this.value)"></select>
<a href="/logout">Log out</a></div></div></header>
<nav><div class="navlabel">Menu</div>
<button id="tabOverview" class="on" onclick="show('overview')">Overview</button>
<button id="tabNew" onclick="show('new')">New invoice</button>
<button id="tabList" onclick="show('list')">Invoices</button>
<button id="tabReport" onclick="show('report')">Book report</button>
<button id="tabBooks" onclick="show('books')" style="display:none">Books</button>
<button id="tabUsers" onclick="show('users')" style="display:none">Users</button>
<button id="tabHistory" onclick="show('history')" style="display:none">History</button>
<button id="tabSettings" onclick="show('settings')" style="display:none">Settings</button>
</nav></aside>
<main class="main">
<div id="msg" class="msg"></div>

<section id="viewOverview">
<div class="greet" id="greet">Welcome back</div>
<p class="sub" id="ovSub"></p>
<div class="kpis">
<div class="kpi"><b id="ovSales">৳0</b><span id="ovSalesLabel">Sales this month</span></div>
<div class="kpi"><b id="ovCount">0</b><span>Invoices this month</span></div>
<div class="kpi"><b id="ovPcs">0</b><span id="ovPcsLabel">Pieces this month</span></div></div>
<div class="panel" id="ovSplitPanel" style="display:none"><h2>Sales by customer — this month</h2><div id="ovSplit"></div></div>
<div class="panel"><h2 id="ovChartTitle">Last 14 days sales</h2><p class="sub" id="ovChartNote" style="display:none;margin:0">No sales in the last 14 days.</p><div class="chart" id="ovChart"></div>
<div class="chartx" id="ovChartX"></div></div>
<div class="panel"><h2>Recent invoices</h2><div id="ovRecent"></div></div>
</section>

<section id="viewNew" style="display:none">
<div class="grid">
<div><label>Memo no</label><input id="fMemo" type="number" inputmode="numeric"></div>
<div><label>Date</label><input id="fDate" type="date"></div>
<div><label id="fNameLabel">Name</label>
<select id="fCategory" class="field" onchange="onCategory()" aria-label="Customer category">
<option value="rokomari">Rokomari</option>
<option value="nupur">Nupur Book Center</option>
<option value="others">Others</option></select>
<input id="fName" autocomplete="off" placeholder="Customer name" style="display:none;margin-top:8px"></div>
<div><label>Cell</label><input id="fCell" inputmode="tel" autocomplete="off"></div>
</div>
<label>Address</label><input id="fAddr" autocomplete="off">
<div class="imgbox" id="imgBox" style="display:none">
<label style="margin:0">Invoice image (bill / receipt photo)</label>
<div class="row" style="margin-top:10px">
<button type="button" class="btn ghost" id="btnAddImage" onclick="$('fImage').click()">Add image</button>
<button type="button" class="btn ghost" id="btnRemoveImage" style="display:none;color:var(--danger)" onclick="removeImage()">Remove image</button>
</div>
<input id="fImage" type="file" accept="image/*" style="display:none" onchange="onImagePick(this)">
<div class="prev" id="imgPrev"><img id="imgPreview" alt="Attached invoice image" title="Tap to view full size" onclick="viewImage()">
<p class="sub" id="imgNote" style="margin:4px 0"></p></div>
</div>
<label style="margin-top:20px" id="itemsLabel">Books</label>
<table><thead><tr id="itemsHead"><th style="width:13%">SL no</th><th>Particular</th>
<th style="width:12%">Qty</th><th style="width:16%">Rate</th><th style="width:18%" class="num">Amount</th><th></th></tr></thead>
<tbody id="items"></tbody></table>
<div class="row"><button class="btn ghost" id="addBtn" onclick="addRow()">+ Add book</button></div>
<div class="totals">
<p>Total quantity <b id="tQty">0</b></p>
<div class="big">Total ৳<span id="tAmt">0</span></div>
<p id="tWords"></p></div>
<div class="row">
<button class="btn green" onclick="save(false)">Save invoice</button>
<button class="btn" onclick="save(true)">Save &amp; print</button>
<button class="btn ghost" id="btnDel" style="display:none;color:var(--danger)" onclick="delCurrent()">Delete</button>
<button class="btn ghost" onclick="resetForm()">Clear</button>
</div>
</section>

<section id="viewList" style="display:none">
<label>Search by memo no, name or cell</label>
<input id="search" oninput="renderList()" autocomplete="off">
<div id="listBox" style="margin-top:8px"></div>
</section>

<section id="viewReport" style="display:none">
<div class="grid">
<div><label>From date</label><input id="rFrom" type="date" onchange="renderReport()"></div>
<div><label>To date</label><input id="rTo" type="date" onchange="renderReport()"></div>
</div>
<div id="reportBox" style="margin-top:16px"></div>
</section>

<section id="viewBooks" style="display:none">
<h2 style="font-size:22px;margin:10px 0 4px">Book price list</h2>
<p class="sub" style="margin:0 0 14px">Invoice price is the price you set here — your trade price, not Rokomari's selling price. Cover price is shown for reference.</p>
<div class="panel"><h2>Set all prices from cover price</h2>
<div class="grid"><div><label>Percent of cover price (%)</label>
<input id="bulkPct" type="number" inputmode="decimal" step="any" min="0" max="100" placeholder="e.g. 60" oninput="bulkPreview()"></div>
<div><label>Preview</label><p id="bulkPrev" style="margin:12px 0;color:var(--ink2)">Type a percent to preview.</p></div></div>
<div class="row"><button class="btn green" onclick="applyBulk()">Apply to all books</button></div></div>
<label>Search books</label><input id="bookSearch" oninput="renderBooks()" autocomplete="off">
<p class="sub" id="bookCount" style="margin:12px 0"></p>
<div class="row"><button class="btn green" onclick="saveAllPrices()">Save all changed prices</button></div>
<div id="bookListBox"></div>
<label style="margin-top:24px">Book name (exact)</label><input id="bTitle" autocomplete="off">
<label>Author</label><input id="bAuthor" autocomplete="off">
<div class="grid"><div><label>SL code (optional)</label><input id="bCode" autocomplete="off"></div>
<div><label>Invoice price</label><input id="bRate" type="number" inputmode="decimal" step="any"></div></div>
<div class="row"><button class="btn green" onclick="saveBook()">Save book</button>
<button class="btn ghost" id="btnDelBook" style="display:none;color:var(--danger)" onclick="delBook()">Delete book</button>
<button class="btn ghost" onclick="clearBook()">Clear</button></div>
</section>
<section id="viewUsers" style="display:none">
<div class="row" style="margin:18px 0"><button class="btn green" onclick="newUser()">+ Create account</button></div>
<div id="userList"></div>
<div id="userForm" style="display:none">
<h2 id="userFormTitle" style="font-size:20px;margin:28px 0 4px">Create account</h2>
<label>Username</label><input id="uName" autocomplete="off">
<label>Password (leave blank to keep current)</label><input id="uPass" type="password" autocomplete="new-password">
<label>Role</label><select id="uRole" style="width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);background:var(--card);font:inherit;min-height:48px">
<option value="user">User</option><option value="admin">Admin</option></select>
<label>Portal access</label>
<div style="display:flex;gap:20px;padding:6px 0">
<label style="margin:0;display:flex;align-items:center;gap:8px;min-height:44px"><input type="checkbox" id="uQna" style="width:20px;height:20px;min-height:auto"> QNA Publication</label>
<label style="margin:0;display:flex;align-items:center;gap:8px;min-height:44px"><input type="checkbox" id="uHulk" style="width:20px;height:20px;min-height:auto"> Hulkenstein</label></div>
<label style="display:flex;align-items:center;gap:8px;min-height:44px"><input type="checkbox" id="uActive" checked style="width:20px;height:20px;min-height:auto"> Active</label>
<div class="row"><button class="btn green" id="btnSaveUser" onclick="saveUser()">Create account</button>
<button class="btn ghost" id="btnDelUser" style="display:none;color:var(--danger)" onclick="delUser()">Delete account</button>
<button class="btn ghost" onclick="hideUserForm()">Cancel</button></div>
</div>
</section>
<section id="viewHistory" style="display:none">
<h2 style="font-size:22px;margin:10px 0 4px">History</h2>
<p class="sub" style="margin:0 0 14px">Who created, edited or deleted invoices. Admin only — never printed on memos.</p>
<div class="grid">
<div><label>Portal</label><select id="hPortal" onchange="renderHistory()" style="width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);background:var(--card);color:inherit;font:inherit;min-height:48px">
<option value="">All portals</option><option value="qna">QNA Publication</option><option value="hulkenstein">Hulkenstein</option></select></div>
<div><label>Action</label><select id="hAction" onchange="renderHistory()" style="width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);background:var(--card);color:inherit;font:inherit;min-height:48px">
<option value="">All actions</option><option value="created">Invoice created</option><option value="edited">Invoice edited</option>
<option value="deleted">Invoice deleted</option><option value="price">Price changed</option>
<option value="user">User account</option><option value="login">Login</option></select></div>
</div>
<label>Search user, memo or customer</label><input id="hSearch" oninput="renderHistory()" autocomplete="off">
<div id="historyBox" style="margin-top:10px"></div>
</section>
<section id="viewSettings" style="display:none">
<p style="color:var(--ink2)">Memo header for this portal.</p>
<label>Title</label><input id="sTitle"><label>Address</label><input id="sAddr">
<label>Cell</label><input id="sCell"><label>Email</label><input id="sEmail">
<label>Web</label><input id="sWeb"><label>Signature line</label><input id="sSign">
<div class="row"><button class="btn green" onclick="saveSettings()">Save header</button></div>
<p style="color:var(--muted);font-size:12.5px;margin-top:28px">About: Invoice portal system by Apon. Design system: unslop by @heydamir.</p>
</section>
<footer><b style="color:var(--ink2)">Invoice portal system · by Apon</b></footer>
</main></div>
<div id="printArea"></div>
<script>
let INVOICES=[],BOOKS=[],EDIT_ID=null,ME=null,PORTAL=null,HEADER=null,INV_IMAGE='';
const $=id=>document.getElementById(id);
const fmt=n=>Number(n).toLocaleString('en-IN',{maximumFractionDigits:2});
function msg(t,ok){const m=$('msg');m.textContent=t;m.className='msg '+(ok?'ok':'err');
 if(ok)setTimeout(()=>m.className='msg',3500);window.scrollTo({top:0,behavior:'smooth'});}
async function api(path,opt){const r=await fetch(path,opt);
 if(r.status===401){location.href='/login';throw new Error('login');}
 const d=await r.json();if(!r.ok)throw new Error(d.error||'Something went wrong');return d;}
async function loadAll(){const d=await api('/api/invoices?portal='+PORTAL);INVOICES=d.invoices;BOOKS=d.books;
}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
const CAT_LABEL={rokomari:'Rokomari',nupur:'Nupur Book Center',others:'Others'};
function categoryOf(inv){if(inv.customerCategory&&CAT_LABEL[inv.customerCategory])return inv.customerCategory;
 const n=(inv.name||'').toLowerCase();
 if(n.includes('onnorokom')||n.includes('rokomari'))return 'rokomari';
 if(n.includes('nupur'))return 'nupur';return 'others';}
let PREV_CAT='rokomari';
function onCategory(){const cat=$('fCategory').value,nameEl=$('fName');
 if(PORTAL==='hulkenstein'){nameEl.style.display='';return;}
 if(cat==='rokomari'){nameEl.style.display='none';
  if(!/onnorokom|rokomari/i.test(nameEl.value))nameEl.value='Rokomari';}
 else if(cat==='nupur'){nameEl.style.display='none';
  if(!/nupur/i.test(nameEl.value))nameEl.value='Nupur Book Center';}
 else{nameEl.style.display='';
  if(PREV_CAT!=='others'&&/^(rokomari|onnorokom web service|nupur book center)$/i.test(nameEl.value.trim()))nameEl.value='';
  nameEl.focus();}
 PREV_CAT=cat;}
function setCustomer(cat,name){$('fCategory').value=CAT_LABEL[cat]?cat:'others';
 $('fName').value=name||'';PREV_CAT=$('fCategory').value;onCategory();
 /* onCategory may canonicalise; restore exact saved name for rokomari/nupur */
 if(cat!=='others'&&name)$('fName').value=name;}
function show(v){closeSug();['overview','new','list','report','books','users','history','settings'].forEach(x=>{
 $('view'+x[0].toUpperCase()+x.slice(1)).style.display=x===v?'':'none';
 $('tab'+x[0].toUpperCase()+x.slice(1)).classList.toggle('on',x===v);});
 const tb=$('tab'+v[0].toUpperCase()+v.slice(1));if(tb)tb.scrollIntoView({inline:'center',block:'nearest'});
 if(v==='overview')renderOverview();if(v==='list')renderList();if(v==='report')renderReport();if(v==='books')renderBooks();if(v==='users')renderUsers();if(v==='history')renderHistory();if(v==='settings')fillSettings();}
/* Custom touch-friendly suggestions (native datalist does not open reliably on phones) */
let SUG=null;
function sugBox(){let b=$('sugBox');if(!b){b=document.createElement('div');
 b.id='sugBox';b.className='sugbox';b.setAttribute('role','listbox');document.body.appendChild(b);}return b;}
function closeSug(){const b=$('sugBox');if(b)b.classList.remove('open');SUG=null;}
function placeSug(){if(!SUG)return;const b=sugBox(),r=SUG.input.getBoundingClientRect();
 const vw=document.documentElement.clientWidth;
 const w=Math.min(Math.max(r.width,272),vw-16);
 b.style.width=w+'px';
 b.style.left=Math.max(8,Math.min(r.left,vw-w-8))+'px';
 const below=window.innerHeight-r.bottom,above=r.top;
 if(below<220&&above>below){b.style.top='';b.style.bottom=(window.innerHeight-r.top+6)+'px';}
 else{b.style.bottom='';b.style.top=(r.bottom+6)+'px';}}
function sugMatches(q,kind){q=q.trim().toLowerCase();
 const pool=kind==='code'?BOOKS.filter(b=>b.code):BOOKS;
 if(!q)return pool.slice(0,40);
 const words=q.split(/\s+/);
 return pool.filter(b=>{const hay=((b.code||'')+' '+b.name).toLowerCase();
  return words.every(w=>hay.includes(w));}).slice(0,40);}
function openSug(input,kind,tr){const b=sugBox();
 const list=sugMatches(input.value,kind);
 SUG={input,kind,tr,list,hot:-1};
 b.innerHTML=list.length?list.map((x,i)=>
  '<button type="button" class="sug" role="option" data-i="'+i+'"><span class="t">'+
  esc(kind==='code'?x.code:x.name)+
  (kind==='code'?'<small>'+esc(x.name)+'</small>':(x.code?'<small>SL '+esc(x.code)+'</small>':''))+
  '</span><span class="p">৳'+fmt(x.rate)+'</span></button>').join('')
  :'<div class="sugnone">No match in the list</div>';
 b.classList.add('open');placeSug();
 b.querySelectorAll('.sug').forEach(btn=>{
  /* Tap selects, scroll does not: record start, pick only on a short
     pointerup near the start point. A drag scrolls the list natively
     (touch-action:pan-y) and the browser fires pointercancel. */
  let start=null;
  btn.addEventListener('pointerdown',e=>{e.preventDefault();
   start={x:e.clientX,y:e.clientY,t:Date.now(),id:e.pointerId};});
  btn.addEventListener('pointerup',e=>{if(!start||e.pointerId!==start.id)return;
   const moved=Math.hypot(e.clientX-start.x,e.clientY-start.y);
   const dt=Date.now()-start.t;start=null;
   if(moved<12&&dt<1000)pickSug(list[+btn.dataset.i]);});
  btn.addEventListener('pointercancel',()=>{start=null;});});}
function pickSug(x){if(!SUG||!x)return;const tr=SUG.tr;
 tr.querySelector('.c-name').value=x.name;
 tr.querySelector('.c-rate').value=x.rate;tr.dataset.discount=0;
 const c=tr.querySelector('.c-code');if(c&&x.code)c.value=x.code;
 closeSug();calc();
 const q=tr.querySelector('.c-qty');if(q)q.focus();}
function attachSug(input,kind,tr){if(!input)return;
 input.setAttribute('aria-autocomplete','list');
 input.addEventListener('focus',()=>{
  if(window.innerWidth<=700)setTimeout(()=>input.scrollIntoView({block:'center',behavior:'smooth'}),60);
  openSug(input,kind,tr);});
 input.addEventListener('input',()=>openSug(input,kind,tr));
 input.addEventListener('keydown',e=>{if(!SUG||SUG.input!==input)return;
  const btns=[...sugBox().querySelectorAll('.sug')];
  if(e.key==='ArrowDown'||e.key==='ArrowUp'){e.preventDefault();
   SUG.hot=e.key==='ArrowDown'?Math.min(SUG.hot+1,btns.length-1):Math.max(SUG.hot-1,0);
   btns.forEach((x,i)=>x.classList.toggle('hot',i===SUG.hot));
   if(btns[SUG.hot])btns[SUG.hot].scrollIntoView({block:'nearest'});}
  else if(e.key==='Enter'&&SUG.hot>=0){e.preventDefault();pickSug(SUG.list[SUG.hot]);}
  else if(e.key==='Escape')closeSug();});}
document.addEventListener('pointerdown',e=>{const b=$('sugBox');
 if(b&&b.classList.contains('open')&&!b.contains(e.target)&&(!SUG||e.target!==SUG.input))closeSug();});
window.addEventListener('resize',placeSug);
window.addEventListener('scroll',placeSug,true);
if(window.visualViewport)visualViewport.addEventListener('resize',placeSug);
function addRow(it={}){const tr=document.createElement('tr');
 /* Old lines saved with a discount keep it invisibly so reopening and
    re-saving an old invoice never changes its total. New lines: 0. */
 tr.dataset.discount=it.discount||0;
 const hulk=PORTAL==='hulkenstein';
 tr.innerHTML=(hulk?'':`<td class="c1"><input class="c-code" placeholder="SL" aria-label="SL no" value="${esc(it.code||'')}" autocomplete="off"></td>`)+
 `<td class="c2"><input class="c-name" placeholder="${hulk?'Item description':'Book name'}" aria-label="${hulk?'Item description':'Book name'}" value="${esc(it.name||'')}" autocomplete="off"></td>
 <td class="c3"><input class="c-qty num" type="number" inputmode="decimal" min="0" step="any" placeholder="Qty" aria-label="Quantity" value="${it.qty>0?it.qty:1}"></td>
 <td class="c4"><input class="c-rate num" type="number" inputmode="decimal" step="any" placeholder="Rate" aria-label="Rate" value="${it.rate??''}"></td>
 <td class="amt num c6">0</td><td class="c7"><button class="del" title="Remove line" aria-label="Remove line">×</button></td>`;
 tr.querySelector('.del').onclick=()=>{tr.remove();calc();};
 const codeEl=tr.querySelector('.c-code');
 if(codeEl)codeEl.addEventListener('change',e=>{
   const b=BOOKS.find(x=>x.code===e.target.value.trim());
   if(b){tr.querySelector('.c-name').value=b.name;tr.querySelector('.c-rate').value=b.rate;
     tr.dataset.discount=0;calc();}});
 tr.querySelector('.c-name').addEventListener('change',e=>{
   const b=BOOKS.find(x=>x.name.toLowerCase()===e.target.value.trim().toLowerCase());
   if(b){tr.querySelector('.c-rate').value=b.rate;tr.dataset.discount=0;
     if(codeEl&&b.code)codeEl.value=b.code;calc();}});
 tr.querySelectorAll('input').forEach(i=>i.addEventListener('input',calc));
 attachSug(tr.querySelector('.c-name'),'name',tr);
 attachSug(codeEl,'code',tr);
 $('items').appendChild(tr);calc();}
function readItems(){return [...$('items').rows].map(tr=>{
 const qv=tr.querySelector('.c-qty').value.trim();
 return{
 code:(tr.querySelector('.c-code')?.value||'').trim(),name:tr.querySelector('.c-name').value.trim(),
 /* Blank qty or 0 = 1, so the rate itself is the amount.
    Negative/non-numeric is sent as-is for save()/server to reject. */
 qty:(qv===''||parseFloat(qv)===0)?1:parseFloat(qv),
 rate:parseFloat(tr.querySelector('.c-rate').value)||0,
 discount:parseFloat(tr.dataset.discount)||0};}).filter(i=>i.name);}
const ONES="zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(" ");
const TENS=["","","twenty","thirty","forty","fifty","sixty","seventy","eighty","ninety"];
function words(n){n=Math.floor(n);if(n<20)return ONES[n];
 if(n<100)return TENS[Math.floor(n/10)]+(n%10?" "+ONES[n%10]:"");
 if(n<1000)return ONES[Math.floor(n/100)]+" hundred"+(n%100?" "+words(n%100):"");
 for(const[d,s]of[[1e7,"crore"],[1e5,"lakh"],[1000,"thousand"]])
  if(n>=d)return words(Math.floor(n/d))+" "+s+(n%d?" "+words(n%d):"");return""+n;}
function inWords(a){const t=Math.floor(a),p=Math.round((a-t)*100);
 return words(t)[0].toUpperCase()+words(t).slice(1)+" taka"+(p?" and "+words(p)+" paisa":"")+" only";}
function calc(){let tq=0,ta=0;[...$('items').rows].forEach(tr=>{
 const named=!!tr.querySelector('.c-name').value.trim();
 const qv=tr.querySelector('.c-qty').value.trim();
 const q=!named?0:((qv===''||parseFloat(qv)===0)?1:(parseFloat(qv)||0)),
       r=parseFloat(tr.querySelector('.c-rate').value)||0,
       d=Math.min(100,Math.max(0,parseFloat(tr.dataset.discount)||0));
 const amt=named?Math.round(q*r*(1-d/100)*100)/100:0;
 tr.querySelector('.amt').textContent=fmt(amt);tq+=q;ta+=amt;});
 ta=Math.round(ta*100)/100;
 $('tQty').textContent=fmt(tq);$('tAmt').textContent=fmt(ta);
 $('tWords').textContent=ta?("In words: "+inWords(ta)):"";return{tq,ta};}
function localDate(d){return d.getFullYear()+'-'+String(d.getMonth()+1).padStart(2,'0')+'-'+String(d.getDate()).padStart(2,'0');}
function renderImage(){const has=!!INV_IMAGE;
 $('imgPrev').style.display=has?'flex':'none';
 $('btnRemoveImage').style.display=has?'':'none';
 $('btnAddImage').textContent=has?'Replace image':'Add image';
 if(has){$('imgPreview').src=INV_IMAGE;
  $('imgNote').textContent='Attached · '+Math.max(1,Math.round(INV_IMAGE.length*3/4096))+' KB · tap image to view full size. Not printed on the memo.';}}
function removeImage(){INV_IMAGE='';$('fImage').value='';renderImage();}
function viewImage(){if(!INV_IMAGE)return;
 const w=window.open('','_blank');
 if(w){w.document.write('<title>Invoice image</title><body style="margin:0;background:#111;display:grid;place-items:center;min-height:100vh"><img src="'+INV_IMAGE+'" style="max-width:100%;max-height:100vh"></body>');w.document.close();}}
async function onImagePick(input){const file=input.files&&input.files[0];input.value='';
 if(!file)return;
 if(!file.type.startsWith('image/')){msg('Shudhu image file dewa jabe (JPG/PNG)');return;}
 try{
  const bmp=await createImageBitmap(file).catch(()=>null);
  let w,h,src;
  if(bmp){w=bmp.width;h=bmp.height;src=bmp;}
  else{src=await new Promise((res,rej)=>{const im=new Image();
    im.onload=()=>res(im);im.onerror=rej;im.src=URL.createObjectURL(file);});
   w=src.naturalWidth;h=src.naturalHeight;}
  const scale=Math.min(1,1600/Math.max(w,h));
  const cv=document.createElement('canvas');
  cv.width=Math.max(1,Math.round(w*scale));cv.height=Math.max(1,Math.round(h*scale));
  cv.getContext('2d').drawImage(src,0,0,cv.width,cv.height);
  let data=cv.toDataURL('image/jpeg',0.8);
  if(data.length*3/4>1500000)data=cv.toDataURL('image/jpeg',0.6);
  if(data.length*3/4>1500000){msg('Image onek boro — 1.5 MB er niche rakho');return;}
  INV_IMAGE=data;renderImage();msg('Image attached — Save korle invoice-er sathe save hobe',true);
 }catch(e){msg('Image pora gelo na — onno image try koro');}}
function nextMemo(){return INVOICES.length?Math.max(...INVOICES.map(i=>i.memoNo))+1:(HEADER?HEADER.firstMemo:1);}
function resetForm(){EDIT_ID=null;if($('btnDel'))$('btnDel').style.display='none';
 $('fMemo').value=nextMemo();$('fDate').value=localDate(new Date());
 $('fCell').value=$('fAddr').value='';$('items').innerHTML='';
 INV_IMAGE='';if($('fImage'))$('fImage').value='';renderImage();
 if(PORTAL==='hulkenstein'){$('fName').value='';$('fName').style.display='';}
 else setCustomer('rokomari','Rokomari');
 addRow();addRow();addRow();calc();}
async function save(print){
 const badQty=[...$('items').rows].find(tr=>{const v=tr.querySelector('.c-qty').value.trim();
  return tr.querySelector('.c-name').value.trim()&&v!==''&&(isNaN(parseFloat(v))||parseFloat(v)<0);});
 if(badQty){msg('Quantity negative hobe na — khali ba 0 rakhle 1 dhora hobe, rate tai amount');
  badQty.querySelector('.c-qty').focus();return;}
 if(PORTAL==='qna'&&$('fCategory').value==='others'&&!$('fName').value.trim()){
  msg('Others select korecho — customer name likho');$('fName').focus();return;}
 const body={portal:PORTAL,memoNo:$('fMemo').value,date:$('fDate').value,
 name:$('fName').value,customerCategory:PORTAL==='qna'?$('fCategory').value:'others',
 cell:$('fCell').value,address:$('fAddr').value,items:readItems(),image:PORTAL==='hulkenstein'?INV_IMAGE:''};
 try{const d=EDIT_ID?await api('/api/invoices/'+EDIT_ID,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
   :await api('/api/invoices',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  await loadAll();msg('Memo '+d.invoice.memoNo+' saved online',true);
  if(print)printInvoice(d.invoice);resetForm();
 }catch(e){msg(e.message);}}
async function delCurrent(){if(!EDIT_ID)return;
 if(!confirm('Delete memo '+$('fMemo').value+'? This cannot be undone.'))return;
 try{await api('/api/invoices/'+EDIT_ID+'?portal='+PORTAL,{method:'DELETE'});await loadAll();
  msg('Invoice deleted',true);resetForm();}catch(e){msg(e.message);}}
function openInvoice(id){const inv=INVOICES.find(i=>i.id===id);if(!inv)return;
 EDIT_ID=id;if($('btnDel'))$('btnDel').style.display='';
 $('fMemo').value=inv.memoNo;$('fDate').value=inv.date;
 if(PORTAL==='hulkenstein'){$('fName').value=inv.name;$('fName').style.display='';}
 else setCustomer(categoryOf(inv),inv.name);
 $('fCell').value=inv.cell;$('fAddr').value=inv.address;$('items').innerHTML='';
 INV_IMAGE=inv.image||'';renderImage();
 inv.items.forEach(addRow);addRow();calc();show('new');}
function renderOverview(){
 $('greet').textContent='Welcome back, '+ME.username;
 const now=new Date(),ym=localDate(now).slice(0,7);
 const month=INVOICES.filter(i=>i.date.slice(0,7)===ym);
 $('ovSub').textContent=HEADER.name+' · '+now.toLocaleDateString('en-GB',{month:'long',year:'numeric'});
 $('ovSales').textContent='৳'+fmt(month.reduce((a,i)=>a+i.total,0));
 $('ovCount').textContent=month.length;
 $('ovPcs').textContent=fmt(month.reduce((a,i)=>a+i.totalQty,0));
 if(PORTAL==='qna'){$('ovSplitPanel').style.display='';
  const split=['rokomari','nupur','others'].map(cat=>{
   const rows=month.filter(i=>categoryOf(i)===cat);
   return{cat,count:rows.length,qty:rows.reduce((a,i)=>a+i.totalQty,0),
    sales:rows.reduce((a,i)=>a+i.total,0)};});
  $('ovSplit').innerHTML=split.map(x=>`<div class="splitrow"><div><b>${CAT_LABEL[x.cat]} sales</b>
   <small>${x.count} invoice(s) · ${fmt(x.qty)} pcs</small></div>
   <div class="amt">৳${fmt(x.sales)}</div></div>`).join('')
   +`<div class="splitrow total"><div><b>Total sales</b>
   <small>${month.length} invoice(s) · ${fmt(month.reduce((a,i)=>a+i.totalQty,0))} pcs</small></div>
   <div class="amt">৳${fmt(month.reduce((a,i)=>a+i.total,0))}</div></div>`;}
 else $('ovSplitPanel').style.display='none';
 const days=[];for(let k=13;k>=0;k--){const d=new Date(now);d.setDate(now.getDate()-k);
  const key=localDate(d);
  days.push({key,label:d.getDate(),total:INVOICES.filter(i=>i.date===key).reduce((a,i)=>a+i.total,0)});}
 const max=Math.max(...days.map(d=>d.total),1);$('ovChartNote').style.display=days.some(d=>d.total)?'none':'';
 $('ovChart').innerHTML=days.map(d=>`<div class="bar${d.total?'':' zero'}" title="${d.key}: ৳${fmt(d.total)}" style="height:${Math.max(3,Math.round(d.total/max*100))}%"></div>`).join('');
 $('ovChartX').innerHTML=days.map(d=>`<span>${d.label}</span>`).join('');
 const recent=[...INVOICES].sort((a,b)=>b.memoNo-a.memoNo).slice(0,6);
 $('ovRecent').innerHTML=recent.length?recent.map(i=>`<div class="inv" tabindex="0" role="button" onkeydown="if(event.key==='Enter')this.click()" onclick="openInvoice('${i.id}')">
  <div><b>Memo ${i.memoNo}</b> · ${esc(i.name)||'—'}<small>${i.date} · ${fmt(i.totalQty)} ${PORTAL==='hulkenstein'?'items':'pcs'}</small></div>
  ${i.image?`<img class="thumb" src="${i.image}" alt="Invoice image">`:''}
  <div class="amt">৳${fmt(i.total)}</div></div>`).join('')
  :'<p style="color:var(--muted)">No invoices yet. Create the first one from New invoice.</p>';}
function renderList(){const q=$('search').value.toLowerCase();
 const rows=INVOICES.filter(i=>!q||String(i.memoNo).includes(q)||
  i.name.toLowerCase().includes(q)||i.cell.includes(q))
  .sort((a,b)=>b.memoNo-a.memoNo);
 $('listBox').innerHTML=rows.length?rows.map(i=>`<div class="inv" tabindex="0" role="button" onkeydown="if(event.key==='Enter')this.click()" onclick="openInvoice('${i.id}')">
  <div><b>Memo ${i.memoNo}</b> · ${esc(i.name)||'—'}<small>${i.date} · ${fmt(i.totalQty)} ${PORTAL==='hulkenstein'?'items':'pcs'}${i.cell?' · '+esc(i.cell):''}</small>
  <small>Created by ${esc(i.createdBy||'unknown (before history)')}${i.updatedBy?' · edited by '+esc(i.updatedBy):''}</small></div>
  ${i.image?`<img class="thumb" src="${i.image}" alt="Invoice image">`:''}
  <div class="amt">৳${fmt(i.total)}<small>tap to open</small></div></div>`).join('')
  :'<p style="color:var(--muted)">No invoices found.</p>';}
async function renderReport(){const f=$('rFrom').value,t=$('rTo').value;
 const d=await api('/api/report?portal='+PORTAL+'&from='+f+'&to='+t);
 const splitHtml=PORTAL==='qna'&&d.customers?`<div class="panel"><h2>Sales by customer</h2>
  ${d.customers.map(c=>`<div class="splitrow"><div><b>${esc(c.label)} sales</b>
   <small>${c.invoiceCount} invoice(s) · ${fmt(c.totalQty)} pcs</small></div>
   <div class="amt">৳${fmt(c.totalSales)}</div></div>`).join('')}
  <div class="splitrow total"><div><b>Total sales</b>
   <small>${d.invoiceCount} invoice(s) · ${fmt(d.totalQty)} pcs</small></div>
   <div class="amt">৳${fmt(d.totalSales)}</div></div></div>`:'';
 $('reportBox').innerHTML=splitHtml+`<div class="kpis">
  <div class="kpi"><b>${d.invoiceCount}</b><span>Invoices</span></div>
  <div class="kpi"><b>${fmt(d.totalQty)}</b><span>${PORTAL==='hulkenstein'?'Items bought':'Pieces sold'}</span></div>
  <div class="kpi"><b>৳${fmt(d.totalSales)}</b><span>${PORTAL==='hulkenstein'?'Total purchases':'Total sales'}</span></div></div>
  ${PORTAL==='hulkenstein'
   ?`<table><thead><tr><th>Item</th><th class="num">Qty</th><th class="num">Amount</th></tr></thead>
     <tbody>${d.books.map(b=>`<tr><td>${esc(b.name)}</td>
     <td class="num">${fmt(b.qty)}</td><td class="num">৳${fmt(b.amount)}</td></tr>`).join('')}</tbody></table>`
   :`<table><thead><tr><th>SL no</th><th>Book</th><th class="num">Pieces</th><th class="num">Amount</th></tr></thead>
     <tbody>${d.books.map(b=>`<tr><td>${esc(b.code)||'—'}</td><td>${esc(b.name)}</td>
     <td class="num">${fmt(b.qty)}</td><td class="num">৳${fmt(b.amount)}</td></tr>`).join('')}</tbody></table>`}`;}
function printInvoice(inv){
 if(PORTAL==='hulkenstein'){
  const rows=inv.items.map((i,ix)=>`<tr><td class="ctr">${ix+1}</td>
   <td>${esc(i.name)}</td>
   <td class="ctr">${fmt(i.qty>0?i.qty:1)}</td><td class="num">${fmt(i.rate)}</td>
   <td class="num">${fmt(i.qty>0?i.amount:i.rate)}</td></tr>`).join('');
  const pad='<tr><td>&nbsp;</td><td></td><td></td><td></td><td></td></tr>'
   .repeat(Math.max(0,12-inv.items.length));
  $('printArea').innerHTML=`<div class="h-memo"><img class="h-wm" src="/logo/hulkenstein.png" alt=""><div class="h-bar"></div>
  <div class="h-top"><img src="/logo/hulkenstein.png" alt="Hulkenstein">
  <div class="h-title"><h1>ORDER MEMO</h1>
  <div class="h-md"><b>Memo No:</b><span>${inv.memoNo}</span></div>
  <div class="h-md"><b>Date:</b><span>${inv.date}</span></div></div></div>
  <div class="h-rule"></div>
  <div class="h-line"><b>Name:</b><span>${esc(inv.name)}${inv.cell?' &nbsp;·&nbsp; Cell: '+esc(inv.cell):''}</span></div>
  <div class="h-line"><b>Address:</b><span>${esc(inv.address)}</span></div>
  <table><thead><tr><th style="width:8%">SL</th><th style="width:48%">DESCRIPTION</th>
  <th style="width:12%">QTY</th><th style="width:14%">RATE</th>
  <th style="width:18%">AMOUNT</th></tr></thead><tbody>${rows}${pad}</tbody></table>
  <div class="h-total"><div class="h-words"><b>In words:</b><span>${esc(inv.inWords)}</span></div>
  <div class="h-box"><div>TOTAL</div><div>${fmt(inv.total)}<small>${fmt(inv.totalQty)} items</small></div></div></div>
  <div class="h-rule" style="border-top:1px solid #7d8a80;margin-top:18px"></div>
  <div class="h-sign"><span>Receiver's Signature</span><span>Operations Head</span></div>
  <div class="h-rule"></div>
  <div class="h-foot"><div><b>Mobile:</b><span>${esc(HEADER.cell)}</span></div>
  <div><b>Address:</b><span>${esc(HEADER.address)}</span></div></div>
  <div class="h-bar"></div></div>`;
  window.print();return;}
 $('printArea').innerHTML=`<img class="p-wm" src="/logo/${PORTAL}.png" alt=""><div class="p-head"><img src="/logo/${PORTAL}.png" alt="">
 <h1>${esc(HEADER.title)}</h1>
 <p>${esc(HEADER.address)}</p>
 <p>Cell: ${esc(HEADER.cell)} · Email: ${esc(HEADER.email)} · Web: ${esc(HEADER.web)}</p></div>
 <div class="p-meta"><span><b>Memo No:</b> ${inv.memoNo}</span><span><b>Date:</b> ${inv.date}</span></div>
 <div class="p-cust"><b>Name:</b> ${esc(inv.name)}${inv.cell?' &nbsp; <b>Cell:</b> '+esc(inv.cell):''}
 ${inv.address?'<br><b>Address:</b> '+esc(inv.address):''}</div>
 <table><thead><tr><th>SL No</th><th>Particular</th><th class="num">Quantity</th>
 <th class="num">Rate</th><th class="num">Amount</th></tr></thead><tbody>
 ${inv.items.map(i=>`<tr><td>${esc(i.code)}</td><td>${esc(i.name)}</td>
 <td class="num">${fmt(i.qty>0?i.qty:1)}</td><td class="num">${fmt(i.rate)}</td>
 <td class="num">${fmt(i.qty>0?i.amount:i.rate)}</td></tr>`).join('')}
 <tr><td colspan="2"><b>Total</b></td><td class="num"><b>${fmt(inv.totalQty)}</b></td><td></td>
 <td class="num"><b>${fmt(inv.total)}</b></td></tr></tbody></table>
 <p class="p-words">In words: ${esc(inv.inWords)}</p>
 <div class="p-sign"><span>Customer signature</span><span>${esc(HEADER.sign)}</span></div>`;
 window.print();}
function switchTo(p){if(p&&p!==PORTAL)location.href='/login?portal='+p;}
let CATALOG=[],EDIT_BOOK=null;
async function renderBooks(){const d=await api('/api/catalog');CATALOG=d.catalog;
 const q=($('bookSearch').value||'').toLowerCase();
 const rows=CATALOG.filter(b=>!q||b.title.toLowerCase().includes(q)||(b.author||'').toLowerCase().includes(q)||(b.code||'').toLowerCase().includes(q));
 $('bookCount').textContent=CATALOG.length+' books · invoice price = your price below · cover price shown for reference';
 $('bookListBox').innerHTML=rows.length?rows.map(b=>`<div class="prow" data-id="${b.id}">
 <div><b>${esc(b.title)}</b><small>${esc(b.author||'')} · cover ৳${fmt(b.coverPrice)}</small></div>
 <input class="p-code" value="${esc(b.code||'')}" placeholder="SL code" aria-label="SL code" autocomplete="off">
 <input class="p-rate num" type="number" inputmode="decimal" step="any" min="0" value="${b.rate}" aria-label="Invoice price">
 <button class="btn ghost" onclick="savePriceRow(this)">Save</button></div>`).join('')
 :'<p style="color:var(--muted)">No books found.</p>';
 $('bookListBox').querySelectorAll('.prow b').forEach(el=>el.onclick=()=>{
  editBook(el.closest('.prow').dataset.id);});
 bulkPreview();}
function priceRowData(row){return{id:row.dataset.id,
 code:row.querySelector('.p-code').value.trim(),
 rate:parseFloat(row.querySelector('.p-rate').value)||0};}
async function savePriceRow(btn){const row=btn.closest('.prow');
 try{await api('/api/catalog/bulk',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({updates:[priceRowData(row)]})});
  msg('Price saved',true);await loadAll();renderBooks();}catch(e){msg(e.message);}}
async function saveAllPrices(){const updates=[];
 document.querySelectorAll('#bookListBox .prow').forEach(row=>{
  const b=CATALOG.find(x=>x.id===row.dataset.id);const u=priceRowData(row);
  if(b&&(u.rate!==b.rate||u.code!==(b.code||'')))updates.push(u);});
 if(!updates.length){msg('No price changes to save',true);return;}
 try{const d=await api('/api/catalog/bulk',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({updates})});
  msg(d.updated+' price(s) saved',true);await loadAll();renderBooks();}catch(e){msg(e.message);}}
function bulkPreview(){const el=$('bulkPrev');if(!el)return;
 const pct=parseFloat($('bulkPct').value);
 if(!CATALOG.length||isNaN(pct)){el.textContent='Type a percent to preview.';return;}
 const ex=CATALOG[0];
 el.textContent=CATALOG.length+' books at '+pct+'% of cover. Example: '+ex.title+
  ' cover ৳'+fmt(ex.coverPrice)+' → ৳'+fmt(Math.round(ex.coverPrice*pct)/100)+'.';}
async function applyBulk(){const pct=parseFloat($('bulkPct').value);
 if(isNaN(pct)||pct<0||pct>100){msg('Percent must be between 0 and 100');return;}
 if(!confirm('Set all '+CATALOG.length+' book prices to '+pct+'% of cover price?'))return;
 try{const d=await api('/api/catalog/bulk',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({percent:pct})});
  msg(d.updated+' book prices updated',true);await loadAll();renderBooks();}catch(e){msg(e.message);}}
function editBook(id){const b=CATALOG.find(x=>x.id===id);if(!b)return;EDIT_BOOK=b;
 $('bTitle').value=b.title;$('bAuthor').value=b.author||'';$('bCode').value=b.code||'';
 $('bRate').value=b.rate;$('btnDelBook').style.display='';window.scrollTo({top:document.body.scrollHeight,behavior:'smooth'});}
function clearBook(){EDIT_BOOK=null;$('bTitle').value=$('bAuthor').value=$('bCode').value=$('bRate').value='';
 $('btnDelBook').style.display='none';}
async function saveBook(){try{await api('/api/catalog',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({id:EDIT_BOOK?EDIT_BOOK.id:'',title:$('bTitle').value,author:$('bAuthor').value,
 code:$('bCode').value,rate:$('bRate').value,
 coverPrice:EDIT_BOOK?EDIT_BOOK.coverPrice:$('bRate').value,
 sellingPrice:EDIT_BOOK?EDIT_BOOK.sellingPrice:$('bRate').value,
 source:EDIT_BOOK?EDIT_BOOK.source:'manual'})});
 msg('Book saved',true);clearBook();await loadAll();renderBooks();}catch(e){msg(e.message);}}
async function delBook(){if(!EDIT_BOOK)return;
 if(!confirm('Delete this book from catalog?'))return;
 try{await api('/api/catalog/'+EDIT_BOOK.id,{method:'DELETE'});
 msg('Book deleted',true);clearBook();await loadAll();renderBooks();}catch(e){msg(e.message);}}
let AUDIT=[];
async function renderHistory(){const d=await api('/api/audit');AUDIT=d.audit;
 const pf=$('hPortal').value,af=$('hAction').value,q=($('hSearch').value||'').toLowerCase();
 const rows=AUDIT.filter(a=>(!pf||a.portal===pf)&&(!af||a.action.startsWith(af))&&
  (!q||(a.user+' '+a.memoNo+' '+a.customer+' '+a.detail).toLowerCase().includes(q)));
 $('historyBox').innerHTML=rows.length?rows.map(a=>{
  const when=new Date(a.ts).toLocaleString('en-GB',{timeZone:'Asia/Dhaka',
   day:'2-digit',month:'short',year:'numeric',hour:'numeric',minute:'2-digit',hour12:true});
  const label={'invoice created':'Invoice created','invoice edited':'Invoice edited',
   'invoice deleted':'Invoice deleted'}[a.action]||a.action;
  return `<div class="inv" style="cursor:default"><div><b>${esc(label)}</b>${a.memoNo?' · Memo '+esc(String(a.memoNo)):''}
  <small>${esc(a.user)} (${esc(a.role)}) · ${esc(a.portal)} · ${when}</small>
  ${a.customer?`<small>${esc(a.customer)}</small>`:''}${a.detail?`<small>${esc(a.detail)}</small>`:''}</div>
  <div class="amt">${a.total!==''&&a.total!=null?'৳'+fmt(parseFloat(a.total)||0):''}</div></div>`;}).join('')
 :'<p style="color:var(--muted)">No history yet. New invoice activity will appear here.</p>';}
let USERS=[];
async function renderUsers(){const d=await api('/api/users');USERS=d.users;
 $('userList').innerHTML=d.users.map((u,ix)=>`<div class="inv" tabindex="0" role="button" onkeydown="if(event.key==='Enter')this.click()" onclick="editUser(${ix})">
 <div><b>${esc(u.username)}</b> · ${u.role}<small>${u.portals.join(', ')}${u.active?'':' · disabled'}</small></div>
 <div class="amt"><small>tap to edit</small></div></div>`).join('');}
function newUser(){$('userForm').style.display='';$('userFormTitle').textContent='Create account';
 $('btnSaveUser').textContent='Create account';$('btnDelUser').style.display='none';
 $('uName').value=$('uPass').value='';$('uName').disabled=false;$('uRole').value='user';
 $('uQna').checked=true;$('uHulk').checked=false;$('uActive').checked=true;$('uName').focus();}
function hideUserForm(){$('userForm').style.display='none';}
async function delUser(){const name=$('uName').value.trim();if(!name)return;
 if(!confirm('Delete account '+name+'? This cannot be undone.'))return;
 try{await api('/api/users/'+encodeURIComponent(name),{method:'DELETE'});
 msg('Account deleted',true);hideUserForm();renderUsers();}catch(e){msg(e.message);}}
function editUser(ix){const u=USERS[ix];if(!u)return;$('userForm').style.display='';
 $('userFormTitle').textContent='Edit account';$('btnSaveUser').textContent='Save changes';
 $('btnDelUser').style.display='';$('uName').value=u.username;$('uName').disabled=true;$('uPass').value='';$('uRole').value=u.role;
 $('uQna').checked=u.portals.includes('qna');$('uHulk').checked=u.portals.includes('hulkenstein');$('uActive').checked=u.active;}
async function saveUser(){const portals=[];if($('uQna').checked)portals.push('qna');
 if($('uHulk').checked)portals.push('hulkenstein');
 try{await api('/api/users',{method:'POST',headers:{'Content-Type':'application/json'},
  body:JSON.stringify({username:$('uName').value.trim(),password:$('uPass').value,
  role:$('uRole').value,portals,active:$('uActive').checked})});
  msg('Account saved',true);hideUserForm();renderUsers();}catch(e){msg(e.message);}}
function fillSettings(){$('sTitle').value=HEADER.title;$('sAddr').value=HEADER.address;
 $('sCell').value=HEADER.cell;$('sEmail').value=HEADER.email;$('sWeb').value=HEADER.web;$('sSign').value=HEADER.sign;}
async function saveSettings(){try{const d=await api('/api/settings',{method:'POST',
 headers:{'Content-Type':'application/json'},body:JSON.stringify({portal:PORTAL,title:$('sTitle').value,
 address:$('sAddr').value,cell:$('sCell').value,email:$('sEmail').value,web:$('sWeb').value,sign:$('sSign').value})});
 HEADER=d.portal;applyHeader();msg('Header saved',true);}catch(e){msg(e.message);}}
function applyHeader(){document.body.dataset.portal=PORTAL;
 $('hLogo').src='/logo/'+PORTAL+'.png';$('hLogo').alt=HEADER.name+' logo';
 $('hTitle').textContent=HEADER.name;
 $('hAddr').textContent=HEADER.address+' · Cell '+HEADER.cell;
 $('hContact').textContent=HEADER.email+' · '+HEADER.web;
 $('who').textContent=ME.username;$('whoRole').textContent=ME.role;
 const names={qna:'QNA Publication',hulkenstein:'Hulkenstein'};
 $('portalSwitch').innerHTML=ME.portals.map(p=>
  `<option value="${p}"${p===PORTAL?' selected':''}>${names[p]||p}</option>`).join('');
 $('portalSwitch').style.display=ME.portals.length>1?'':'none';
 $('fCategory').style.display=PORTAL==='hulkenstein'?'none':'';
 $('imgBox').style.display=PORTAL==='hulkenstein'?'':'none';
 $('fNameLabel').textContent=PORTAL==='hulkenstein'?'Name':'Customer';
 if(PORTAL==='hulkenstein'){$('fName').style.display='';
  $('tabReport').textContent='Item report';
  $('ovSalesLabel').textContent='Purchases this month';
  $('ovPcsLabel').textContent='Items this month';
  $('ovChartTitle').textContent='Last 14 days purchases';
  $('ovChartNote').textContent='No purchases in the last 14 days.';
  $('itemsLabel').textContent='Items';
  $('addBtn').textContent='+ Add item';
  $('itemsHead').innerHTML='<th>Description</th><th style="width:12%">Qty</th><th style="width:16%">Rate</th><th style="width:18%" class="num">Amount</th><th></th>';
 }}
(async()=>{try{ME=await api('/api/me');PORTAL=ME.portal;HEADER=ME.header;
 if(ME.role==='admin'){$('tabUsers').style.display='';$('tabSettings').style.display='';$('tabHistory').style.display='';
  if(PORTAL==='qna')$('tabBooks').style.display='';}
 if(ME.role!=='admin')$('btnDel').remove();
 applyHeader();await loadAll();resetForm();renderOverview();}catch(e){msg(e.message);}})();
</script></body></html>"""


LOGIN = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Invoice Portal — Login</title>
<style>@font-face{font-family:"Kalpurush";src:url("/font/kalpurush.woff2") format("woff2");font-weight:400 700;font-display:swap}
body{margin:0;background:#0b0d0c;color:#f2f4f2;font:15px/1.5 -apple-system,"Segoe UI",Roboto,Arial,"Kalpurush",sans-serif}
.box{max-width:380px;margin:10vh auto;padding:24px}h1{font-size:24px;margin:0 0 4px}
p{color:#8a938d;margin:0 0 16px}.portal{display:block;width:100%;text-align:left;padding:16px;margin:0 0 10px;
border:1px solid rgba(255,255,255,.1);border-radius:14px;background:#141716;color:#f2f4f2;font:inherit;cursor:pointer;min-height:56px}
.portal b{font-size:17px}.portal small{display:block;color:#8a938d}
.portal{display:flex;gap:14px;align-items:center}
.portal img{height:48px;width:72px;object-fit:contain;background:#fff;border-radius:6px;padding:3px}
input{font-size:16px}
button.go{cursor:pointer}button.go:active{transform:scale(.99)}
.portal:focus-visible,input:focus,button.go:focus-visible{outline:2px solid #22c55e;outline-offset:2px}
.portal.on{border-color:#22c55e;outline:2px solid #22c55e}
input{width:100%;box-sizing:border-box;padding:14px;margin:0 0 10px;border:1px solid rgba(255,255,255,.14);
border-radius:10px;background:#141716;color:#f2f4f2;font:inherit;min-height:52px}
button.go{width:100%;padding:14px;border:0;border-radius:10px;background:#22c55e;color:#06130a;
font:inherit;font-weight:600;min-height:52px}.err{color:#f87171;min-height:22px}
footer{color:#8a938d;font-size:12.5px;margin-top:28px}</style></head>
<body><div class="box"><h1 style="font-size:32px">Welcome back</h1><p>Which portal do you want to log into?</p>
<button class="portal" id="p-qna" onclick="pick('qna')"><img src="/logo/qna.png" alt="QNA Publication logo"><span><b>QNA Publication</b><small>Book invoices and memo</small></span></button>
<button class="portal" id="p-hulkenstein" onclick="pick('hulkenstein')"><img src="/logo/hulkenstein.png" alt="Hulkenstein logo"><span><b>Hulkenstein</b><small>Office purchase memo</small></span></button>
<form id="f" style="display:none;margin-top:18px">
<input id="u" placeholder="Username" autocomplete="username">
<input id="pw" type="password" placeholder="Password" autocomplete="current-password">
<button class="go">Log in</button></form>
<p class="err" id="err"></p>
<footer><b style="color:#b7beb9">Invoice portal system · by Apon</b></footer></div>
<script>
let PORTAL=null;
const pre=new URLSearchParams(location.search).get('portal');
if(pre==='qna'||pre==='hulkenstein')pick(pre);
function pick(p){PORTAL=p;document.querySelectorAll('.portal').forEach(b=>b.classList.remove('on'));
 document.getElementById('p-'+p).classList.add('on');
 document.getElementById('f').style.display='';document.getElementById('u').focus();}
document.getElementById('f').addEventListener('submit',async e=>{e.preventDefault();
 const r=await fetch('/login',{method:'POST',headers:{'Content-Type':'application/json'},
 body:JSON.stringify({portal:PORTAL,username:document.getElementById('u').value.trim(),
 password:document.getElementById('pw').value})});
 if(r.ok)location.href='/';
 else{const d=await r.json().catch(()=>({}));
  document.getElementById('err').textContent=d.error||'Login failed';}});
</script></body></html>"""

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send_body(self, code, body, ctype="application/json", extra=None):
        b = body.encode() if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        for k, v in (extra or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)
    def json(self, code, obj, extra=None):
        self.send_body(code, json.dumps(obj, ensure_ascii=False), extra=extra)
    def read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")
    def session_user(self):
        s = read_session(self)
        if not s: return None, None
        u = STORE.get_user(s["u"])
        if not u or not u["active"] or s["p"] not in u["portals"]: return None, None
        return u, s["p"]
    def require(self, admin=False, portal=None):
        u, p = self.session_user()
        if not u:
            self.json(401, {"error": "login required"}); return None, None
        if portal and portal not in u["portals"]:
            self.json(403, {"error": "no access to this portal"}); return None, None
        if admin and u["role"] != "admin":
            self.json(403, {"error": "admin only"}); return None, None
        return u, p
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/healthz": return self.json(200, {"ok": True, "store": STORE.kind})
        if u.path in ("/logo/qna.png", "/logo/hulkenstein.png"):
            import os
            f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets",
                             u.path.rsplit("/", 1)[-1])
            try:
                with open(f, "rb") as fh: data = fh.read()
            except OSError:
                return self.json(404, {"error": "logo not found"})
            return self.send_body(200, data, "image/png",
                                  {"Cache-Control": "public, max-age=86400"})
        if u.path == "/font/kalpurush.woff2":
            import os
            f = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets",
                             "kalpurush.woff2")
            try:
                with open(f, "rb") as fh: data = fh.read()
            except OSError:
                return self.json(404, {"error": "font not found"})
            return self.send_body(200, data, "font/woff2",
                                  {"Cache-Control": "public, max-age=31536000, immutable"})
        if u.path == "/login":
            return self.send_body(200, LOGIN, "text/html; charset=utf-8")
        if u.path == "/logout":
            return self.send_body(302, "", "text/html",
                {"Location": "/login", "Set-Cookie": "portal=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"})
        user, portal = self.session_user()
        if not user:
            if u.path.startswith("/api/"): return self.json(401, {"error": "login required"})
            return self.send_body(302, "", "text/html", {"Location": "/login"})
        if u.path == "/":
            return self.send_body(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/me":
            return self.json(200, {"username": user["username"], "role": user["role"],
                                   "portal": portal, "portals": user["portals"],
                                   "header": STORE.portals()[portal]})
        if u.path == "/api/users":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            return self.json(200, {"users": STORE.list_users()})
        if u.path == "/api/audit":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            return self.json(200, {"audit": STORE.audit()})
        if u.path == "/api/catalog":
            if "qna" not in user["portals"]:
                return self.json(403, {"error": "no access to this portal"})
            return self.json(200, {"catalog": STORE.catalog()})
        if u.path in ("/api/invoices", "/api/report"):
            portal = q.get("portal", [portal])[0]
            if portal not in user["portals"]:
                return self.json(403, {"error": "no access to this portal"})
            invs = STORE.invoices(portal)
            if u.path == "/api/invoices":
                books = {}
                if portal == "qna":
                    for c in STORE.catalog():
                        books[norm_title(c["title"])] = {
                            "code": c.get("code", ""), "name": c["title"],
                            "rate": c["rate"], "author": c.get("author", ""),
                            "catalogId": c.get("id", "")}
                for inv in sorted(invs, key=lambda i: i["memoNo"]):
                    for it in inv["items"]:
                        if norm_title(it["name"]) not in books:
                            books[norm_title(it["name"])] = {
                                "code": it["code"], "name": it["name"],
                                "rate": it["rate"]}
                return self.json(200, {"invoices": invs, "portal": portal,
                    "books": sorted(books.values(), key=lambda b: (b["code"], b["name"]))})
            frm = q.get("from", [""])[0]; to = q.get("to", [""])[0]
            sel = [i for i in invs if (not frm or i["date"] >= frm) and (not to or i["date"] <= to)]
            agg = {}
            for inv in sel:
                for it in inv["items"]:
                    k = (it["code"], it["name"])
                    a = agg.setdefault(k, {"code": it["code"], "name": it["name"], "qty": 0, "amount": 0})
                    a["qty"] += it["qty"]; a["amount"] = round(a["amount"] + it["amount"], 2)
            customers = []
            for cat in ("rokomari", "nupur", "others"):
                rows = [i for i in sel
                        if (i.get("customerCategory") or infer_category(i.get("name", ""))) == cat]
                customers.append({"category": cat, "label": CUSTOMER_CATEGORIES[cat],
                    "invoiceCount": len(rows),
                    "totalQty": sum(i["totalQty"] for i in rows),
                    "totalSales": round(sum(i["total"] for i in rows), 2)})
            return self.json(200, {"invoiceCount": len(sel),
                "totalQty": sum(i["totalQty"] for i in sel),
                "totalSales": round(sum(i["total"] for i in sel), 2),
                "customers": customers,
                "books": sorted(agg.values(), key=lambda b: -b["qty"])})
        return self.json(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/login":
            try: body = self.read_json()
            except Exception: body = {}
            portal = str(body.get("portal", "")); username = str(body.get("username", "")).strip()
            password = str(body.get("password", ""))
            key = username + "|" + self.client_address[0]
            if locked(key):
                return self.json(429, {"error": "Too many wrong tries. Wait 10 minutes."})
            user = STORE.get_user(username) if username else None
            if (not user or not user["active"] or portal not in PORTALS
                    or portal not in user["portals"] or not check_pw(password, user["pw"])):
                note_fail(key)
                return self.json(401, {"error": "Wrong username, password, or no access to this portal."})
            clear_fail(key)
            try: STORE.add_audit(audit_entry(user, portal, "login"))
            except Exception: pass
            cookie = make_session(username, portal)
            return self.json(200, {"ok": True, "portal": portal},
                {"Set-Cookie": f"portal={cookie}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax"})
        user, portal = self.session_user()
        if not user: return self.json(401, {"error": "login required"})
        body = self.read_json()
        if u.path == "/api/users":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            username = str(body.get("username", "")).strip()
            portals = [p for p in body.get("portals", []) if p in PORTALS]
            if not username or not portals:
                return self.json(400, {"error": "Username and at least one portal are required"})
            existing = STORE.get_user(username)
            if not existing and not body.get("password"):
                return self.json(400, {"error": "New user needs a password"})
            rec = {"username": username,
                   "role": "admin" if body.get("role") == "admin" else "user",
                   "portals": portals, "active": bool(body.get("active", True))}
            if body.get("password"): rec["pw"] = hash_pw(str(body["password"]))
            STORE.upsert_user(rec)
            try: STORE.add_audit(audit_entry(user, portal,
                "user created" if not existing else "user updated", detail=username+" ("+rec["role"]+")"))
            except Exception: pass
            return self.json(200, {"ok": True})
        if u.path == "/api/settings":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            pid = str(body.get("portal", ""))
            if pid not in PORTALS: return self.json(400, {"error": "unknown portal"})
            fields = {k: str(body.get(k, "")).strip()
                      for k in ("title", "address", "cell", "email", "web", "sign")}
            return self.json(200, {"portal": STORE.set_portal(pid, fields)})
        if u.path == "/api/catalog/bulk":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            try:
                if body.get("percent") is not None:
                    pct = float(body["percent"])
                    if pct < 0 or pct > 100: raise ValueError("Percent must be 0-100")
                    r = STORE.bulk_catalog(percent=pct)
                    try: STORE.add_audit(audit_entry(user, "qna", "price changed",
                        detail=f"All {r['updated']} book prices set to {pct}% of cover"))
                    except Exception: pass
                    return self.json(200, r)
                updates = [{"id": str(x["id"]), "code": str(x.get("code", "")).strip(),
                            "rate": float(x["rate"])} for x in body.get("updates", [])]
                if any(x["rate"] < 0 for x in updates): raise ValueError("Price cannot be negative")
                r = STORE.bulk_catalog(updates=updates)
                try: STORE.add_audit(audit_entry(user, "qna", "price changed",
                    detail=f"{r['updated']} book price(s) updated"))
                except Exception: pass
                return self.json(200, r)
            except Exception as e: return self.json(400, {"error": str(e)})
        if u.path == "/api/catalog":
            if user["role"] != "admin": return self.json(403, {"error": "admin only"})
            title = str(body.get("title", "")).strip()
            if not title: return self.json(400, {"error": "Book name is required"})
            try: rate = float(body.get("rate") or 0)
            except Exception: return self.json(400, {"error": "Rate must be a number"})
            entry = {"id": str(body.get("id") or uuid.uuid4().hex[:12]),
                     "code": str(body.get("code", "")).strip(), "title": title,
                     "author": str(body.get("author", "")).strip(), "rate": rate,
                     "coverPrice": float(body.get("coverPrice") or rate),
                     "sellingPrice": float(body.get("sellingPrice") or rate),
                     "source": str(body.get("source", "manual"))}
            try:
                book = STORE.upsert_catalog(entry)
                try: STORE.add_audit(audit_entry(user, "qna", "price changed",
                    customer=entry["title"], total=entry["rate"], detail="Book saved in price list"))
                except Exception: pass
                return self.json(200, {"book": book})
            except ValueError as e: return self.json(400, {"error": str(e)})
        if u.path == "/api/invoices":
            pid = str(body.get("portal", portal))
            if pid not in user["portals"]:
                return self.json(403, {"error": "no access to this portal"})
            try:
                inv = clean_invoice(body, pid)
                inv["createdBy"] = user["username"]
                import datetime as _dt
                inv["createdAt"] = _dt.datetime.now(_dt.timezone.utc).isoformat()
                saved = STORE.add_invoice(inv)
                try: STORE.add_audit(audit_entry(user, pid, "invoice created",
                    saved["memoNo"], saved["name"], saved["total"],
                    f"{len(saved['items'])} line(s), {saved['totalQty']} pcs/items" + (" · image attached" if saved.get("image") else "")))
                except Exception: pass
                return self.json(201, {"invoice": saved})
            except Exception as e: return self.json(400, {"error": str(e)})
        return self.json(404, {"error": "not found"})
    def do_PUT(self):
        user, portal = self.session_user()
        if not user: return self.json(401, {"error": "login required"})
        iid = urlparse(self.path).path.rsplit("/", 1)[-1]
        body = self.read_json(); pid = str(body.get("portal", portal))
        if pid not in user["portals"]:
            return self.json(403, {"error": "no access to this portal"})
        try:
            old = next((i for i in STORE.invoices(pid) if i["id"] == iid), None)
            inv = clean_invoice(body, pid, existing_id=iid)
            if old:
                inv["createdBy"] = old.get("createdBy", "")
                inv["createdAt"] = old.get("createdAt", "")
            inv["updatedBy"] = user["username"]
            saved = STORE.update_invoice(inv)
            detail = f"Total ৳{old['total'] if old else '?'} → ৳{saved['total']}"
            old_cat = (old.get("customerCategory") or infer_category(old.get("name", ""))) if old else ""
            if old and old_cat != saved.get("customerCategory"):
                detail += (f" · Category {CUSTOMER_CATEGORIES.get(old_cat, old_cat)}"
                           f" → {CUSTOMER_CATEGORIES.get(saved['customerCategory'], saved['customerCategory'])}")
            if old and bool(old.get("image")) != bool(saved.get("image")):
                detail += " · image " + ("added" if saved.get("image") else "removed")
            elif old and saved.get("image") and old.get("image") != saved.get("image"):
                detail += " · image replaced"
            try: STORE.add_audit(audit_entry(user, pid, "invoice edited",
                saved["memoNo"], saved["name"], saved["total"], detail))
            except Exception: pass
            return self.json(200, {"invoice": saved})
        except KeyError as e: return self.json(404, {"error": str(e)})
        except Exception as e: return self.json(400, {"error": str(e)})
    def do_DELETE(self):
        user, portal = self.session_user()
        if not user: return self.json(401, {"error": "login required"})
        if user["role"] != "admin":
            return self.json(403, {"error": "Only admin can delete invoices"})
        iid = urlparse(self.path).path.rsplit("/", 1)[-1]
        if urlparse(self.path).path.startswith("/api/users/"):
            from urllib.parse import unquote
            name = unquote(iid)
            if name == user["username"]:
                return self.json(400, {"error": "You cannot delete your own account"})
            try:
                r = STORE.delete_user(name)
                try: STORE.add_audit(audit_entry(user, portal, "user deleted", detail=name))
                except Exception: pass
                return self.json(200, r)
            except KeyError as e: return self.json(404, {"error": str(e)})
        if urlparse(self.path).path.startswith("/api/catalog/"):
            try:
                r = STORE.delete_catalog(iid)
                try: STORE.add_audit(audit_entry(user, "qna", "price changed", detail="Book deleted from price list"))
                except Exception: pass
                return self.json(200, r)
            except KeyError as e: return self.json(404, {"error": str(e)})
        pid = parse_qs(urlparse(self.path).query).get("portal", [portal])[0]
        if pid not in user["portals"]:
            return self.json(403, {"error": "no access to this portal"})
        old = next((i for i in STORE.invoices(pid) if i["id"] == iid), None)
        try:
            r = STORE.delete_invoice(pid, iid)
            if old:
                try: STORE.add_audit(audit_entry(user, pid, "invoice deleted",
                    old["memoNo"], old["name"], old["total"],
                    f"Deleted snapshot: {len(old['items'])} line(s), {old['totalQty']} pcs/items, date {old['date']}, created by {old.get('createdBy') or 'unknown'}"))
                except Exception: pass
            return self.json(200, r)
        except KeyError as e: return self.json(404, {"error": str(e)})

if __name__ == "__main__":
    STORE.init()
    print(f"invoice-portal on :{PORT} store={STORE.kind}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
