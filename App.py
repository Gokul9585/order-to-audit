"""Order-to-Audit prototype. Python 3.9+ stdlib only. Run: python app.py  -> http://localhost:8000
Stock = SUM(ledger). Money/qty = Decimal stored as TEXT. Logins (password 'pass'):
sales_a, sales_b (salesman) | admin | prod (production) | auditor | owner"""
import sqlite3, base64, html, csv, io, json, datetime, os, sys
from decimal import Decimal as D, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

DB = os.environ.get("FACTORY_DB", "factory.db")
FACTORY_STATE, TOL = "Tamil Nadu", D(3)  # variance tolerance %
SCHEMA = """
create table users(u text primary key, pw text, role text);
create table items(id integer primary key, name text unique, kind text, unit text);
create table products(id integer primary key, name text, item_id int, price text, hsn text, gst text, batch_yield text);
create table bom(product_id int, item_id int, qty text);
create table customers(id integer primary key, name text, gstin text, state text);
create table ledger(id integer primary key, ts text, item_id int, qty text, rate text, ref text, note text);
create table purchases(id integer primary key, ts text, supplier text, item_id int, qty text, rate text);
create table runs(id integer primary key, ts text, product_id int, batches text, expected text, actual text,
  mat_cost text, labour text, overhead text, detail text);
create table orders(id integer primary key, ts text, salesman text, customer_id int, status text, note text);
create table order_lines(id integer primary key, order_id int, product_id int, qty int, price text);
create table invoices(id integer primary key, no text unique, ts text, order_id int, taxable text, cgst text, sgst text,
  igst text, total text, status text, dispatched int default 0);
create table payments(id integer primary key, ts text, invoice_id int, amount text);
create table audit(id integer primary key, ts text, u text, action text, detail text);
"""
CONV = {("g", "kg"): D("0.001"), ("kg", "kg"): D(1), ("ml", "l"): D("0.001"), ("l", "l"): D(1), ("litre", "l"): D(1),
        ("piece", "piece"): D(1), ("packet", "packet"): D(1), ("carton", "packet"): D(20)}


def r2(x): return D(x).quantize(D("0.01"), ROUND_HALF_UP)
def now(): return datetime.datetime.now().isoformat(timespec="seconds")
def conn():
    c = sqlite3.connect(DB); c.row_factory = sqlite3.Row; return c
def audit(c, u, a, d): c.execute("insert into audit(ts,u,action,detail) values(?,?,?,?)", (now(), u, a, d))
def post(c, item, qty, ref, rate=None, note=""):
    c.execute("insert into ledger(ts,item_id,qty,rate,ref,note) values(?,?,?,?,?,?)",
              (now(), item, str(qty), None if rate is None else str(rate), ref, note))
def bal(c, item): return sum((D(r[0]) for r in c.execute("select qty from ledger where item_id=?", (item,))), D(0))
def wac(c, item):  # weighted average of all receipts (incl. opening) booked so far
    rows = [(D(q), D(r)) for q, r in c.execute("select qty,rate from ledger where item_id=? and rate is not null", (item,)) if D(q) > 0]
    tq = sum(q for q, _ in rows)
    return sum(q * r for q, r in rows) / tq if tq else D(0)
def parse_qty(s, base):  # "500 g" -> 0.5 (kg)
    p = str(s).split(); n = D(p[0]); u = p[1].lower() if len(p) > 1 else base
    return n * CONV[(u, base)]
def fy():
    d = datetime.date.today(); y = d.year if d.month >= 4 else d.year - 1
    return f"{y}-{str(y + 1)[2:]}"


# ---------------------------------------------------------------- business logic
def seed():
    if os.path.exists(DB): os.remove(DB)
    c = conn(); c.executescript(SCHEMA)
    for u, r in [("sales_a", "salesman"), ("sales_b", "salesman"), ("admin", "admin"), ("prod", "production"),
                 ("auditor", "auditor"), ("owner", "owner")]:
        c.execute("insert into users values(?,?,?)", (u, "pass", r))
    items = [(1, "Flour", "raw", "kg", 100, 42), (2, "Cooking oil", "raw", "l", 30, 140), (3, "Salt and spice mix", "raw", "kg", 5, 200),
             (4, "200 g pouch", "pack", "piece", 500, "2.50"), (5, "Carton (20 pkts)", "pack", "piece", 30, 15),
             (6, "Murukku 200 g", "fg", "packet", 50, None)]
    for i, n, k, u, q, rt in items:
        c.execute("insert into items values(?,?,?,?)", (i, n, k, u)); post(c, i, q, "OPENING", rt)
    c.execute("insert into products values(1,'Murukku 200 g',6,'50','1905','5','200')")
    for i, q in [(1, 40), (2, 10), (3, "1.2"), (4, 200), (5, 10)]: c.execute("insert into bom values(1,?,?)", (i, str(q)))
    c.execute("insert into customers values(1,'Retailer A','33AAAAA0000A1Z5','Tamil Nadu')")
    c.execute("insert into customers values(2,'Distributor B','29BBBBB0000B1Z5','Karnataka')")
    c.commit(); return c


