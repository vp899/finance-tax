"""利润表季报口径回归测试（独立账套 qr / 会计年度 2051）

对应用户反馈：“发现利润表季报的计算有误”。

现象（修复前，`GET /api/reports/income?period=2051-06&mode=quarter`）：
- 「本季金额」列只有 2051-06 一个月的数（40,000+50,000+60,000 的季度合计只显示 60,000）；
- 「本年累计金额」列被当成“本季累计”，从 4 月起算，1–3 月的 60,000 整块丢掉；
- 返回里的 quarter 字段取的又是“本年累计”，只在一季度（1–3 月恰好同一起点）时蒙对。

根因：`ledger.income_statement` 的 quarter 分支算出季度首月 `from_p` 之后，
- 当期仍用 `pl_components(db, period, period)`（当月）；
- 本年累计用 `pl_components(db, from_p, period)`（本季起点，而不是年初）；
- `seq_rows` 在季度模式下取 `ytd_rows`，于是 quarter 字段 = 本年累计。
三处口径互相串位。

修复（见 FIXES.md V26，`backend/app/services/ledger.py`）：
1. quarter 当期 = 季度首月..period；
2. 本年累计恒从 `{year}-01` 起算（月报/季报/区间一致）；
3. `quarter`（本季/区间金额）列：季报=本季合计、区间=区间合计、月报=本季累计；
4. 顺带对齐 `_leaf_sum` 的口径（末级 + 自身有记账的非末级损益科目），
   避免营业收入/营业成本少算、利润表与“本年利润”对不上。

手工推演（2051 年，期初 银行存款 300000 / 实收资本 300000）：
  1–6 月每月收入 10000/20000/30000/40000/50000/60000（合计 210000），
  每月计提工资 1000（合计 6000）。
  → 一季度 60000、二季度 150000、上半年 210000；
     季报 2051-06：本季 150000、本年累计 210000、净利润本季 147000 / 累计 204000。
"""
import io

import pytest
from openpyxl import Workbook, load_workbook

from conftest import api, delete, get, post, put, upload

B = "book_id=qr"

HEADERS = [
    "凭证类别", "凭证号", "凭证日期", "附单据数", "摘要", "科目编码", "科目名称",
    "借方金额", "贷方金额",
    "项目编码", "项目", "客户编码", "客户", "供应商编码", "供应商",
    "部门编码", "部门", "员工编码", "员工", "存货编码", "存货",
    "规格型号", "数量", "计量单位", "单价", "外币金额", "币种", "汇率", "制单人", "审核人",
]

MONTHLY_REVENUE = {"01": 10000, "02": 20000, "03": 30000,
                   "04": 40000, "05": 50000, "06": 60000}
MONTHLY_SALARY = {m: 1000 for m in MONTHLY_REVENUE}


def p(path):
    return path + ("&" if "?" in path else "?") + B


def aid(code):
    for a in get(p("/api/accounts"))[1]:
        if a["code"] == code:
            return a["id"]
    raise AssertionError(f"科目不存在：{code}")


def row(no, date, summary, code, name, debit=0, credit=0):
    values = {
        "凭证类别": "记", "凭证号": no, "凭证日期": date, "附单据数": 1,
        "摘要": summary, "科目编码": code, "科目名称": name,
        "借方金额": debit, "贷方金额": credit,
        "币种": "CNY", "汇率": 1, "制单人": "张三", "审核人": "李四",
    }
    return [values.get(h, "") for h in HEADERS]


def xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "凭证导入"
    ws.append(HEADERS)
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def income(mode, period):
    rows = get(p(f"/api/reports/income?period={period}&mode={mode}"))[1]
    return {r["name"]: r for r in rows["rows"]}, rows


def cur(mode, period, name):
    return income(mode, period)[0][name]["current"]


def qtr(period, name):
    return income("quarter", period)[0][name]["quarter"]


def ytd(period, name):
    return income("quarter", period)[0][name]["ytd"]


