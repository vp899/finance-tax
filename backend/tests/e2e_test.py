#!/usr/bin/env python3
"""端到端正确性测试：凭证/账簿/报表/结转/反结转/结账/导入导出/备份"""
import io
import json
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"

# 重置服务与数据库，保证测试可重复
import os
import subprocess
subprocess.run(["bash", os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                     "..", "restart.sh"), "fresh"], check=True,
               stdout=subprocess.DEVNULL)

PASS, FAIL = 0, 0
failures = []


def api(method, path, body=None, raw=False):
    from urllib.parse import quote
    url = BASE + quote(path, safe="/?&=:%")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req) as r:
            payload = r.read()
            return r.status, (payload if raw else json.loads(payload))
    except urllib.error.HTTPError as e:
        payload = e.read()
        try:
            return e.code, json.loads(payload)
        except Exception:
            return e.code, {"detail": payload.decode(errors="replace")}


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        failures.append(f"{name} {detail}")
        print(f"  ❌ {name}  {detail}")


def eq(name, got, want):
    check(name, got == want, f"got={got!r} want={want!r}")


def close(a, b, eps=0.01):
    return abs(a - b) < eps


print("== 1. 健康检查与科目 ==")
st, h = api("GET", "/api/health")
eq("health", (st, h.get("status")), (200, "ok"))
st, accounts = api("GET", "/api/accounts")
check("科目已初始化", st == 200 and len(accounts) > 50, f"count={len(accounts) if st==200 else st}")
acc_id = {a["code"]: a["id"] for a in accounts}

print("== 2. 期初余额 ==")
st, r = api("PUT", "/api/accounts/openings/save", {
    "year": "2026",
    "rows": [
        {"account_id": acc_id["1002"], "debit": 500000},
        {"account_id": acc_id["3001"], "credit": 500000},
    ]})
eq("期初试算平衡", (st, r.get("ok")), (200, True))
st, r = api("GET", "/api/accounts/openings/list?year=2026")
eq("期初借贷合计", (r["total_debit"], r["total_credit"], r["balanced"]),
   (500000.0, 500000.0, True))

print("== 3. 凭证：合法性校验 ==")
st, r = api("POST", "/api/vouchers", {
    "date": "2026-09-05", "entries": [
        {"account_id": acc_id["1002"], "summary": "不平测试", "debit": 100},
    ]})
check("借贷不平衡被拒绝", st == 400, f"st={st}")
st, r = api("POST", "/api/vouchers", {
    "date": "2026-09-05", "entries": [
        {"account_id": acc_id["5602"], "summary": "非末级", "debit": 100},
        {"account_id": acc_id["1002"], "summary": "非末级", "credit": 100},
    ]})
check("非末级科目被拒绝", st == 400, f"st={st} {r}")

print("== 4. 业务凭证 ==")
vouchers = [
    ("2026-09-03", "购进商品", [("1405", "购进商品", 50000, 0), ("2202", "购进商品", 0, 50000)]),
    ("2026-09-10", "销售商品", [("1002", "销售商品", 103000, 0), ("5001", "销售商品", 0, 100000),
                                ("222101", "销售商品", 0, 3000)]),
    ("2026-09-12", "购置固定资产", [("1601", "购置设备", 120000, 0), ("1002", "购置设备", 0, 120000)]),
    ("2026-09-12", "购置无形资产", [("1701", "购置软件", 60000, 0), ("1002", "购置软件", 0, 60000)]),
    ("2026-09-20", "支付办公费", [("560204", "支付办公费", 2000, 0), ("1002", "支付办公费", 0, 2000)]),
]
for date, summary, lines in vouchers:
    entries = [{"account_id": acc_id[c], "summary": s, "debit": d, "credit": cr}
               for c, s, d, cr in lines]
    st, r = api("POST", "/api/vouchers", {"date": date, "entries": entries})
    check(f"凭证 {summary}", st == 200 and r.get("total_debit") == sum(l[2] for l in lines),
          f"st={st} {r if st != 200 else ''}")

print("== 5. 智能补全 ==")
st, r = api("GET", "/api/vouchers/suggest?q=yhck")
check("拼音首字母补全银行存款", st == 200 and any(a["code"] == "1002" for a in r["accounts"]),
      str(r)[:200])
st, r = api("GET", "/api/vouchers/suggest?q=销售")
check("摘要补全", st == 200 and any("销售" in s for s in r["summaries"]), str(r)[:200])

print("== 6. 固定资产/无形资产 + 结转 ==")
st, r = api("POST", "/api/carryover/assets/fixed", {
    "name": "生产设备", "original_value": 120000, "residual_rate": 0.05,
    "life_months": 120, "expense_account_code": "560202"})
eq("固定资产录入", st, 200)
st, r = api("POST", "/api/carryover/assets/intangible", {
    "name": "管理软件", "original_value": 60000, "amort_months": 120,
    "expense_account_code": "560203"})
eq("无形资产录入", st, 200)

st, r = api("GET", "/api/carryover/preview/depreciation?period=2026-09")
eq("折旧预览 950", (st, r.get("total")), (200, 950.0))
st, r = api("POST", "/api/carryover/depreciation", {"period": "2026-09"})
eq("计提折旧", (st, r.get("amount")), (200, 950.0))

st, r = api("GET", "/api/carryover/preview/amortization?period=2026-09")
eq("摊销预览 500", (st, r.get("total")), (200, 500.0))
st, r = api("POST", "/api/carryover/amortization", {"period": "2026-09"})
eq("摊销无形资产", (st, r.get("amount")), (200, 500.0))