def purchase(c, u, supplier, item, qty, rate):
    cur = c.execute("insert into purchases(ts,supplier,item_id,qty,rate) values(?,?,?,?,?)", (now(), supplier, item, str(qty), str(rate)))
    post(c, item, qty, f"PUR-{cur.lastrowid}", D(rate)); audit(c, u, "purchase", f"PUR-{cur.lastrowid}")
    return cur.lastrowid


def produce(c, u, pid, batches, issued, actual):
    """issued: {item_id: Decimal qty actually issued}; actual: good packets. Posts raw-out and FG-in to the ledger."""
    p = c.execute("select * from products where id=?", (pid,)).fetchone()
    batches, actual = D(batches), D(actual)
    expected = D(p["batch_yield"]) * batches
    rid = c.execute("insert into runs(ts,product_id,batches,expected,actual,mat_cost,labour,overhead,detail) values(?,?,?,?,?,?,?,?,?)",
                    (now(), pid, str(batches), str(expected), str(actual), "0", "0", "0", "{}")).lastrowid
    mat, det = D(0), []
    for b in c.execute("select b.*, i.name from bom b join items i on i.id=b.item_id where product_id=?", (pid,)).fetchall():
        planned = D(b["qty"]) * batches; used = D(issued.get(b["item_id"], planned))
        if bal(c, b["item_id"]) < used: raise ValueError(f"Insufficient stock of {b['name']}")
        rate = wac(c, b["item_id"]); mat += used * rate
        var = r2((used - planned) / planned * 100)
        det.append(dict(item=b["name"], planned=str(planned), used=str(used), var=str(var), flag=abs(var) > TOL, rate=str(r2(rate))))
        post(c, b["item_id"], -used, f"RUN-{rid}", rate)
    post(c, p["item_id"], actual, f"RUN-{rid}")
    yv = r2((actual - expected) / expected * 100)
    detail = dict(lines=det, yield_var=str(yv), yield_flag=abs(yv) > TOL, wastage=str(expected - actual))
    c.execute("update runs set mat_cost=?, detail=? where id=?", (str(r2(mat)), json.dumps(detail), rid))
    audit(c, u, "run", f"RUN-{rid} actual={actual}"); return rid


def add_overhead(c, u, rid, labour, power):
    c.execute("update runs set labour=?, overhead=? where id=?", (str(D(labour)), str(D(power)), rid)); audit(c, u, "overhead", f"RUN-{rid}")


def run_cost(r):
    tot = D(r["mat_cost"]) + D(r["labour"]) + D(r["overhead"]); act = D(r["actual"])
    return tot, (r2(tot / act) if act else D(0))


def create_order(c, u, cid, lines):
    oid = c.execute("insert into orders(ts,salesman,customer_id,status,note) values(?,?,?,?,?)", (now(), u, cid, "submitted", "")).lastrowid
    for pid, qty in lines:
        price = c.execute("select price from products where id=?", (pid,)).fetchone()[0]
        c.execute("insert into order_lines(order_id,product_id,qty,price) values(?,?,?,?)", (oid, pid, int(qty), price))
    audit(c, u, "order", f"ORD-{oid}"); return oid


def approve(c, u, oid, qtys=None):
    """Admin may edit qty; returns {product: shortage} - order stays 'submitted' while short."""
    for lid, q in (qtys or {}).items(): c.execute("update order_lines set qty=? where id=? and order_id=?", (int(q), lid, oid))
    need = {}
    for l in c.execute("select * from order_lines where order_id=?", (oid,)): need[l["product_id"]] = need.get(l["product_id"], 0) + l["qty"]
    short = {}
    for pid, n in need.items():
        have = bal(c, c.execute("select item_id from products where id=?", (pid,)).fetchone()[0])
        if have < n: short[pid] = n - have
    if short:
        c.execute("update orders set note=? where id=?", ("Shortage: " + ", ".join(f"{c.execute('select name from products where id=?', (p,)).fetchone()[0]} short by {s}" for p, s in short.items()), oid))
    else: c.execute("update orders set status='approved', note='' where id=?", (oid,))
    audit(c, u, "approve", f"ORD-{oid} short={short}"); return short