def month_val(period, name):
    return income("month", period)[0][name]["current"]


REV = "一、营业收入"
NP = "四、净利润（净亏损以“-”号填列）"


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/qr")
    st, r = post("/api/booksets", {"id": "qr", "name": "利润表季报", "opening_year": "2051"})
    assert st == 200, r
    assert put(p("/api/accounts/openings/save"), {"year": "2051", "rows": [
        {"account_id": aid("1002"), "debit": 300000},
        {"account_id": aid("3001"), "credit": 300000}]})[0] == 200

    rows = []
    for i, m in enumerate(sorted(MONTHLY_REVENUE), 1):
        amt = MONTHLY_REVENUE[m]
        rows.append(row(f"R{i:02d}", f"2051-{m}-15", f"{m} 月销售收款", "1002", "银行存款", amt, 0))
        rows.append(row(f"R{i:02d}", f"2051-{m}-15", f"{m} 月销售收款", "5001", "主营业务收入", 0, amt))
        sal = MONTHLY_SALARY[m]
        rows.append(row(f"S{i:02d}", f"2051-{m}-25", f"计提 {m} 月工资", "560201",
                        "管理费用_管理人员职工薪酬", sal, 0))
        rows.append(row(f"S{i:02d}", f"2051-{m}-25", f"计提 {m} 月工资", "221101",
                        "应付职工薪酬_应付职工工资", 0, sal))
    st, r = upload(p("/api/data/import/vouchers"), "quarter_vouchers.xlsx", xlsx(rows))
    assert st == 200, r
    assert r["created"] == 12, r
    yield
    delete("/api/booksets/qr")


class TestQuarterIncomeStatement:
    """季报三列口径：本季 = 整季合计；本年累计 = 年初至今；quarter 字段 = 本季"""

    def test_二季度本季为整季合计(self):
        # 4+5+6 月 = 40000+50000+60000 = 150000（修复前只有 60000）
        assert cur("quarter", "2051-06", REV) == 150000

    def test_二季度本年累计从年初起算(self):
        # 1–6 月 = 210000（修复前从 4 月起算，只有 150000）
        assert ytd("2051-06", REV) == 210000

    def test_二季度quarter字段即本季(self):
        # quarter 字段应是本季合计（修复前等于本年累计）
        assert qtr("2051-06", REV) == 150000

    def test_一季度本季等于累计(self):
        assert cur("quarter", "2051-03", REV) == 60000
        assert ytd("2051-03", REV) == 60000

    def test_季初首月只算当月(self):
        assert cur("quarter", "2051-04", REV) == 40000
        assert ytd("2051-04", REV) == 100000

    def test_季度中间月份从季初累计(self):
        # 4+5 月 = 90000，本年累计 1–5 月 = 150000
        assert cur("quarter", "2051-05", REV) == 90000
        assert ytd("2051-05", REV) == 150000

    def test_季报也按季度范围返回起止期间(self):
        _, data = income("quarter", "2051-06")
        assert data["from_period"] == "2051-04" and data["to_period"] == "2051-06"

    def test_季报净利润(self):
        # 二季度：150000 - 3000 = 147000；上半年 210000 - 6000 = 204000
        assert cur("quarter", "2051-06", NP) == 147000
        assert ytd("2051-06", NP) == 204000
        assert income("quarter", "2051-06")[1]["net_profit_ytd"] == 204000

    def test_季报本季与月报之和对得上(self):
        months = [month_val(f"2051-{m:02d}", REV) for m in (4, 5, 6)]
        assert sum(months) == cur("quarter", "2051-06", REV) == 150000

    def test_无数据季度为零且累计保留(self):
        assert cur("quarter", "2051-09", REV) == 0
        assert ytd("2051-09", REV) == 210000

    def test_四个季度本季之和等于年度合计(self):
        s = sum(cur("quarter", f"2051-{m}", REV) for m in ("03", "06", "09", "12"))
        r = get(p("/api/reports/income?year=2051"))[1]["rows"]
        total = {x["name"]: x for x in r}[REV]["current"]
        assert s == total == 210000

    def test_月报本季累计(self):
        # 月报：本月 = 5 月 50000，本年累计 = 150000，quarter 字段 = 本季累计 90000
        rows, _ = income("month", "2051-05")
        assert rows[REV]["current"] == 50000
        assert rows[REV]["ytd"] == 150000
        assert rows[REV]["quarter"] == 90000