st, r = api("POST", "/api/carryover/sales_cost",
            {"period": "2026-09", "amount": 50000})
eq("结转销售成本", (st, r.get("amount")), (200, 50000.0))

st, r = api("POST", "/api/carryover/salary", {"period": "2026-09", "amount": 20000})
eq("计提工资", (st, r.get("amount")), (200, 20000.0))

st, r = api("GET", "/api/carryover/preview/tax?period=2026-09")
eq("计税基数 3000", (st, r.get("vat_base")), (200, 3000.0))
eq("城建税 210", r.get("city_tax"), 210.0)
st, r = api("POST", "/api/carryover/tax", {"period": "2026-09"})
check("计提税金成功", st == 200, f"st={st} {r}")

st, r = api("GET", "/api/carryover/preview/income-tax?period=2026-09")
eq("累计利润总额 26190", r.get("total_profit_ytd"), 26190.0)  # 100000-50000-360-20000-950-500-2000
eq("所得税 6547.5", r.get("amount"), 6547.5)
st, r = api("POST", "/api/carryover/income_tax", {"period": "2026-09"})
eq("计提所得税", (st, r.get("amount")), (200, 6547.5))

st, r = api("POST", "/api/carryover/profit", {"period": "2026-09"})
check("结转本期损益", st == 200 and r.get("amount") > 0, f"st={st} {r}")

print("== 7. 账簿 ==")
st, gl = api("GET", "/api/books/general-ledger?period=2026-09")
row1002 = next(r for r in gl["rows"] if r["code"] == "1002")
eq("总账 1002 本期借方", row1002["period_debit"], 103000.0)
eq("总账 1002 期末借方", row1002["closing_debit"], 421000.0)
row5602 = next(r for r in gl["rows"] if r["code"] == "5602")
eq("总账 5602 汇总下级 本期借方", row5602["period_debit"], 23450.0)  # 20000+950+500+2000

st, det = api("GET", "/api/books/detail?account_code=1002&from_period=2026-09&to_period=2026-09")
check("明细账 1002 有流水", st == 200 and len(det["rows"]) == 4, f"rows={len(det.get('rows', []))}")
eq("明细账期初 500000", det["opening"]["debit"], 500000.0)

st, jr = api("GET", "/api/books/journal?from_period=2026-09&to_period=2026-09")
eq("序时账借贷合计相等", (st, jr["total_debit"] == jr["total_credit"]), (200, True))
check("序时账有分录", len(jr["rows"]) > 15, f"rows={len(jr['rows'])}")

st, bt = api("GET", "/api/books/balance-table?period=2026-09")
check("余额表", st == 200 and len(bt["rows"]) > 50)

st, mc = api("GET", "/api/books/multi-column?account_code=5602&from_period=2026-09&to_period=2026-09")
check("多栏账按明细展开", st == 200 and len(mc["columns"]) >= 4, str(mc.get("columns")))

st, tb = api("GET", "/api/books/trial-balance?period=2026-09")
eq("试算平衡", (st, tb["balanced"]), (200, True))
check("试算合计一致", close(tb["total_debit"], tb["total_credit"]),
      f"{tb['total_debit']} vs {tb['total_credit']}")

print("== 8. 报表 ==")
st, bs = api("GET", "/api/reports/balance-sheet?period=2026-09")
eq("资产负债表平衡", (st, bs["balanced"]), (200, True))
bmap = {r["name"]: r for r in bs["rows"]}
eq("货币资金 421000", bmap["货币资金"]["ending"], 421000.0)
eq("存货 0", bmap["存货"]["ending"], 0.0)
eq("固定资产净额 119050", bmap["固定资产净额"]["ending"], 119050.0)
eq("无形资产 59500", bmap["无形资产"]["ending"], 59500.0)
eq("资产总计 599550", bmap["资产总计"]["ending"], 599550.0)
eq("负债合计 79907.5", bmap["负债合计"]["ending"], 79907.5)
eq("未分配利润 19642.5", bmap["未分配利润"]["ending"], 19642.5)

st, inc = api("GET", "/api/reports/income?period=2026-09&mode=month")
imap = {r["name"]: r for r in inc["rows"]}
eq("利润表 营业收入 100000", imap["一、营业收入"]["ytd"], 100000.0)
eq("利润表 营业成本 50000", imap["　减：营业成本"]["ytd"], 50000.0)
eq("利润表 管理费用 23450", imap["　　　管理费用"]["ytd"], 23450.0)
eq("利润表 利润总额 26190", imap["三、利润总额（亏损以“-”号填列）"]["ytd"], 26190.0)
eq("利润表 净利润 19642.5", imap["四、净利润（净亏损以“-”号填列）"]["ytd"], 19642.5)

st, incq = api("GET", "/api/reports/income?period=2026-09&mode=quarter")
eq("利润表季报本季金额", incq["rows"][0]["quarter"], 100000.0)

st, cf = api("GET", "/api/reports/cashflow?from_period=2026-09&to_period=2026-09")
cmap = {r["name"]: r for r in cf["rows"]}
eq("现金流 销售商品收到 103000", cmap["销售商品、提供劳务收到的现金"]["amount"], 103000.0)
eq("现金流 购建固定资产支付 180000",
   cmap["购建固定资产、无形资产和其他非流动资产支付的现金"]["amount"], 180000.0)
eq("现金流 期末余额=账面", cf["balanced"], True)

