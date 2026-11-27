import os
os.environ["FACTORY_DB"] = "bench.db"
from decimal import Decimal as D
import app

c = app.seed()
app.purchase(c, "prod", "Mill Co", 1, D(60), D(45))
rid = app.produce(c, "prod", 1, 1, {1: D(40), 2: D("10.5"), 3: D("1.2"), 4: D(194), 5: D(9)}, 188)
o1 = app.create_order(c, "sales_a", 1, [(1, 150)])
assert app.approve(c, "admin", o1) == {}
i1 = app.invoice(c, "admin", o1); app.dispatch(c, "admin", i1)
o2 = app.create_order(c, "sales_b", 2, [(1, 120)])
short = app.approve(c, "admin", o2); assert short == {1: 32}, short
app.pay(c, "admin", i1, "4000")
app.add_overhead(c, "admin", rid, 1200, 600)

b = lambda i: app.bal(c, i)
assert b(1) == 120 and b(2) == D("19.5") and b(4) == 306 and b(6) == 88
inv = c.execute("select * from invoices where id=?", (i1,)).fetchone()
assert (inv["taxable"], inv["cgst"], inv["sgst"], inv["total"]) == ("7500", "187.50", "187.50", "7875.00"), dict(inv)
assert app.outstanding(c)[0][4] == D("3875")
import json
d = json.loads(c.execute("select detail from runs").fetchone()[0])
assert d["yield_var"] == "-6.00" and d["yield_flag"]
assert [l for l in d["lines"] if l["item"] == "Cooking oil"][0]["var"] == "5.00"
# Distributor B (Karnataka): admin trims to 88 -> IGST
approve_short = app.approve(c, "admin", o2, {c.execute("select id from order_lines where order_id=?", (o2,)).fetchone()[0]: 88})
i2 = app.invoice(c, "admin", o2)
assert D(c.execute("select igst from invoices where id=?", (i2,)).fetchone()[0]) == D("220.00")
print("Cost/packet:", app.run_cost(c.execute("select * from runs").fetchone()))
print("ALL BENCHMARK CHECKS PASSED")