class TestQuarterAfterCarryover:
    """结转过本期损益之后，季报仍按真实经营成果出表（不双计、不漏计）"""

    def test_逐月结转本期损益后再看季报(self):
        for m in ("01", "02", "03", "04", "05", "06"):
            st, r = post(p("/api/carryover/profit"), {"period": f"2051-{m}"})
            assert st == 200, r
        # 结转凭证被剔除，季报金额不变
        assert cur("quarter", "2051-06", REV) == 150000
        assert ytd("2051-06", REV) == 210000
        assert cur("quarter", "2051-06", NP) == 147000
        assert ytd("2051-06", NP) == 204000

    def test_季报本年累计净利润等于本年利润余额(self):
        tb = get(p("/api/books/trial-balance?period=2051-06"))[1]["rows"]
        profit = next(x for x in tb if x["code"] == "3103")
        assert profit["closing_credit"] == ytd("2051-06", NP) == 204000

    def test_结转后月报与季报口径仍一致(self):
        assert month_val("2051-06", REV) == 60000
        assert sum(month_val(f"2051-{m:02d}", REV) for m in (4, 5, 6)) == 150000


class TestQuarterExport:
    """导出的标准利润表：项目 | 行次 | 本年累计 + 四个季度列，季度列与接口季报一致

    V27 起表样统一为 7 栏（增加“行次”），且当前季度之后的季度列留空（不再填 0）。
    """

    def test_导出季度列与季报接口一致(self):
        raw = api("GET", p("/api/reports/export/income?period=2051-06&mode=quarter"),
                  raw=True)[1]
        wb = load_workbook(io.BytesIO(raw))
        ws = wb.active
        headers = [c.value for c in ws[1]]
        assert headers == ["项目", "行次", "本年累计", "第一季度", "第二季度",
                           "第三季度", "第四季度"]
        col = {h: i for i, h in enumerate(headers)}
        target = None
        for r in ws.iter_rows(min_row=2):
            if r[0].value == REV:
                target = r
                break
        assert target is not None
        assert target[col["行次"]].value == 1
        assert target[col["本年累计"]].value == 210000
        assert target[col["第一季度"]].value == 60000
        assert target[col["第二季度"]].value == 150000
        # 二季度为当前季度，三季度（n+1）起留空
        assert target[col["第三季度"]].value in (None, "")
        assert target[col["第四季度"]].value in (None, "")


class TestNonLeafRevenue:
    """非末级损益科目自身发生额（导入的历史凭证直接记在上级科目）不得漏计"""

    def test_新增下级后上级科目自身发生额仍计入利润表(self):
        st, r = post(p("/api/accounts"), {
            "code": "500101", "name": "商品销售收入", "parent_code": "5001",
            "direction": "C", "category": "income"})
        assert st == 200, r
        assert next(x for x in get(p("/api/accounts"))[1] if x["code"] == "5001")["is_leaf"] is False

        data = xlsx([
            row("N01", "2051-07-10", "导入凭证直接记上级收入科目", "1002", "银行存款", 5000, 0),
            row("N01", "2051-07-10", "导入凭证直接记上级收入科目", "5001", "主营业务收入", 0, 5000),
        ])
        st, r = upload(p("/api/data/import/vouchers"), "nonleaf_revenue.xlsx", data)
        assert st == 200, r

        assert month_val("2051-07", REV) == 5000
        assert cur("quarter", "2051-07", REV) == 5000
        assert ytd("2051-07", REV) == 215000  # 210000 + 5000