print("== 9. 凭证汇总表 ==")
st, vs = api("GET", "/api/vouchers/summary?from_period=2026-09&to_period=2026-09")
eq("凭证汇总平衡", (st, vs["balanced"]), (200, True))
check("凭证张数>0", vs["count"] >= 10, f"count={vs['count']}")

print("== 10. 反结转 ==")
st, recs = api("GET", "/api/carryover/records?period=2026-09")
sales_rec = next(r for r in recs if r["kind"] == "sales_cost")
st, r = api("POST", f"/api/carryover/reverse/{sales_rec['id']}")
eq("反结转销售成本", (st, r.get("kind")), (200, "结转销售成本"))
st, inc = api("GET", "/api/reports/income?period=2026-09&mode=month")
imap = {r["name"]: r for r in inc["rows"]}
eq("反结转后营业成本为 0", imap["　减：营业成本"]["ytd"], 0.0)
st, bs2 = api("GET", "/api/reports/balance-sheet?period=2026-09")
eq("反结转后资产负债表仍平衡", (st, bs2["balanced"]), (200, True))
st, tb2 = api("GET", "/api/books/trial-balance?period=2026-09")
eq("反结转后试算平衡", tb2["balanced"], True)
# 重新结转回来
st, r = api("POST", "/api/carryover/sales_cost", {"period": "2026-09", "amount": 50000})
eq("重新结转销售成本", st, 200)

print("== 11. 结账 / 反结账 ==")
st, r = api("POST", "/api/carryover/close", {"period": "2026-09"})
eq("结账成功", (st, r.get("status")), (200, "closed"))
st, r = api("POST", "/api/vouchers", {
    "date": "2026-09-30", "entries": [
        {"account_id": acc_id["560204"], "summary": "结账后", "debit": 10},
        {"account_id": acc_id["1002"], "summary": "结账后", "credit": 10}]})
eq("结账后新增凭证被拒绝", st, 400)
st, r = api("POST", "/api/carryover/open", {"period": "2026-09"})
eq("反结账", (st, r.get("status")), (200, "open"))
st, r = api("POST", "/api/carryover/close", {"period": "2026-09"})
eq("再次结账", (st, r.get("status")), (200, "closed"))

print("== 12. Excel 导入导出 ==")
for path, name in [
    ("/api/data/export/vouchers?from_period=2026-09&to_period=2026-09", "凭证明细"),
    ("/api/data/export/book/general-ledger?period=2026-09", "总账"),
    ("/api/data/export/book/balance-table?period=2026-09", "余额表"),
    ("/api/data/export/book/detail?account_code=1002&from_period=2026-09&to_period=2026-09", "明细账"),
    ("/api/data/export/book/journal?from_period=2026-09&to_period=2026-09", "序时账"),
    ("/api/data/export/book/multi-column?account_code=5602&from_period=2026-09&to_period=2026-09", "多栏账"),
    ("/api/reports/export/balance-sheet?period=2026-09", "资产负债表"),
    ("/api/reports/export/income?period=2026-09&mode=month", "利润表"),
    ("/api/reports/export/cashflow?period=2026-09", "现金流量表"),
    ("/api/reports/export/voucher-summary?period=2026-09", "凭证汇总表"),
]:
    st, data = api("GET", path, raw=True)
    check(f"导出{name}", st == 200 and data[:2] == b"PK" and len(data) > 2000,
          f"st={st} len={len(data) if isinstance(data, bytes) else 0}")

# 导入模板 -> 修改 -> 导入（新模板列：凭证类别 凭证号 凭证日期 附单据数 摘要 科目编码 科目名称 借方金额 贷方金额 …）
st, tpl = api("GET", "/api/data/template/vouchers", raw=True)
check("下载导入模板", st == 200 and tpl[:2] == b"PK")
from openpyxl import load_workbook, Workbook
wb = load_workbook(io.BytesIO(tpl))
ws = wb.active
ws.delete_rows(2, 10)
def _imp_row(no, date, summary, code, name, debit, credit):
    return (["记", no, date, 1, summary, code, name, debit, credit] + [""] * 17
            + ["CNY", 1, "测试制单", "测试审核"])
ws.append(_imp_row("记-901", "2026-08-05", "期初建账-现金", "1001", "库存现金", 5000, 0))
ws.append(_imp_row("记-901", "2026-08-05", "期初建账-现金", "1002", "银行存款", 0, 5000))
buf = io.BytesIO()
wb.save(buf)
buf.seek(0)
boundary = "----testboundary42"
body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"import.xlsx\"\r\nContent-Type: "
        f"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n").encode() \
    + buf.read() + f"\r\n--{boundary}--\r\n".encode()