def invoice(c, u, oid):
    o = c.execute("select o.*, cu.state from orders o join customers cu on cu.id=o.customer_id where o.id=?", (oid,)).fetchone()
    if o["status"] != "approved": raise ValueError("Order not approved")
    tx = cg = sg = ig = D(0)
    for l in c.execute("select l.*, p.gst from order_lines l join products p on p.id=l.product_id where order_id=?", (oid,)):
        lt = D(l["price"]) * l["qty"]; tx += lt
        if o["state"] == FACTORY_STATE: cg += r2(lt * D(l["gst"]) / 200); sg += r2(lt * D(l["gst"]) / 200)
        else: ig += r2(lt * D(l["gst"]) / 100)
    n = c.execute("select count(*) from invoices where no like ?", (f"INV/{fy()}/%",)).fetchone()[0] + 1
    no = f"INV/{fy()}/{n:04d}"
    iid = c.execute("insert into invoices(no,ts,order_id,taxable,cgst,sgst,igst,total,status) values(?,?,?,?,?,?,?,?,'posted')",
                    (no, now(), oid, str(tx), str(cg), str(sg), str(ig), str(tx + cg + sg + ig))).lastrowid
    c.execute("update orders set status='invoiced' where id=?", (oid,)); audit(c, u, "invoice", no); return iid


def dispatch(c, u, iid):
    inv = c.execute("select * from invoices where id=?", (iid,)).fetchone()
    if inv["dispatched"] or inv["status"] != "posted": raise ValueError("Cannot dispatch")
    for l in c.execute("select l.*, p.item_id from order_lines l join products p on p.id=l.product_id where order_id=?", (inv["order_id"],)):
        if bal(c, l["item_id"]) < l["qty"]: raise ValueError("Insufficient finished goods")
        post(c, l["item_id"], -l["qty"], inv["no"])
    c.execute("update invoices set dispatched=1 where id=?", (iid,)); c.execute("update orders set status='dispatched' where id=?", (inv["order_id"],))
    audit(c, u, "dispatch", inv["no"])


def cancel_invoice(c, u, iid):  # credit note, never delete; stock returned if dispatched
    inv = c.execute("select * from invoices where id=?", (iid,)).fetchone()
    if inv["dispatched"]:
        for l in c.execute("select l.*, p.item_id from order_lines l join products p on p.id=l.product_id where order_id=?", (inv["order_id"],)):
            post(c, l["item_id"], l["qty"], "CN-" + inv["no"])
    c.execute("update invoices set status='cancelled (credit note)' where id=?", (iid,)); audit(c, u, "credit_note", inv["no"])


def pay(c, u, iid, amt):
    c.execute("insert into payments(ts,invoice_id,amount) values(?,?,?)", (now(), iid, str(D(amt)))); audit(c, u, "payment", f"INV#{iid} {amt}")


def outstanding(c):
    out = []
    for i in c.execute("select i.*, cu.name cust from invoices i join orders o on o.id=i.order_id join customers cu on cu.id=o.customer_id where i.status='posted'"):
        paid = sum((D(p[0]) for p in c.execute("select amount from payments where invoice_id=?", (i["id"],))), D(0))
        age = (datetime.datetime.now() - datetime.datetime.fromisoformat(i["ts"])).days
        out.append((i["cust"], i["no"], D(i["total"]), paid, D(i["total"]) - paid, age))
    return out


# ---------------------------------------------------------------- views
class Raw(str): pass
def e(x): return x if isinstance(x, Raw) else html.escape(str(x))
def tbl(head, rows):
    return Raw("<div style='overflow-x:auto'><table><tr>" + "".join(f"<th>{e(h)}</th>" for h in head) + "</tr>" +
               "".join("<tr>" + "".join(f"<td>{e(x)}</td>" for x in r) + "</tr>" for r in rows) + "</table></div>")
