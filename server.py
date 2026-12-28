#!/usr/bin/env python3
"""QNA Publication invoicing. Python stdlib only.
Data store: private GitHub repo invoices.json via Contents API (durable),
falls back to local data.json when GITHUB_TOKEN/DATA_REPO are not set."""
import base64, hashlib, hmac, json, os, threading, time, urllib.request, urllib.error, uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

PIN = os.environ.get("APP_PIN", "")
GH_TOKEN = os.environ.get("GITHUB_TOKEN", "")
DATA_REPO = os.environ.get("DATA_REPO", "")  # owner/repo
PORT = int(os.environ.get("PORT", "8000"))
LOCK = threading.Lock()
_cache = {"data": None, "sha": None, "at": 0}

# ---------- storage ----------
def gh(method, path, body=None):
    req = urllib.request.Request("https://api.github.com" + path,
        data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={"Authorization": "Bearer " + GH_TOKEN, "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json", "User-Agent": "qna-invoice"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.status, json.loads(r.read() or b"{}")

def load(force=False):
    if _cache["data"] is not None and not force and time.time() - _cache["at"] < 20:
        return _cache["data"]
    if GH_TOKEN and DATA_REPO:
        try:
            _, d = gh("GET", f"/repos/{DATA_REPO}/contents/invoices.json")
            data = json.loads(base64.b64decode(d["content"]).decode())
            _cache.update(data=data, sha=d["sha"], at=time.time())
            return data
        except urllib.error.HTTPError as e:
            if e.code == 404:
                _cache.update(data={"invoices": []}, sha=None, at=time.time())
                return _cache["data"]
            raise
    try:
        with open(os.path.join(os.path.dirname(__file__), "data.json")) as f:
            data = json.load(f)
    except Exception:
        data = {"invoices": []}
    _cache.update(data=data, sha=None, at=time.time())
    return data

def save(data):
    if GH_TOKEN and DATA_REPO:
        body = {"message": "invoice update",
                "content": base64.b64encode(json.dumps(data, ensure_ascii=False, indent=1).encode()).decode()}
        if _cache["sha"]:
            body["sha"] = _cache["sha"]
        _, d = gh("PUT", f"/repos/{DATA_REPO}/contents/invoices.json", body)
        _cache.update(data=data, sha=d["content"]["sha"], at=time.time())
    else:
        with open(os.path.join(os.path.dirname(__file__), "data.json"), "w") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        _cache.update(data=data, at=time.time())

def mutate(fn):
    """fn(data) -> result. Retries on GitHub sha conflict."""
    with LOCK:
        for attempt in range(4):
            data = json.loads(json.dumps(load(force=attempt > 0)))
            result = fn(data)
            try:
                save(data)
                return result
            except urllib.error.HTTPError as e:
                if e.code in (409, 422) and attempt < 3:
                    continue
                raise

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

def clean_invoice(raw, existing_id=None):
    items = []
    for it in raw.get("items", []):
        qty = float(it.get("qty") or 0); rate = float(it.get("rate") or 0)
        name = str(it.get("name", "")).strip(); code = str(it.get("code", "")).strip()
        if not name and qty == 0: continue
        items.append({"code": code, "name": name, "qty": qty, "rate": rate,
                      "amount": round(qty * rate, 2)})
    if not items: raise ValueError("Add at least one book line")
    total_qty = sum(i["qty"] for i in items)
    total = round(sum(i["amount"] for i in items), 2)
    return {"id": existing_id or uuid.uuid4().hex[:12],
            "memoNo": int(raw["memoNo"]), "date": str(raw["date"]),
            "name": str(raw.get("name", "")).strip(), "cell": str(raw.get("cell", "")).strip(),
            "address": str(raw.get("address", "")).strip(), "items": items,
            "totalQty": total_qty, "total": total, "inWords": in_words(total)}

def auth_ok(handler):
    if not PIN: return True
    for part in handler.headers.get("Cookie", "").split(";"):
        if "=" in part:
            k, v = part.strip().split("=", 1)
            if k == "qna" and hmac.compare_digest(v, hashlib.sha256(("qna:" + PIN).encode()).hexdigest()):
                return True
    return False

# ---------- page ----------
PAGE = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>QNA Publication — Invoice</title>
<style>
:root{--bg:#f7f4ee;--card:#fdfbf7;--raised:#efe9df;--ink:#1f1b16;--ink2:#5e554a;--muted:#7b7266;
--line:rgba(31,27,22,.12);--accent:#1d5c3f;--accent-ink:#fff;--danger:#b3261e;--r:10px}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.5 -apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
.wrap{max-width:880px;margin:0 auto;padding:16px 16px 64px}
header{padding:20px 0 14px;border-bottom:2px solid var(--ink)}
header h1{font-size:26px;margin:0;font-weight:600;letter-spacing:.01em}
header p{margin:2px 0 0;color:var(--ink2);font-size:13.5px}
nav{display:flex;gap:4px;margin:16px 0}
nav button{flex:1;padding:12px 8px;border:1px solid var(--line);background:var(--card);
border-radius:var(--r);font:inherit;font-weight:500;color:var(--ink2);cursor:pointer;min-height:48px}
nav button.on{background:var(--ink);color:#fff;border-color:var(--ink)}
label{display:block;font-size:13px;color:var(--ink2);margin:12px 0 4px}
input,textarea{width:100%;padding:12px;border:1px solid var(--line);border-radius:var(--r);
background:var(--card);font:inherit;color:var(--ink);min-height:48px}
input:focus,textarea:focus{outline:2px solid var(--accent);outline-offset:1px}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:0 16px}
@media(max-width:560px){.grid{grid-template-columns:1fr}}
table{width:100%;border-collapse:collapse;margin-top:8px}
th{font-size:12.5px;font-weight:500;color:var(--muted);text-align:left;padding:8px 6px;border-bottom:1px solid var(--line)}
td{padding:6px;vertical-align:top}td input{padding:10px 8px;min-height:44px}
.num{text-align:right;font-variant-numeric:tabular-nums}
td.amt{padding-top:16px;font-weight:500}
.del{background:none;border:0;color:var(--danger);font-size:20px;cursor:pointer;padding:10px 4px}
.btn{display:inline-block;padding:13px 20px;border-radius:var(--r);border:1px solid var(--ink);
background:var(--ink);color:#fff;font:inherit;font-weight:500;cursor:pointer;min-height:50px}
.btn.ghost{background:var(--card);color:var(--ink);border-color:var(--line)}
.btn.green{background:var(--accent);border-color:var(--accent)}
.btn:active{transform:scale(.98)}
.row{display:flex;gap:10px;flex-wrap:wrap;margin-top:20px}
.totals{margin-top:20px;border-top:2px solid var(--ink);padding-top:12px}
.totals .big{font-size:24px;font-weight:600;font-variant-numeric:tabular-nums}
.totals p{margin:4px 0;color:var(--ink2)}
.inv{display:flex;justify-content:space-between;gap:12px;padding:14px 4px;border-bottom:1px solid var(--line);cursor:pointer}
.inv b{font-weight:600}.inv small{color:var(--muted);display:block}
.inv .amt{font-weight:600;font-variant-numeric:tabular-nums;text-align:right}
.inv .amt small{font-weight:400}
.msg{padding:12px;border-radius:var(--r);margin:12px 0;display:none}
.msg.err{display:block;background:#fbeae8;color:var(--danger)}
.msg.ok{display:block;background:#e5f0e9;color:var(--accent)}
footer{margin-top:40px;color:var(--muted);font-size:12.5px;border-top:1px solid var(--line);padding-top:12px}
#printArea{display:none}
@media print{
 body>*{display:none!important}
 #printArea{display:block!important;color:#000;font:14px/1.5 Georgia,"Times New Roman",serif}
 @page{size:A4;margin:14mm}
 .p-head{text-align:center;border-bottom:2.5px solid #000;padding-bottom:8px}
 .p-head h1{font-size:28px;margin:0;letter-spacing:.04em}
 .p-head p{margin:1px 0;font-size:12.5px}
 .p-meta{display:flex;justify-content:space-between;margin:14px 0 4px;font-size:14px}
 .p-cust{margin:6px 0 12px}
 #printArea table{width:100%;border-collapse:collapse}
 #printArea th,#printArea td{border:1px solid #444;padding:6px 8px;font-size:13.5px}
 #printArea .num{text-align:right}
 .p-words{margin-top:14px;font-style:italic}
 .p-sign{display:flex;justify-content:space-between;margin-top:64px;font-size:13px}
 .p-sign span{border-top:1px solid #000;padding-top:4px;width:200px;text-align:center}
}
</style></head><body><div class="wrap">
<header><h1>QNA Publication</h1>
<p>15 Dhakeshwari Road, Lalbag, Dhaka · Cell 01787852989</p>
<p>QNAPUBLICATIONS@GMAIL.COM · WWW.HULKENSTEIN.COM/QNAPUBLICATION</p></header>
<nav>
<button id="tabNew" class="on" onclick="show('new')">New invoice</button>
<button id="tabList" onclick="show('list')">Invoices</button>
<button id="tabReport" onclick="show('report')">Book report</button>
</nav>
<div id="msg" class="msg"></div>

<section id="viewNew">
<div class="grid">
<div><label>Memo no</label><input id="fMemo" type="number" inputmode="numeric"></div>
<div><label>Date</label><input id="fDate" type="date"></div>
<div><label>Name</label><input id="fName" autocomplete="off"></div>
<div><label>Cell</label><input id="fCell" inputmode="tel" autocomplete="off"></div>
</div>
<label>Address</label><input id="fAddr" autocomplete="off">
<label style="margin-top:20px">Books</label>
<table><thead><tr><th style="width:17%">SL no</th><th>Particular</th>
<th style="width:15%">Qty</th><th style="width:17%">Rate</th><th style="width:17%" class="num">Amount</th><th></th></tr></thead>
<tbody id="items"></tbody></table>
<datalist id="bookList"></datalist>
<div class="row"><button class="btn ghost" onclick="addRow()">+ Add book</button></div>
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

<footer>QNA Publication invoice system · Design system: unslop by @heydamir</footer>
</div>
<div id="printArea"></div>
<script>
let INVOICES=[],BOOKS=[],EDIT_ID=null;
const $=id=>document.getElementById(id);
const fmt=n=>Number(n).toLocaleString('en-IN',{maximumFractionDigits:2});
function msg(t,ok){const m=$('msg');m.textContent=t;m.className='msg '+(ok?'ok':'err');
 if(ok)setTimeout(()=>m.className='msg',3500);window.scrollTo({top:0,behavior:'smooth'});}
async function api(path,opt){const r=await fetch(path,opt);
 if(r.status===401){location.href='/login';throw new Error('login');}
 const d=await r.json();if(!r.ok)throw new Error(d.error||'Something went wrong');return d;}
async function loadAll(){const d=await api('/api/invoices');INVOICES=d.invoices;BOOKS=d.books;
 $('bookList').innerHTML=BOOKS.map(b=>`<option value="${esc(b.code)}">${esc(b.name)} — ৳${b.rate}</option>`).join('');}
function esc(s){return String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));}
function show(v){['new','list','report'].forEach(x=>{
 $('view'+x[0].toUpperCase()+x.slice(1)).style.display=x===v?'':'none';
 $('tab'+x[0].toUpperCase()+x.slice(1)).classList.toggle('on',x===v);});
 if(v==='list')renderList();if(v==='report')renderReport();}
function addRow(it={}){const tr=document.createElement('tr');
 tr.innerHTML=`<td><input class="c-code" list="bookList" value="${esc(it.code||'')}" autocomplete="off"></td>
 <td><input class="c-name" value="${esc(it.name||'')}" autocomplete="off"></td>
 <td><input class="c-qty num" type="number" inputmode="decimal" value="${it.qty??''}"></td>
 <td><input class="c-rate num" type="number" inputmode="decimal" step="any" value="${it.rate??''}"></td>
 <td class="amt num">0</td><td><button class="del" title="Remove line">×</button></td>`;
 tr.querySelector('.del').onclick=()=>{tr.remove();calc();};
 tr.querySelector('.c-code').addEventListener('change',e=>{
   const b=BOOKS.find(x=>x.code===e.target.value.trim());
   if(b){tr.querySelector('.c-name').value=b.name;tr.querySelector('.c-rate').value=b.rate;calc();}});
 tr.querySelectorAll('input').forEach(i=>i.addEventListener('input',calc));
 $('items').appendChild(tr);calc();}
function readItems(){return [...$('items').rows].map(tr=>({
 code:tr.querySelector('.c-code').value.trim(),name:tr.querySelector('.c-name').value.trim(),
 qty:parseFloat(tr.querySelector('.c-qty').value)||0,
 rate:parseFloat(tr.querySelector('.c-rate').value)||0})).filter(i=>i.name||i.qty);}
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
 const q=parseFloat(tr.querySelector('.c-qty').value)||0,
       r=parseFloat(tr.querySelector('.c-rate').value)||0;
 tr.querySelector('.amt').textContent=fmt(q*r);tq+=q;ta+=q*r;});
 $('tQty').textContent=fmt(tq);$('tAmt').textContent=fmt(ta);
 $('tWords').textContent=ta?("In words: "+inWords(ta)):"";return{tq,ta};}
function nextMemo(){return INVOICES.length?Math.max(...INVOICES.map(i=>i.memoNo))+1:4832;}
function resetForm(){EDIT_ID=null;$('btnDel').style.display='none';
 $('fMemo').value=nextMemo();$('fDate').value=new Date().toISOString().slice(0,10);
 $('fName').value=$('fCell').value=$('fAddr').value='';$('items').innerHTML='';
 addRow();addRow();addRow();calc();}
async function save(print){const body={memoNo:$('fMemo').value,date:$('fDate').value,
 name:$('fName').value,cell:$('fCell').value,address:$('fAddr').value,items:readItems()};
 try{const d=EDIT_ID?await api('/api/invoices/'+EDIT_ID,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
   :await api('/api/invoices',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  await loadAll();msg('Memo '+d.invoice.memoNo+' saved online',true);
  if(print)printInvoice(d.invoice);resetForm();
 }catch(e){msg(e.message);}}
async function delCurrent(){if(!EDIT_ID)return;
 if(!confirm('Delete memo '+$('fMemo').value+'? This cannot be undone.'))return;
 try{await api('/api/invoices/'+EDIT_ID,{method:'DELETE'});await loadAll();
  msg('Invoice deleted',true);resetForm();}catch(e){msg(e.message);}}
function openInvoice(id){const inv=INVOICES.find(i=>i.id===id);if(!inv)return;
 EDIT_ID=id;$('btnDel').style.display='';
 $('fMemo').value=inv.memoNo;$('fDate').value=inv.date;$('fName').value=inv.name;
 $('fCell').value=inv.cell;$('fAddr').value=inv.address;$('items').innerHTML='';
 inv.items.forEach(addRow);addRow();calc();show('new');}
function renderList(){const q=$('search').value.toLowerCase();
 const rows=INVOICES.filter(i=>!q||String(i.memoNo).includes(q)||
  i.name.toLowerCase().includes(q)||i.cell.includes(q))
  .sort((a,b)=>b.memoNo-a.memoNo);
 $('listBox').innerHTML=rows.length?rows.map(i=>`<div class="inv" onclick="openInvoice('${i.id}')">
  <div><b>Memo ${i.memoNo}</b> · ${esc(i.name)||'—'}<small>${i.date} · ${fmt(i.totalQty)} pcs${i.cell?' · '+esc(i.cell):''}</small></div>
  <div class="amt">৳${fmt(i.total)}<small>tap to open</small></div></div>`).join('')
  :'<p style="color:var(--muted)">No invoices found.</p>';}
async function renderReport(){const f=$('rFrom').value,t=$('rTo').value;
 const d=await api('/api/report?from='+f+'&to='+t);
 $('reportBox').innerHTML=`<p><b>${d.invoiceCount}</b> invoices · <b>${fmt(d.totalQty)}</b> pieces ·
  sales <b>৳${fmt(d.totalSales)}</b></p>
  <table><thead><tr><th>SL no</th><th>Book</th><th class="num">Pieces</th><th class="num">Amount</th></tr></thead>
  <tbody>${d.books.map(b=>`<tr><td>${esc(b.code)||'—'}</td><td>${esc(b.name)}</td>
  <td class="num">${fmt(b.qty)}</td><td class="num">৳${fmt(b.amount)}</td></tr>`).join('')}</tbody></table>`;}
function printInvoice(inv){
 $('printArea').innerHTML=`<div class="p-head"><h1>QNA PUBLICATION</h1>
 <p>15 Dhakeshwari Road, Lalbag, Dhaka</p>
 <p>Cell: 01787852989 · Email: QNAPUBLICATIONS@GMAIL.COM · Web: WWW.HULKENSTEIN.COM/QNAPUBLICATION</p></div>
 <div class="p-meta"><span><b>Memo No:</b> ${inv.memoNo}</span><span><b>Date:</b> ${inv.date}</span></div>
 <div class="p-cust"><b>Name:</b> ${esc(inv.name)}${inv.cell?' &nbsp; <b>Cell:</b> '+esc(inv.cell):''}
 ${inv.address?'<br><b>Address:</b> '+esc(inv.address):''}</div>
 <table><thead><tr><th>SL No</th><th>Particular</th><th class="num">Quantity</th>
 <th class="num">Rate</th><th class="num">Amount</th></tr></thead><tbody>
 ${inv.items.map(i=>`<tr><td>${esc(i.code)}</td><td>${esc(i.name)}</td>
 <td class="num">${fmt(i.qty)}</td><td class="num">${fmt(i.rate)}</td>
 <td class="num">${fmt(i.amount)}</td></tr>`).join('')}
 <tr><td colspan="2"><b>Total</b></td><td class="num"><b>${fmt(inv.totalQty)}</b></td><td></td>
 <td class="num"><b>${fmt(inv.total)}</b></td></tr></tbody></table>
 <p class="p-words">In words: ${esc(inv.inWords)}</p>
 <div class="p-sign"><span>Customer signature</span><span>For QNA Publication</span></div>`;
 window.print();}
loadAll().then(resetForm).catch(e=>msg(e.message));
</script></body></html>"""

LOGIN = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>QNA Publication — Login</title>
<style>body{margin:0;background:#f7f4ee;color:#1f1b16;font:15px/1.5 -apple-system,"Segoe UI",Roboto,Arial,sans-serif}
.box{max-width:340px;margin:18vh auto;padding:24px}h1{font-size:24px;margin:0 0 4px}
p{color:#5e554a;margin:0 0 20px}input{width:100%;box-sizing:border-box;padding:14px;font-size:20px;
letter-spacing:.3em;text-align:center;border:1px solid rgba(31,27,22,.2);border-radius:10px;background:#fdfbf7}
button{width:100%;margin-top:12px;padding:14px;border:0;border-radius:10px;background:#1d5c3f;color:#fff;
font:inherit;font-weight:600;min-height:52px}.err{color:#b3261e}</style></head>
<body><div class="box"><h1>QNA Publication</h1><p>Enter the PIN to open invoices.</p>
<form method="post" action="/login"><input name="pin" type="password" inputmode="numeric"
autocomplete="current-password" autofocus placeholder="PIN">
<button>Open</button></form>ERR</div></body></html>"""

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
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/healthz": return self.json(200, {"ok": True})
        if u.path == "/login":
            return self.send_body(200, LOGIN.replace("ERR", ""), "text/html; charset=utf-8")
        if not auth_ok(self):
            if u.path.startswith("/api/"): return self.json(401, {"error": "login required"})
            return self.send_body(302, "", "text/html", {"Location": "/login"})
        if u.path == "/":
            return self.send_body(200, PAGE, "text/html; charset=utf-8")
        if u.path == "/api/invoices":
            data = load()
            books = {}
            for inv in sorted(data["invoices"], key=lambda i: i["memoNo"]):
                for it in inv["items"]:
                    books[(it["code"], it["name"].lower())] = {"code": it["code"], "name": it["name"], "rate": it["rate"]}
            return self.json(200, {"invoices": data["invoices"],
                                   "books": sorted(books.values(), key=lambda b: (b["code"], b["name"]))})
        if u.path == "/api/report":
            q = parse_qs(u.query); frm = q.get("from", [""])[0]; to = q.get("to", [""])[0]
            invs = [i for i in load()["invoices"]
                    if (not frm or i["date"] >= frm) and (not to or i["date"] <= to)]
            agg = {}
            for inv in invs:
                for it in inv["items"]:
                    k = (it["code"], it["name"])
                    a = agg.setdefault(k, {"code": it["code"], "name": it["name"], "qty": 0, "amount": 0})
                    a["qty"] += it["qty"]; a["amount"] = round(a["amount"] + it["amount"], 2)
            return self.json(200, {"invoiceCount": len(invs),
                "totalQty": sum(i["totalQty"] for i in invs),
                "totalSales": round(sum(i["total"] for i in invs), 2),
                "books": sorted(agg.values(), key=lambda b: -b["qty"])})
        return self.json(404, {"error": "not found"})
    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/login":
            n = int(self.headers.get("Content-Length", 0))
            form = parse_qs(self.rfile.read(n).decode())
            if PIN and hmac.compare_digest(form.get("pin", [""])[0], PIN):
                cookie = hashlib.sha256(("qna:" + PIN).encode()).hexdigest()
                return self.send_body(302, "", "text/html",
                    {"Location": "/", "Set-Cookie": f"qna={cookie}; Path=/; Max-Age=2592000; HttpOnly; SameSite=Lax"})
            return self.send_body(401, LOGIN.replace("ERR", '<p class="err">Wrong PIN, try again.</p>'),
                                  "text/html; charset=utf-8")
        if not auth_ok(self): return self.json(401, {"error": "login required"})
        if u.path == "/api/invoices":
            try: inv = clean_invoice(self.read_json())
            except Exception as e: return self.json(400, {"error": str(e)})
            def fn(data):
                if any(i["memoNo"] == inv["memoNo"] for i in data["invoices"]):
                    raise ValueError(f"Memo {inv['memoNo']} already exists")
                data["invoices"].append(inv); return inv
            try: return self.json(201, {"invoice": mutate(fn)})
            except ValueError as e: return self.json(400, {"error": str(e)})
        return self.json(404, {"error": "not found"})
    def do_PUT(self):
        if not auth_ok(self): return self.json(401, {"error": "login required"})
        iid = urlparse(self.path).path.rsplit("/", 1)[-1]
        try: inv = clean_invoice(self.read_json(), existing_id=iid)
        except Exception as e: return self.json(400, {"error": str(e)})
        def fn(data):
            if any(i["memoNo"] == inv["memoNo"] and i["id"] != iid for i in data["invoices"]):
                raise ValueError(f"Memo {inv['memoNo']} already exists")
            for idx, old in enumerate(data["invoices"]):
                if old["id"] == iid:
                    data["invoices"][idx] = inv; return inv
            raise KeyError("invoice not found")
        try: return self.json(200, {"invoice": mutate(fn)})
        except KeyError as e: return self.json(404, {"error": str(e)})
        except ValueError as e: return self.json(400, {"error": str(e)})
    def do_DELETE(self):
        if not auth_ok(self): return self.json(401, {"error": "login required"})
        iid = urlparse(self.path).path.rsplit("/", 1)[-1]
        def fn(data):
            before = len(data["invoices"])
            data["invoices"] = [i for i in data["invoices"] if i["id"] != iid]
            if len(data["invoices"]) == before: raise KeyError("invoice not found")
            return {"deleted": iid}
        try: return self.json(200, mutate(fn))
        except KeyError as e: return self.json(404, {"error": str(e)})

if __name__ == "__main__":
    print(f"qna-invoice on :{PORT} store={'github:'+DATA_REPO if GH_TOKEN and DATA_REPO else 'local'} pin={'set' if PIN else 'off'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