req = urllib.request.Request(BASE + "/api/data/import/vouchers", data=body, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
try:
    with urllib.request.urlopen(req) as r:
        imp = json.loads(r.read())
        check("Excel 导入凭证", r.status == 200 and imp["created"] == 1, str(imp))
except urllib.error.HTTPError as e:
    check("Excel 导入凭证", False, e.read().decode()[:200])

st, vlist = api("GET", "/api/vouchers?period=2026-08&size=50")
check("导入凭证保留原凭证号/制单人", st == 200 and any(
    v.get("source_no") == "记-901" and v.get("maker") == "测试制单"
    and v.get("attachment_count") == 1 for v in vlist["rows"]))

st, bt8 = api("GET", "/api/books/balance-table?period=2026-08")
check("导入后 2026-08 有数据", st == 200 and any(
    r["code"] == "1001" and r["period_debit"] == 5000 for r in bt8["rows"]))

print("== 13. 备份 / 恢复 ==")
st, dbfile = api("GET", "/api/data/backup/download", raw=True)
check("备份文件为 SQLite", st == 200 and dbfile[:15] == b"SQLite format 3",
      f"st={st} head={dbfile[:15] if isinstance(dbfile, bytes) else ''}")
boundary = "----backupboundary42"
body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"backup.db\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode() \
    + dbfile + f"\r\n--{boundary}--\r\n".encode()
req = urllib.request.Request(BASE + "/api/data/backup/restore", data=body, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
try:
    with urllib.request.urlopen(req) as r:
        res = json.loads(r.read())
        check("备份恢复", r.status == 200 and res.get("ok"), str(res))
except urllib.error.HTTPError as e:
    check("备份恢复", False, e.read().decode()[:200])
st, bs3 = api("GET", "/api/reports/balance-sheet?period=2026-09")
eq("恢复后报表一致", (st, bs3["balanced"]), (200, True))

print("== 14. 红字冲销 ==")
# 独立月份（2026-04）做冲销，冲销与原凭证净额为 0，不影响其它章节的金额断言
st, rv0 = api("POST", "/api/vouchers", {
    "date": "2026-04-10", "entries": [
        {"account_id": acc_id["560204"], "summary": "红冲测试办公费", "debit": 1200},
        {"account_id": acc_id["1002"], "summary": "红冲测试办公费", "credit": 1200}]})
eq("红冲测试凭证创建", (st, rv0.get("total_debit")), (200, 1200.0))
st, rv1 = api("POST", f"/api/vouchers/{rv0['id']}/reverse")
check("红字冲销生成红字凭证", st == 200 and rv1["total_debit"] == -1200
      and rv1["total_credit"] == -1200 and rv1["reverse_of_id"] == rv0["id"],
      f"st={st} {rv1 if st != 200 else ''}")
check("红字摘要带冲销前缀", all(e["summary"].startswith("冲销：") for e in rv1["entries"]),
      str(rv1["entries"])[:200])
st, rv0d = api("GET", f"/api/vouchers/{rv0['id']}")
check("原凭证保留且标记已冲销",
      st == 200 and rv0d["status"] == "posted" and rv0d["total_debit"] == 1200
      and rv0d["is_reversed"] and rv0d["reversed_by"][0]["id"] == rv1["id"],
      str(rv0d)[:200])
st, dup = api("POST", f"/api/vouchers/{rv0['id']}/reverse")
check("重复冲销被拒绝", st == 400, f"st={st} {dup}")
st, tb4 = api("GET", "/api/books/trial-balance?period=2026-04")
eq("冲销后试算平衡", tb4["balanced"], True)
st, gl4 = api("GET", "/api/books/general-ledger?period=2026-04")
glm = {r["code"]: r for r in gl4["rows"]}
check("冲销后科目本期发生额为 0",
      glm["560204"]["period_debit"] == 0 and glm["1002"]["period_credit"] == 0,
      f"{glm['560204']['period_debit']} {glm['1002']['period_credit']}")
st, inc4 = api("GET", "/api/reports/income?period=2026-04&mode=month")
im4 = {r["name"].strip(): r for r in inc4["rows"]}
eq("冲销后管理费用为 0", im4["管理费用"]["current"], 0.0)
# 冲销后资产负债表同样要跟着回退：表内平衡 + 未分配利润变动 = 利润表净利润（跨年累计口径）
st, bs4 = api("GET", "/api/reports/balance-sheet?period=2026-04")
eq("冲销后资产负债表平衡", (st, bs4.get("balanced")), (200, True))
bm4 = {r["name"]: r for r in bs4["rows"]}
st, inc4y = api("GET", "/api/reports/income?period=2026-04&mode=range")
eq("冲销后未分配利润与利润表勾稽",
   round(bm4["未分配利润"]["ending"] - bm4["未分配利润"]["beginning"], 2),
   inc4y["net_profit_ytd"])
st, vd = api("POST", f"/api/vouchers/{rv0['id']}/void")
check("已冲销凭证不能作废", st == 400, f"st={st} {vd}")

print("== 15. 导入冲销凭证识别（摘要引用补冲销状态） ==")
# 其它系统导出的冲销凭证只在摘要里写被冲销凭证，导入后按摘要引用补上“已红冲”状态
# 2026-05 一对净额为 0 的凭证，不影响其它章节金额断言
st, ra0 = api("POST", "/api/vouchers", {
    "date": "2026-05-10", "entries": [
        {"account_id": acc_id["560204"], "summary": "发放工资", "debit": 300},
        {"account_id": acc_id["1002"], "summary": "发放工资", "credit": 300}]})
eq("待识别冲销的原凭证创建", (st, ra0.get("total_debit")), (200, 300.0))
st, ra1 = api("POST", "/api/vouchers", {
    "date": "2026-05-31", "entries": [
        {"account_id": acc_id["560204"],
         "summary": f"【冲销 2026-05-10 {ra0['voucher_no']}号凭证】 发放工资", "debit": -300},
        {"account_id": acc_id["1002"],
         "summary": f"【冲销 2026-05-10 {ra0['voucher_no']}号凭证】 发放工资", "credit": -300}]})
check("摘要带冲销引用的凭证创建", st == 200 and ra1["reverse_of_id"] is None,
      f"st={st} {ra1 if st != 200 else ''}")
st, rr = api("POST", "/api/vouchers/detect-reversals")
check("识别冲销关系", st == 200 and rr["marked"] >= 1, f"st={st} {rr}")
st, ra0d = api("GET", f"/api/vouchers/{ra0['id']}")
check("识别后原凭证显示已红冲",
      st == 200 and ra0d["is_reversed"] and ra0d["reversed_by"][0]["id"] == ra1["id"],
      str(ra0d)[:200])
st, ra1d = api("GET", f"/api/vouchers/{ra1['id']}")
check("识别后冲销凭证指向原凭证", st == 200 and ra1d["reverse_of_id"] == ra0["id"],
      str(ra1d)[:200])
st, rr2 = api("POST", "/api/vouchers/detect-reversals")
check("重复识别幂等", st == 200 and rr2["marked"] == 0, f"st={st} {rr2}")

print("== 16. 多笔计提工资 × 结转本期损益（独立账套 / 2060 年） ==")
# 同一期间多笔计提工资时：上期金额要合计、结转本期损益要按合计结转，
# 且父科目（非末级）自身发生额也要结平，否则利润表与本年利润对不上、期末结不了账
BQ = "book_id=e2e_ms"
st, _ = api("DELETE", "/api/booksets/e2e_ms")
st, bk = api("POST", "/api/booksets", {"id": "e2e_ms", "name": "多笔工资结转",
                                      "opening_year": "2060"})
check("建账套（多笔工资）", st == 200, f"st={st} {bk}")
st, acc2 = api("GET", f"/api/accounts?{BQ}")
acc2_id = {a["code"]: a["id"] for a in acc2}
st, _ = api("PUT", f"/api/accounts/openings/save?{BQ}", {"year": "2060", "rows": [
    {"account_id": acc2_id["1002"], "debit": 200000},
    {"account_id": acc2_id["3001"], "credit": 200000}]})
eq("多笔工资账套期初", st, 200)
st, _ = api("POST", f"/api/vouchers?{BQ}", {"date": "2060-01-06", "entries": [
    {"account_id": acc2_id["1002"], "summary": "销售", "debit": 103000},
    {"account_id": acc2_id["5001"], "summary": "销售", "credit": 100000},
    {"account_id": acc2_id["222101"], "summary": "销售", "credit": 3000}]})
eq("多笔工资账套业务凭证", st, 200)
st1, s1 = api("POST", f"/api/carryover/salary?{BQ}", {"period": "2060-01", "amount": 4000})
st2, s2 = api("POST", f"/api/carryover/salary?{BQ}", {"period": "2060-01", "amount": 6000})
check("同期两笔计提工资各自成凭证",
      st1 == 200 and st2 == 200 and s1["voucher_no"] != s2["voucher_no"],
      f"{st1} {s1} {st2} {s2}")
st, pv = api("GET", f"/api/carryover/preview/profit?period=2060-01&{BQ}")
eq("结转损益预览：费用合计 10000", (st, pv.get("total_expense")), (200, 10000.0))
eq("结转损益预览：净利润 90000", pv.get("net_profit"), 90000.0)
st, pf = api("POST", f"/api/carryover/profit?{BQ}", {"period": "2060-01"})
check("多笔工资结转本期损益成功", st == 200 and pf["amount"] == 100000, f"st={st} {pf}")
st, glm0 = api("GET", f"/api/books/balance-table?period=2060-01&{BQ}")
row3103 = next(r for r in glm0["rows"] if r["code"] == "3103")
eq("本年利润贷方 90000", row3103["closing_credit"], 90000.0)
st, inc0 = api("GET", f"/api/reports/income?period=2060-01&mode=month&{BQ}")
im0 = {r["name"].strip(): r for r in inc0["rows"]}
eq("利润表净利润 90000", im0["四、净利润（净亏损以“-”号填列）"]["current"], 90000.0)
st, bsm0 = api("GET", f"/api/reports/balance-sheet?period=2060-01&{BQ}")
eq("多笔工资资产负债表平衡", (st, bsm0.get("balanced")), (200, True))
st, pvs = api("GET", f"/api/carryover/preview/salary?period=2060-02&{BQ}")
eq("下期按上期金额 = 两笔合计 10000", pvs.get("suggested_amount"), 10000.0)
st, pv2 = api("GET", f"/api/carryover/preview/salary?period=2060-03&{BQ}")
eq("再下期仍取最近期间合计", pv2.get("suggested_amount"), 10000.0)

print("== 17. 以前年度损益调整 × 利润表（独立账套 / 2061 年） ==")
# 其它系统导入的账里，「结转冲销以前年度费用凭证形成的贷方，不计入本年损益」这类
# 以前年度损益调整凭证（损益类 ↔ 未分配利润）曾按摘要关键词被当成「结转本期损益」
# 从利润表整张剔除，而它的对手方红字冲销仍留在损益里 → 本期费用变成大额负数。
BP = "book_id=e2e_py"
st, _ = api("DELETE", "/api/booksets/e2e_py")
st, bkp = api("POST", "/api/booksets", {"id": "e2e_py", "name": "以前年度损益调整",
                                       "opening_year": "2061"})
check("建账套（以前年度损益调整）", st == 200, f"st={st} {bkp}")
st, accp = api("GET", f"/api/accounts?{BP}")
accp_id = {a["code"]: a["id"] for a in accp}
st, _ = api("PUT", f"/api/accounts/openings/save?{BP}", {"year": "2061", "rows": [
    {"account_id": accp_id["1002"], "debit": 200000},
    {"account_id": accp_id["3001"], "credit": 200000}]})
eq("以前年度损益调整账套期初", st, 200)
pysum = "结转 9 月冲销 2019–2020 年费用凭证形成的贷方，不计入 2061 年度损益"
wb = Workbook()
ws = wb.active
ws.append(["凭证类别", "凭证号", "凭证日期", "附单据数", "摘要", "科目编码", "科目名称",
           "借方金额", "贷方金额"]
          + [""] * 17 + ["币种", "汇率", "制单人", "审核人"])
def _py_row(no, summary, code, name, debit, credit):
    return (["记", no, "2061-09-30", 1, summary, code, name, debit, credit]
            + [""] * 17 + ["CNY", 1, "测试制单", "测试审核"])
ws.append(_py_row("001", "提现收入", "1002", "银行存款", 10000, 0))
ws.append(_py_row("001", "提现收入", "5001", "主营业务收入", 0, 10000))
ws.append(_py_row("002", "计提 2061 9月份工资", "560201", "管理费用_管理人员职工薪酬", 4500, 0))
ws.append(_py_row("002", "计提 2061 9月份工资", "221101", "应付职工薪酬_应付职工工资", 0, 4500))
ws.append(_py_row("003", "冲销 2020 年计提工资", "221101", "应付职工薪酬_应付职工工资", 20000, 0))
ws.append(_py_row("003", "冲销 2020 年计提工资", "560201", "管理费用_管理人员职工薪酬", 0, 20000))
ws.append(_py_row("004", pysum, "560201", "管理费用_管理人员职工薪酬", 20000, 0))
ws.append(_py_row("004", pysum, "3104", "利润分配", 0, 20000))
buf = io.BytesIO()
wb.save(buf)
buf.seek(0)
boundary = "----pyboundary7"
body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
        f"filename=\"prior_year.xlsx\"\r\nContent-Type: "
        f"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet\r\n\r\n").encode() \
    + buf.read() + f"\r\n--{boundary}--\r\n".encode()
req = urllib.request.Request(BASE + "/api/data/import/vouchers?" + BP, data=body, method="POST")
req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
with urllib.request.urlopen(req) as r:
    impy = json.loads(r.read())
check("导入含以前年度损益调整的凭证", r.status == 200 and impy["created"] == 4, str(impy)[:200])
check("导入时未把以前年度损益调整当作结转本期损益",
      impy.get("carryover_corrected") == 0, str(impy)[:200])
st, incp = api("GET", f"/api/reports/income?period=2061-09&mode=month&{BP}")
imp_ = {r["name"].strip(): r for r in incp["rows"]}
eq("本年管理费用只含本期计提工资", imp_["管理费用"]["current"], 4500.0)
eq("本年净利润为本期真实成果", imp_["四、净利润（净亏损以“-”号填列）"]["current"], 5500.0)
st, _ = api("POST", f"/api/carryover/profit?{BP}", {"period": "2061-09"})
st, bt7 = api("GET", f"/api/books/balance-table?period=2061-09&{BP}")
r3103 = next(r for r in bt7["rows"] if r["code"] == "3103")
eq("结转后本年利润 = 利润表净利润",
   round((r3103["closing_credit"] or 0) - (r3103["closing_debit"] or 0), 2), 5500.0)
st, bsp = api("GET", f"/api/reports/balance-sheet?period=2061-09&{BP}")
eq("以前年度损益调整账套报表平衡", (st, bsp.get("balanced")), (200, True))
bp = {r["name"]: r for r in bsp["rows"]}
eq("未分配利润变动 = 净利润 + 以前年度损益调整",
   round(bp["未分配利润"]["ending"] - bp["未分配利润"]["beginning"], 2), 25500.0)
st, rsc = api("POST", f"/api/vouchers/detect-carryover?{BP}")
check("重新识别结转幂等（无新增/无纠正）",
      st == 200 and rsc["corrected"] == 0, f"st={st} {rsc}")

print("== 18. 利润表季报口径（独立账套 / 2062 年） ==")
# 季报曾把「本季金额」算成季度最后一个月、「本年累计」算成本季累计，
# quarter 字段又反过来取本年累计 —— 只在一季度蒙对，二季度起全错。
BQ = "book_id=e2e_qr"
st, _ = api("DELETE", "/api/booksets/e2e_qr")
st, bkq = api("POST", "/api/booksets", {"id": "e2e_qr", "name": "利润表季报",
                                        "opening_year": "2062"})
check("建账套（利润表季报）", st == 200, f"st={st} {bkq}")
st, accq = api("GET", f"/api/accounts?{BQ}")
accq_id = {a["code"]: a["id"] for a in accq}
st, _ = api("PUT", f"/api/accounts/openings/save?{BQ}", {"year": "2062", "rows": [
    {"account_id": accq_id["1002"], "debit": 300000},
    {"account_id": accq_id["3001"], "credit": 300000}]})
eq("季报账套期初", st, 200)
for _i, _m in enumerate(["01", "02", "03", "04", "05", "06"], 1):
    _amt = _i * 1000
    st, _ = api("POST", f"/api/vouchers?{BQ}", {"date": f"2062-{_m}-15", "vtype": "记", "entries": [
        {"account_id": accq_id["1002"], "summary": "收款", "debit": _amt, "credit": 0},
        {"account_id": accq_id["5001"], "summary": "收入", "debit": 0, "credit": _amt}]})
    eq(f"{_m} 月收入凭证 {_amt}", st, 200)
st, incq2 = api("GET", f"/api/reports/income?period=2062-06&mode=quarter&{BQ}")
q2map = {r["name"].strip(): r for r in incq2["rows"]}
eq("二季度本季金额 = 4–6 月合计 15000", q2map["一、营业收入"]["current"], 15000.0)
eq("二季度本年累计 = 1–6 月合计 21000", q2map["一、营业收入"]["ytd"], 21000.0)
eq("quarter 字段 = 本季 15000", q2map["一、营业收入"]["quarter"], 15000.0)
eq("季报期间起止 04–06",
   (incq2["from_period"], incq2["to_period"]), ("2062-04", "2062-06"))
st, inm = api("GET", f"/api/reports/income?period=2062-05&mode=quarter&{BQ}")
nmap = {r["name"].strip(): r for r in inm["rows"]}
eq("季度中间月份本季 = 4–5 月 9000", nmap["一、营业收入"]["current"], 9000.0)
eq("季度中间月份累计 = 1–5 月 15000", nmap["一、营业收入"]["ytd"], 15000.0)

print("== 19. 报表表样栏次（现金流量表 4 栏 / 季报 7 栏） ==")
# 现金流量表要有「项目 / 行次 / 本月金额 / 本年累计金额」四栏；
# 利润表季报、现金流量表季报要有「项目 / 行次 / 本年累计 / 四个季度」七栏，
# 且当前季度之后的季度列留空。
st, cf4 = api("GET", f"/api/reports/cashflow-table?period=2062-06&{BQ}")
eq("现金流量表四栏表头", cf4["columns"],
   ["项目", "行次", "本月金额", "本年累计金额"])
_cf4 = {r["name"].strip(): r for r in cf4["rows"]}
eq("现金流量表本月金额 = 6 月 6000", _cf4["销售产成品、商品、提供劳务收到的现金"]["cells"][0], 6000.0)
eq("现金流量表本年累计金额 = 1–6 月 21000", _cf4["销售产成品、商品、提供劳务收到的现金"]["cells"][1], 21000.0)
eq("现金流量表每行都有行次且连续", [r["line_no"] for r in cf4["rows"]],
   list(range(1, len(cf4["rows"]) + 1)))
eq("现金流量表期末现金 = 账面现金 321000",
   (_cf4["五、期末现金余额"]["cells"][1], cf4["book_ending_cash"], cf4["balanced"]),
   (321000.0, 321000.0, True))
st, iq7 = api("GET", f"/api/reports/income-quarter?period=2062-06&{BQ}")
eq("利润表季报七栏表头", iq7["columns"],
   ["项目", "行次", "本年累计", "第一季度", "第二季度", "第三季度", "第四季度"])
_iq7 = {r["name"].strip(): r for r in iq7["rows"]}
eq("利润表季报本年累计 21000 / 一季度 6000 / 二季度 15000",
   (_iq7["一、营业收入"]["cells"][0], _iq7["一、营业收入"]["cells"][1],
    _iq7["一、营业收入"]["cells"][2]), (21000.0, 6000.0, 15000.0))
eq("利润表季报行次为 1（营业收入）", _iq7["一、营业收入"]["line_no"], 1)
eq("利润表季报当前季度的下一季度留空",
   [_iq7["一、营业收入"]["cells"][3], _iq7["一、营业收入"]["cells"][4]], [None, None])
st, cq7 = api("GET", f"/api/reports/cashflow-quarter?period=2062-06&{BQ}")
eq("现金流量表季报七栏表头", cq7["columns"], iq7["columns"])
_cq7 = {r["name"].strip(): r for r in cq7["rows"]}
eq("现金流量表季报一季度 6000 / 二季度 15000",
   (_cq7["销售产成品、商品、提供劳务收到的现金"]["cells"][1],
    _cq7["销售产成品、商品、提供劳务收到的现金"]["cells"][2]), (6000.0, 15000.0))
eq("现金流量表季报三季度留空", _cq7["销售产成品、商品、提供劳务收到的现金"]["cells"][3], None)
st, rawcf = api("GET", f"/api/reports/export/cashflow?period=2062-06&{BQ}", raw=True)
_ws = load_workbook(io.BytesIO(rawcf)).active
eq("导出现金流量表四栏表头", [c.value for c in _ws[1]],
   ["项目", "行次", "本月金额", "本年累计金额"])
st, rawcq = api("GET", f"/api/reports/export/cashflow-quarter?period=2062-06&{BQ}", raw=True)
_ws = load_workbook(io.BytesIO(rawcq)).active
eq("导出现金流量表季报七栏表头", [c.value for c in _ws[1]], iq7["columns"])
st, rawiq = api("GET", f"/api/reports/export/income-quarter?period=2062-06&{BQ}", raw=True)
_ws = load_workbook(io.BytesIO(rawiq)).active
eq("导出利润表季报七栏表头", [c.value for c in _ws[1]], iq7["columns"])
_row = next(r for r in _ws.iter_rows(min_row=2, values_only=True) if r[0] == "一、营业收入")
eq("导出利润表季报行次与季度值", (_row[1], _row[2], _row[3]), (1, 21000.0, 6000.0))
eq("导出利润表季报空季度", (_row[5] in (None, ""), _row[6] in (None, "")), (True, True))

print("== 20. 现金流量表按对方科目拆分（本年累计 / 季报各季度） ==")
# 曾按「凭证上金额最大的那个对方科目」整笔归类：工资(202)与其他应付款(204)、
# 社保单位(202)与个人代扣(204)混在一张付款凭证里就互相串账；两个对方科目金额相等时
# 结果还取决于分录顺序。修复后按对方科目比例拆分，各自归入自己的现金流量项目。
BC = "book_id=e2e_cfx"
st, _ = api("DELETE", "/api/booksets/e2e_cfx")
st, bkc = api("POST", "/api/booksets", {"id": "e2e_cfx", "name": "现金流量拆分",
                                        "opening_year": "2063"})
check("建账套（现金流量拆分）", st == 200, f"st={st} {bkc}")
st, accc = api("GET", f"/api/accounts?{BC}")
cid = {a["code"]: a["id"] for a in accc}
st, _ = api("PUT", f"/api/accounts/openings/save?{BC}", {"year": "2063", "rows": [
    {"account_id": cid["1002"], "debit": 200000},
    {"account_id": cid["3001"], "credit": 200000}]})
eq("拆分账套期初", st, 200)


def _v(date, lines):
    return api("POST", f"/api/vouchers?{BC}", {
        "date": date, "vtype": "记",
        "entries": [{"account_id": cid[c], "summary": s, "debit": d, "credit": cr}
                    for c, s, d, cr in lines]})


eq("工资与其他应付款混付（202/204 · 先把 221101 放前面）",
   _v("2063-01-10", [("221101", "发工资", 6000, 0),
                     ("2241", "还往来款", 4000, 0),
                     ("1002", "付款", 0, 10000)])[0], 200)
eq("相等金额混付（204 · 先把 2241 放前面）",
   _v("2063-01-12", [("2241", "社保个人部分", 2500, 0),
                     ("221103", "社保单位部分", 2500, 0),
                     ("1002", "付款", 0, 5000)])[0], 200)
eq("红字冲销混付",
   _v("2063-01-20", [("221101", "红冲多发工资", -1000, 0),
                     ("2241", "红冲往来款", -500, 0),
                     ("1002", "红冲付款", 0, -1500)])[0], 200)
eq("含税销售收现（销项税随销售归类）",
   _v("2063-02-10", [("1002", "销售收现", 10300, 0),
                     ("5001", "销售", 0, 10000),
                     ("222101", "销项税额", 0, 300)])[0], 200)
eq("单独缴纳增值税（进 203）",
   _v("2063-02-20", [("222101", "缴税", 300, 0),
                     ("1002", "缴税", 0, 300)])[0], 200)
st, cfs = api("GET", f"/api/reports/cashflow?from_period=2063-01&to_period=2063-02&{BC}")
csm = {r["name"]: r["amount"] for r in cfs["rows"]}
eq("职工薪酬 = 6000-1000+2500 = 7500（不再被其他应付款挤掉）",
   csm["支付给职工以及为职工支付的现金"], 7500.0)
eq("支付其他 = 4000+2500-500 = 6000",
   csm["支付其他与经营活动有关的现金"], 6000.0)
eq("销售收现按含税额 10300", csm["销售商品、提供劳务收到的现金"], 10300.0)
eq("支付的税费只含单独缴纳的 300", csm["支付的各项税费"], 300.0)
eq("经营活动净额 = 10300-7500-6000-300", csm["经营活动产生的现金流量净额"], -3500.0)
eq("期末现金与账面一致", (cfs["balanced"], cfs["book_ending_cash"]), (True, 196500.0))
st, cft = api("GET", f"/api/reports/cashflow-table?period=2063-02&{BC}")
_tree = {r["name"].strip(): r for r in cft["rows"]}
eq("四栏表 本年累计 · 支付的职工薪酬 7500",
   _tree["支付的职工薪酬"]["cells"][1], 7500.0)
eq("四栏表 本年累计 · 支付其他 6000",
   _tree["支付其他与经营活动有关的现金"]["cells"][1], 6000.0)
eq("四栏表 本月（2 月）· 支付的职工薪酬 0",
   _tree["支付的职工薪酬"]["cells"][0], 0.0)
st, cfq = api("GET", f"/api/reports/cashflow-quarter?period=2063-02&{BC}")
_q = {r["name"].strip(): r for r in cfq["rows"]}
eq("季报 一季度列 · 职工薪酬 7500 / 支付其他 6000",
   (_q["支付的职工薪酬"]["cells"][1], _q["支付其他与经营活动有关的现金"]["cells"][1]),
   (7500.0, 6000.0))
eq("季报 二季度列留空（所选期间在 1 季度）",
   _q["支付的职工薪酬"]["cells"][2], None)
eq("季报 本年累计 = 一季度合计",
   round(_q["支付其他与经营活动有关的现金"]["cells"][0]
         - _q["支付其他与经营活动有关的现金"]["cells"][1], 2), 0.0)
st, _ = api("POST", f"/api/settings/cashflow-map?{BC}",
            {"account_id": cid["2241"], "cashflow_code": "202"})
eq("改对照表：2241 → 202", st, 200)
st, cfs2 = api("GET", f"/api/reports/cashflow?from_period=2063-01&to_period=2063-02&{BC}")
csm2 = {r["name"]: r["amount"] for r in cfs2["rows"]}
eq("改对照表后报表即时重算（薪酬 13500 / 其他 0）",
   (csm2["支付给职工以及为职工支付的现金"], csm2["支付其他与经营活动有关的现金"]),
   (13500.0, 0.0))

print("\n" + "=" * 50)
print(f"通过 {PASS} 项，失败 {FAIL} 项")
if failures:
    print("失败明细：")
    for f in failures:
        print("  -", f)
sys.exit(1 if FAIL else 0)