def to_csv(head, rows):
    s = io.StringIO(); w = csv.writer(s); w.writerow(head); w.writerows(rows); return s.getvalue()

NAV = {"salesman": [("/order/new", "New order"), ("/orders", "My orders")],
       "admin": [("/orders", "Orders"), ("/stock", "Stock"), ("/ledger", "Ledger"), ("/payments", "Payments"), ("/reports", "Reports"), ("/cost", "Cost")],
       "production": [("/produce", "Production"), ("/purchase", "Purchase"), ("/stock", "Stock"), ("/ledger", "Ledger"), ("/cost", "Cost")],
       "auditor": [("/orders", "Invoices"), ("/stock", "Stock"), ("/ledger", "Ledger"), ("/reports", "Reports"), ("/cost", "Cost")],
       "owner": [("/orders", "Orders"), ("/stock", "Stock"), ("/ledger", "Ledger"), ("/reports", "Reports"), ("/cost", "Cost")]}
POST_ROLES = {"/order/new": ["salesman", "admin"], "/order/approve": ["admin"], "/order/reject": ["admin"], "/invoice/create": ["admin"],
              "/invoice/dispatch": ["admin"], "/invoice/cancel": ["admin"], "/payments": ["admin"], "/produce": ["production"],
              "/purchase": ["production", "admin"], "/overhead": ["production", "admin"]}
EXTRA_GET = {"salesman": ["/order"], "admin": ["/invoice"], "auditor": ["/invoice"], "owner": ["/invoice", "/outstanding"]}


def page(user, title, body):
    nav = " ".join(f"<a href='{h}'>{t}</a>" for h, t in NAV[user["role"]])
    return (f"<!doctype html><meta name=viewport content='width=device-width,initial-scale=1'><title>{e(title)}</title><style>"
            "body{font:15px system-ui;margin:0;background:#f5f5f2}header{background:#7a3e00;color:#fff;padding:10px}header a{color:#ffd9a0;margin-right:12px}"
            "main{padding:12px;max-width:900px;margin:auto}table{border-collapse:collapse;width:100%;background:#fff}td,th{border:1px solid #ddd;padding:6px;text-align:left}"
            "input,select,button{font:inherit;padding:8px;margin:3px 0;max-width:100%}button{background:#7a3e00;color:#fff;border:0;border-radius:4px}"
            ".flag{color:#b00020;font-weight:bold}.msg{background:#fff3cd;padding:8px;margin:8px 0}</style>"
            f"<header><a href='/'>Home</a>{nav} <span style='float:right'>{e(user['u'])} ({user['role']})</span></header><main><h2>{e(title)}</h2>{body}</main>")


def mkpdf(lines):
    esc = lambda s: s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    content = "BT /F1 10 Tf 40 800 Td 14 TL\n" + "\n".join(f"({esc(l)}) Tj T*" for l in lines) + "\nET"
    objs = ["<</Type/Catalog/Pages 2 0 R>>", "<</Type/Pages/Kids[3 0 R]/Count 1>>",
            "<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>",
            f"<</Length {len(content)}>>\nstream\n{content}\nendstream", "<</Type/Font/Subtype/Type1/BaseFont/Courier>>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1): offs.append(len(out)); out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    x = len(out); out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for o in offs: out += f"{o:010d} 00000 n \n".encode()
    return out + f"trailer\n<</Size {len(objs) + 1}/Root 1 0 R>>\nstartxref\n{x}\n%%EOF".encode()


def invoice_lines(c, iid):
    i = c.execute("select i.*, cu.name, cu.gstin, cu.state from invoices i join orders o on o.id=i.order_id join customers cu on cu.id=o.customer_id where i.id=?", (iid,)).fetchone()
    L = ["TAX INVOICE" + ("  ** CANCELLED - CREDIT NOTE **" if i["status"] != "posted" else ""), f"No: {i['no']}   Date: {i['ts'][:10]}",
         f"Seller: Sample Snacks Pvt Ltd, {FACTORY_STATE}  GSTIN 33ZZZZZ0000Z1Z0", f"Buyer: {i['name']}  GSTIN {i['gstin']}  State: {i['state']}", "-" * 70]
    for l in c.execute("select l.*, p.name, p.hsn, p.gst from order_lines l join products p on p.id=l.product_id where order_id=?", (i["order_id"],)):
        L.append(f"{l['name']} HSN {l['hsn']}  {l['qty']} x Rs {l['price']} = Rs {r2(D(l['price']) * l['qty'])}  GST {l['gst']}%")
    L += ["-" * 70, f"Taxable : Rs {i['taxable']}"]
    if D(i["igst"]): L.append(f"IGST    : Rs {i['igst']}")
    else: L += [f"CGST    : Rs {i['cgst']}", f"SGST    : Rs {i['sgst']}"]
    return L + [f"TOTAL   : Rs {i['total']}"]


def get(c, user, path, q):
    role, u = user["role"], user["u"]; msg = q.get("msg", [""])[0]
    m = f"<div class=msg>{e(msg)}</div>" if msg else ""
    if path == "/":
        runs = c.execute("select * from runs").fetchall()
        alerts = [f"RUN-{r['id']}" for r in runs if json.loads(r["detail"])["yield_flag"] or any(l["flag"] for l in json.loads(r["detail"])["lines"])]
        body = f"<p>Orders today: {c.execute('select count(*) from orders where ts like ?', (now()[:10] + '%',)).fetchone()[0]}</p>"
        if role in ("owner", "admin", "auditor"):
            body += f"<p>Outstanding dues: Rs {sum(o[4] for o in outstanding(c))}</p><p class=flag>Variance alerts: {', '.join(alerts) or 'none'}</p>"
            body += get(c, user, "/stock", {})[1]
        return "Dashboard", body
    if path == "/stock":
        rows = [(i["name"], i["kind"], bal(c, i["id"]), i["unit"], r2(wac(c, i["id"])) if i["kind"] != "fg" else "") for i in c.execute("select * from items")]
        return "Stock summary", str(tbl(["Item", "Type", "Balance", "Unit", "WAC Rs"], rows))
    if path == "/ledger":
        item = q.get("item", [""])[0]
        rows = [(r["ts"], r["name"], r["qty"], r["ref"], r["rate"] or "") for r in
                c.execute("select l.*, i.name from ledger l join items i on i.id=l.item_id" + (" where item_id=?" if item else "") + " order by l.id", (item,) if item else ())]
        if q.get("csv"): return "CSV", to_csv(["ts", "item", "qty", "source", "rate"], rows)
        opts = "".join(f"<option value={i['id']}>{e(i['name'])}</option>" for i in c.execute("select * from items"))
        return "Stock ledger", f"<form><select name=item><option value=''>All</option>{opts}</select><button>Filter</button></form><a href='/ledger?csv=1&item={item}'>CSV</a>" + str(tbl(["Time", "Item", "Qty", "Source doc", "Rate"], rows))
    if path == "/purchase":
        opts = "".join(f"<option value={i['id']}>{e(i['name'])} ({i['unit']})</option>" for i in c.execute("select * from items where kind!='fg'"))
        return "Purchase", (f"{m}<form method=post><input name=supplier placeholder=Supplier required><select name=item>{opts}</select>"
                           "<input name=qty placeholder='60 or 500 g' required><input name=rate placeholder='Rate per base unit' required><button>Record</button></form>" +
                           str(tbl(["ID", "Supplier", "Item", "Qty", "Rate"], [(p["id"], p["supplier"], p["item_id"], p["qty"], p["rate"]) for p in c.execute("select * from purchases")])))
    if path == "/produce":
        body = m
        for p in c.execute("select * from products"):
            inputs = "".join(f"<label>{e(b['name'])} issued ({b['unit']}) std {b['qty']}<br><input name=i{b['item_id']} value='{b['qty']}'></label><br>"
                             for b in c.execute("select b.*, i.name, i.unit from bom b join items i on i.id=b.item_id where product_id=?", (p["id"],)))
            body += (f"<h3>{e(p['name'])}</h3><form method=post><input type=hidden name=pid value={p['id']}>Batches <input name=batches value=1 size=3><br>{inputs}"
                     f"Actual good packets <input name=actual required><button>Save run</button></form>")
        rows = []
        for r in c.execute("select * from runs order by id desc"):
            d = json.loads(r["detail"]); rows.append((f"RUN-{r['id']}", r["expected"], r["actual"], d["wastage"], Raw(f"<span class=flag>{d['yield_var']}%</span>" if d["yield_flag"] else d["yield_var"] + "%"),
                Raw("<br>".join(f"{l['item']}: {l['used']}/{l['planned']} ({l['var']}%)" + (" <b class=flag>FLAG</b>" if l["flag"] else "") for l in d["lines"]))))
        return "Production", body + "<h3>Runs</h3>" + str(tbl(["Run", "Expected", "Actual", "Wastage pkts", "Yield var", "Consumption used/planned"], rows))
    if path == "/order/new":
        cust = "".join(f"<option value={x['id']}>{e(x['name'])}</option>" for x in c.execute("select * from customers"))
        prods = "".join(f"<label>{e(p['name'])} @Rs{p['price']}<br><input type=number min=0 name=p{p['id']} value=0></label><br>" for p in c.execute("select * from products"))
        return "New order", f"<form method=post><select name=cid>{cust}</select><br>{prods}<button>Submit order</button></form>"
    if path == "/orders":
        body, rows = m, []
        qry = "select o.*, cu.name cust from orders o join customers cu on cu.id=o.customer_id" + (" where salesman=?" if role == "salesman" else "") + " order by o.id desc"
        for o in c.execute(qry, (u,) if role == "salesman" else ()):
            lines = c.execute("select l.*, p.name from order_lines l join products p on p.id=l.product_id where order_id=?", (o["id"],)).fetchall()
            inv = c.execute("select * from invoices where order_id=? order by id desc", (o["id"],)).fetchone()
            if role == "admin":
                ins = "".join(f"{e(l['name'])} <input name=q{l['id']} value={l['qty']} size=4><br>" for l in lines)
                btn = ""
                if o["status"] == "submitted": btn = "<button formaction=/order/approve>Approve</button><button formaction=/order/reject>Reject</button>"
                elif o["status"] == "approved": btn = "<button formaction=/invoice/create>Raise GST invoice</button>"
                elif inv and o["status"] == "invoiced": btn = f"<button formaction=/invoice/dispatch>Dispatch</button>"
                if inv and inv["status"] == "posted": btn += "<button formaction=/invoice/cancel>Cancel (credit note)</button>"
                act = Raw(f"<form method=post><input type=hidden name=oid value={o['id']}><input type=hidden name=iid value={inv['id'] if inv else 0}>{ins}{btn}</form>")
            else: act = "; ".join(f"{l['name']} x{l['qty']}" for l in lines)
            link = Raw(f"<a href='/invoice/{inv['id']}'>{inv['no']}</a> <a href='/invoice/{inv['id']}.pdf'>PDF</a>") if inv else ""
            rows.append((f"ORD-{o['id']}", o["cust"], o["salesman"], o["status"], Raw(f"<span class=flag>{e(o['note'])}</span>"), act, link))
        extra = ""
        if role == "salesman":
            cs = c.execute("select cu.name, sum(l.qty*cast(l.price as real)) from order_lines l join orders o on o.id=l.order_id join customers cu on cu.id=o.customer_id where o.salesman=? and o.status!='rejected' group by cu.name", (u,)).fetchall()
            extra = "<h3>Customer-wise sales</h3>" + str(tbl(["Customer", "Order value Rs"], [(a, r2(b)) for a, b in cs]))
        return "Orders", body + str(tbl(["Order", "Customer", "Salesman", "Status", "Note", "Items / actions", "Invoice"], rows)) + extra
    if path.startswith("/invoice/"):
        iid = int(path.split("/")[2].split(".")[0])
        if path.endswith(".pdf"): return "PDF", mkpdf(invoice_lines(c, iid))
        return "Invoice", "<pre>" + e("\n".join(invoice_lines(c, iid))) + f"</pre><a href='/invoice/{iid}.pdf'>Download PDF</a> | <a href='https://wa.me/?text=Invoice%20{iid}'>WhatsApp</a>"
    if path == "/payments":
        rows = outstanding(c)
        opts = "".join(f"<option value={o['id']}>{o['no']}</option>" for o in c.execute("select * from invoices where status='posted'"))
        return "Payments", (f"<form method=post><select name=iid>{opts}</select><input name=amount placeholder=Amount required><button>Record payment</button></form>" +
                           str(tbl(["Customer", "Invoice", "Total", "Paid", "Outstanding"], [o[:5] for o in rows])))
    if path == "/reports":
        links = "<p>" + " | ".join(f"<a href='/reports/{n}'>{n}</a>" for n in ["sales", "customer-sales", "product-sales", "gst", "purchase", "stock", "production", "outstanding"]) + "</p><p>Add ?csv=1 for CSV.</p>"
        return "Reports", links
    if path.startswith("/reports/"):
        name = path.split("/")[2]
        if name == "sales":
            h = ["Invoice", "Date", "Customer", "GSTIN", "Taxable", "CGST", "SGST", "IGST", "Total", "Status"]
            rows = [(i["no"], i["ts"][:10], i["name"], i["gstin"], i["taxable"], i["cgst"], i["sgst"], i["igst"], i["total"], i["status"]) for i in
                    c.execute("select i.*, cu.name, cu.gstin from invoices i join orders o on o.id=i.order_id join customers cu on cu.id=o.customer_id")]
        elif name == "customer-sales":
            h = ["Customer", "Taxable", "Total"]; rows = [(r[0], r[1], r[2]) for r in [(i["name"], sum(D(x["taxable"]) for x in [i]), i["total"]) for i in
                    c.execute("select i.*, cu.name from invoices i join orders o on o.id=i.order_id join customers cu on cu.id=o.customer_id where i.status='posted'")]]
        elif name == "product-sales":
            h = ["Product", "Qty", "Taxable Rs"]
            rows = [(r[0], r[1], r2(r[2])) for r in c.execute("select p.name, sum(l.qty), sum(l.qty*cast(l.price as real)) from order_lines l join products p on p.id=l.product_id join invoices i on i.order_id=l.order_id where i.status='posted' group by p.name")]
        elif name == "gst":
            h = ["HSN", "GST %", "Taxable", "CGST", "SGST", "IGST"]; ig = c.execute("select * from invoices where status='posted'").fetchall()
            rows = [("1905", "5", sum(D(i["taxable"]) for i in ig), sum(D(i["cgst"]) for i in ig), sum(D(i["sgst"]) for i in ig), sum(D(i["igst"]) for i in ig))]
        elif name == "purchase":
            h = ["ID", "Date", "Supplier", "Item", "Qty", "Rate", "Value"]
            rows = [(p["id"], p["ts"][:10], p["supplier"], p["n"], p["qty"], p["rate"], r2(D(p["qty"]) * D(p["rate"]))) for p in c.execute("select p.*, i.name n from purchases p join items i on i.id=p.item_id")]
        elif name == "stock":
            h = ["Item", "Type", "Balance", "Unit"]; rows = [(i["name"], i["kind"], bal(c, i["id"]), i["unit"]) for i in c.execute("select * from items")]
        elif name == "production":
            h = ["Run", "Item", "Planned", "Used", "Var %", "Flag"]
            rows = [(f"RUN-{r['id']}", l["item"], l["planned"], l["used"], l["var"], "FLAG" if l["flag"] else "") for r in c.execute("select * from runs") for l in json.loads(r["detail"])["lines"]]
            rows += [(f"RUN-{r['id']}", "YIELD (packets)", r["expected"], r["actual"], json.loads(r["detail"])["yield_var"], "FLAG" if json.loads(r["detail"])["yield_flag"] else "") for r in c.execute("select * from runs")]
        else:
            h = ["Customer", "Invoice", "Total", "Paid", "Outstanding", "Age days"]; rows = outstanding(c)
        if q.get("csv"): return "CSV", to_csv(h, rows)
        return name, f"<a href='?csv=1'>Download CSV</a>" + str(tbl(h, rows))
    if path == "/cost":
        body = "<p>Method: raw/packaging at weighted-average purchase rate (opening stock + purchases) on issue date; labour and power entered per run and fully charged to that run's good output.</p>"
        rows = []
        for r in c.execute("select r.*, p.name, p.price from runs r join products p on p.id=r.product_id"):
            tot, cpp = run_cost(r); rows.append((f"RUN-{r['id']}", r["name"], r["mat_cost"], r["labour"], r["overhead"], tot, r["actual"], cpp, r2(D(r["price"]) - cpp)))
        form = ""
        if role in ("production", "admin"):
            form = "<form method=post action=/overhead><input name=rid placeholder='Run id' size=5><input name=labour placeholder=Labour><input name=power placeholder='Gas/power'><button>Save</button></form>"
        return "Cost per packet", body + form + str(tbl(["Run", "Product", "Materials", "Labour", "Gas/Power", "Total", "Good pkts", "Cost/pkt", "Margin/pkt"], rows))
    return None


def do_post(c, user, path, f):
    u = user["u"]; g = lambda k: f.get(k, [""])[0]
    if path == "/order/new":
        lines = [(int(k[1:]), int(v[0])) for k, v in f.items() if k.startswith("p") and v[0].isdigit() and int(v[0]) > 0]
        if not lines: return "/order/new?msg=Add at least one product"
        create_order(c, u, int(g("cid")), lines); return "/orders?msg=Order submitted"
    oid = int(g("oid") or 0)
    if path == "/order/approve":
        short = approve(c, u, oid, {int(k[1:]): v[0] for k, v in f.items() if k.startswith("q")})
        return "/orders?msg=" + ("Insufficient stock - see note, reduce qty or reject" if short else "Approved")
    if path == "/order/reject": c.execute("update orders set status='rejected' where id=?", (oid,)); audit(c, u, "reject", f"ORD-{oid}"); return "/orders?msg=Rejected"
    if path == "/invoice/create": invoice(c, u, oid); return "/orders?msg=Invoice raised"
    if path == "/invoice/dispatch": dispatch(c, u, int(g("iid"))); return "/orders?msg=Dispatched"
    if path == "/invoice/cancel": cancel_invoice(c, u, int(g("iid"))); return "/orders?msg=Credit note issued"
    if path == "/payments": pay(c, u, int(g("iid")), g("amount")); return "/payments"
    if path == "/purchase":
        it = c.execute("select * from items where id=?", (int(g("item")),)).fetchone()
        purchase(c, u, g("supplier"), it["id"], parse_qty(g("qty"), it["unit"]), g("rate")); return "/purchase?msg=Recorded"
    if path == "/overhead": add_overhead(c, u, int(g("rid")), g("labour") or 0, g("power") or 0); return "/cost"
    if path == "/produce":
        pid = int(g("pid")); issued = {}
        for b in c.execute("select b.*, i.unit from bom b join items i on i.id=b.item_id where product_id=?", (pid,)): issued[b["item_id"]] = parse_qty(g(f"i{b['item_id']}"), b["unit"])
        try: produce(c, u, pid, g("batches") or 1, issued, g("actual"))
        except ValueError as ex: return f"/produce?msg={ex}"
        return "/produce?msg=Run saved - stock updated"
    return None


class H(BaseHTTPRequestHandler):
    def user(self):
        try:
            uname, pw = base64.b64decode(self.headers.get("Authorization", "")[6:]).decode().split(":", 1)
            return conn().execute("select * from users where u=? and pw=?", (uname, pw)).fetchone()
        except Exception: return None

    def out(self, code, body, ctype="text/html; charset=utf-8", hdr=None):
        b = body if isinstance(body, bytes) else body.encode()
        self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(b)))
        for k, v in (hdr or {}).items(): self.send_header(k, v)
        self.end_headers(); self.wfile.write(b)

    def handle_req(self, method):
        user = self.user()
        if not user: return self.out(401, "Login required", hdr={"WWW-Authenticate": 'Basic realm="factory"'})
        url = urlparse(self.path); path = url.path.rstrip("/") or "/"; c = conn()
        try:
            if method == "POST":
                if user["role"] not in POST_ROLES.get(path, []): return self.out(403, "Forbidden")
                f = parse_qs(self.rfile.read(int(self.headers.get("Content-Length", 0))).decode())
                try: dest = do_post(c, user, path, f); c.commit()
                except Exception as ex: c.rollback(); dest = "/?msg=" + str(ex)
                return self.out(303, "", hdr={"Location": dest or "/"})
            allowed = path == "/" or any(path == p or path.startswith(p + "/") for p in [h for h, _ in NAV[user["role"]]] + EXTRA_GET.get(user["role"], []))
            if user["role"] == "production" and path == "/produce": allowed = True
            if not allowed: return self.out(403, "Forbidden")
            r = get(c, user, path, parse_qs(url.query))
            if r is None: return self.out(404, "Not found")
            title, body = r
            if title == "PDF": return self.out(200, body, "application/pdf")
            if title == "CSV": return self.out(200, body, "text/csv", {"Content-Disposition": "attachment; filename=report.csv"})
            self.out(200, page(user, title, body))
        finally: c.close()

    def do_GET(self): self.handle_req("GET")
    def do_POST(self): self.handle_req("POST")
    def log_message(self, *a): pass


if __name__ == "__main__":
    if not os.path.exists(DB) or "--reseed" in sys.argv: seed().close()
    print("Serving on http://localhost:8000  logins: sales_a/sales_b/admin/prod/auditor/owner  password: pass")
    ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
