"""报表表样栏次回归测试（独立账套 lay / 会计年度 2071）

对应用户要求：
1. 现金流量表：项目 | 行次 | 本月金额 | 本年累计金额（4 栏）；
2. 利润表季报、现金流量表季报：项目 | 行次 | 本年累计 | 第一季度 | 第二季度 |
   第三季度 | 第四季度（7 栏），所选月份所在季度为 n，则 n+1 季度起各值为空。

手工推演（2071 年，期初 银行存款 300000 / 实收资本 300000）：
  1–6 月每月销售收款 10000/20000/30000/40000/50000/60000（合计 210000），
  每月计提工资 1000（合计 6000）。
  → 一季度 60000、二季度 150000、二季度末累计 210000；
     二季度经营现金净额 150000、期初现金 360000、期末 510000。
"""
import io

import pytest
from openpyxl import Workbook, load_workbook

from conftest import api, delete, get, post, put, upload

B = "book_id=lay"

HEADERS = [
    "凭证类别", "凭证号", "凭证日期", "附单据数", "摘要", "科目编码", "科目名称",
    "借方金额", "贷方金额",
    "项目编码", "项目", "客户编码", "客户", "供应商编码", "供应商",
    "部门编码", "部门", "员工编码", "员工", "存货编码", "存货",
    "规格型号", "数量", "计量单位", "单价", "外币金额", "币种", "汇率", "制单人", "审核人",
]

MONTHLY_REVENUE = {"01": 10000, "02": 20000, "03": 30000,
                   "04": 40000, "05": 50000, "06": 60000}

CF_COLS = ["项目", "行次", "本月金额", "本年累计金额"]
Q_COLS = ["项目", "行次", "本年累计", "第一季度", "第二季度", "第三季度", "第四季度"]

REV = "一、营业收入"
CF_SALE = " 销售产成品、商品、提供劳务收到的现金"
CF_END = "五、期末现金余额"
CF_BEGIN = "加：期初现金余额"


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


def table(path):
    st, data = get(p(path))
    assert st == 200, data
    return data


def cell(path, name, col):
    """取某报表行、某栏的值（col 为 columns 中的列名）"""
    data = table(path)
    idx = data["columns"].index(col)
    for r in data["rows"]:
        if r["name"] == name:
            return r["cells"][idx - 2]
    raise AssertionError(f"报表无此行：{name}")


def xlsx_rows(raw):
    ws = load_workbook(io.BytesIO(raw)).active
    headers = [c.value for c in ws[1]]
    return headers, list(ws.iter_rows(min_row=2, values_only=True))


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/lay")
    st, r = post("/api/booksets", {"id": "lay", "name": "报表表样", "opening_year": "2071"})
    assert st == 200, r
    st, r = put(p("/api/accounts/openings/save"), {"year": "2071", "rows": [
        {"account_id": aid("1002"), "debit": 300000},
        {"account_id": aid("3001"), "credit": 300000}]})
    assert st == 200, r

    rows = []
    for i, m in enumerate(sorted(MONTHLY_REVENUE), 1):
        amt = MONTHLY_REVENUE[m]
        rows.append(row(f"R{i:02d}", f"2071-{m}-15", f"{m} 月销售收款", "1002", "银行存款", amt, 0))
        rows.append(row(f"R{i:02d}", f"2071-{m}-15", f"{m} 月销售收款", "5001", "主营业务收入", 0, amt))
        rows.append(row(f"S{i:02d}", f"2071-{m}-25", f"计提 {m} 月工资", "560201",
                        "管理费用_管理人员职工薪酬", 1000, 0))
        rows.append(row(f"S{i:02d}", f"2071-{m}-25", f"计提 {m} 月工资", "221101",
                        "应付职工薪酬_应付职工工资", 0, 1000))
    st, r = upload(p("/api/data/import/vouchers"), "layout_vouchers.xlsx", xlsx(rows))
    assert st == 200, r
    assert r["created"] == 12, r
    yield
    delete("/api/booksets/lay")


class TestCashflowFourColumns:
    """现金流量表：项目 | 行次 | 本月金额 | 本年累计金额"""

    def test_四栏表头(self):
        assert table("/api/reports/cashflow-table?period=2071-06")["columns"] == CF_COLS

    def test_本月金额与本年累计(self):
        assert cell("/api/reports/cashflow-table?period=2071-06", CF_SALE, "本月金额") == 60000
        assert cell("/api/reports/cashflow-table?period=2071-06", CF_SALE, "本年累计金额") == 210000

    def test_期末现金等于账面现金(self):
        data = table("/api/reports/cashflow-table?period=2071-06")
        end = cell("/api/reports/cashflow-table?period=2071-06", CF_END, "本年累计金额")
        assert end == 510000
        assert data["book_ending_cash"] == 510000 and data["balanced"] is True

    def test_期初现金为月初余额(self):
        # 5 月末银行存款 300000 + (1..5 月收款 150000) = 450000
        assert cell("/api/reports/cashflow-table?period=2071-06", CF_BEGIN, "本月金额") == 450000
        # 本年累计列：年初 300000
        assert cell("/api/reports/cashflow-table?period=2071-06", CF_BEGIN, "本年累计金额") == 300000

    def test_每行都有行次且连续(self):
        data = table("/api/reports/cashflow-table?period=2071-06")
        nos = [r["line_no"] for r in data["rows"]]
        assert nos == list(range(1, len(data["rows"]) + 1))

    def test_区间口径第三栏为区间金额(self):
        data = table("/api/reports/cashflow-table?from_period=2071-04&to_period=2071-06")
        assert data["columns"] == ["项目", "行次", "区间金额", "本年累计金额"]
        assert cell("/api/reports/cashflow-table?from_period=2071-04&to_period=2071-06",
                    CF_SALE, "区间金额") == 150000

    def test_年度口径第三栏为本年金额(self):
        data = table("/api/reports/cashflow-table?year=2071")
        assert data["columns"] == ["项目", "行次", "本年金额", "本年累计金额"]
        assert data["from_period"] == "2071-01" and data["to_period"] == "2071-12"

    def test_导出四栏与接口一致(self):
        raw = api("GET", p("/api/reports/export/cashflow?period=2071-06"), raw=True)[1]
        headers, rows = xlsx_rows(raw)
        assert headers == CF_COLS
        target = next(r for r in rows if r[0] == CF_SALE)
        assert target[1] >= 1  # 行次
        assert target[2] == 60000 and target[3] == 210000


class TestIncomeQuarterSevenColumns:
    """利润表季报：项目 | 行次 | 本年累计 | 第一季度..第四季度"""

    def test_七栏表头(self):
        data = table("/api/reports/income-quarter?period=2071-06")
        assert data["columns"] == Q_COLS
        assert data["current_quarter"] == 2

    def test_本年累计与各季度列(self):
        path = "/api/reports/income-quarter?period=2071-06"
        assert cell(path, REV, "本年累计") == 210000
        assert cell(path, REV, "第一季度") == 60000
        assert cell(path, REV, "第二季度") == 150000

    def test_当前季度的下一季度为空(self):
        path = "/api/reports/income-quarter?period=2071-06"
        assert cell(path, REV, "第三季度") is None
        assert cell(path, REV, "第四季度") is None

    def test_一季度时后续季度全空(self):
        path = "/api/reports/income-quarter?period=2071-03"
        assert cell(path, REV, "第一季度") == 60000
        for col in ("第二季度", "第三季度", "第四季度"):
            assert cell(path, REV, col) is None

    def test_季中月份本年累计到所选月份(self):
        # 本年累计 1–5 月 = 150000；当前季度只算 4+5 月 = 90000（6 月不计入）
        path = "/api/reports/income-quarter?period=2071-05"
        assert cell(path, REV, "本年累计") == 150000
        assert cell(path, REV, "第二季度") == 90000
        assert cell(path, REV, "第三季度") is None
        assert (cell(path, REV, "第一季度") + cell(path, REV, "第二季度")
                == cell(path, REV, "本年累计"))

    def test_全年四个季度都填数(self):
        path = "/api/reports/income-quarter?period=2071-12"
        assert cell(path, REV, "第一季度") == 60000
        assert cell(path, REV, "第二季度") == 150000
        assert cell(path, REV, "第三季度") == 0
        assert cell(path, REV, "第四季度") == 0

    def test_行次连续且覆盖全部表样行(self):
        data = table("/api/reports/income-quarter?period=2071-06")
        nos = [r["line_no"] for r in data["rows"]]
        assert nos == list(range(1, len(data["rows"]) + 1))
        assert len(nos) == 32

    def test_季度之和等于本年累计(self):
        path = "/api/reports/income-quarter?period=2071-06"
        s = cell(path, REV, "第一季度") + cell(path, REV, "第二季度")
        assert s == cell(path, REV, "本年累计") == 210000

    def test_净利润行按同样口径(self):
        np = '四、净利润（净亏损以"－"号填列）'
        path = "/api/reports/income-quarter?period=2071-06"
        assert cell(path, np, "本年累计") == 204000
        assert cell(path, np, "第一季度") == 57000
        assert cell(path, np, "第二季度") == 147000

    def test_导出七栏与接口一致(self):
        raw = api("GET", p("/api/reports/export/income-quarter?period=2071-06"), raw=True)[1]
        headers, rows = xlsx_rows(raw)
        assert headers == Q_COLS
        target = next(r for r in rows if r[0] == REV)
        assert target[1] == 1  # 行次
        assert (target[2], target[3], target[4]) == (210000, 60000, 150000)
        assert target[5] in (None, "") and target[6] in (None, "")


class TestCashflowQuarterSevenColumns:
    """现金流量表季报：项目 | 行次 | 本年累计 | 第一季度..第四季度"""

    def test_七栏表头(self):
        data = table("/api/reports/cashflow-quarter?period=2071-06")
        assert data["columns"] == Q_COLS
        assert data["current_quarter"] == 2

    def test_各季度经营活动现金流入(self):
        path = "/api/reports/cashflow-quarter?period=2071-06"
        assert cell(path, CF_SALE, "本年累计") == 210000
        assert cell(path, CF_SALE, "第一季度") == 60000
        assert cell(path, CF_SALE, "第二季度") == 150000
        assert cell(path, CF_SALE, "第三季度") is None
        assert cell(path, CF_SALE, "第四季度") is None

    def test_季度期初现金按季初余额(self):
        path = "/api/reports/cashflow-quarter?period=2071-06"
        assert cell(path, CF_BEGIN, "本年累计") == 300000
        assert cell(path, CF_BEGIN, "第一季度") == 300000
        assert cell(path, CF_BEGIN, "第二季度") == 360000

    def test_季度期末现金(self):
        path = "/api/reports/cashflow-quarter?period=2071-06"
        assert cell(path, CF_END, "第一季度") == 360000
        assert cell(path, CF_END, "第二季度") == 510000
        assert cell(path, CF_END, "本年累计") == 510000

    def test_一季度时后续季度全空(self):
        path = "/api/reports/cashflow-quarter?period=2071-03"
        assert cell(path, CF_SALE, "第一季度") == 60000
        for col in ("第二季度", "第三季度", "第四季度"):
            assert cell(path, CF_SALE, col) is None

    def test_表头行为空但保留行次(self):
        data = table("/api/reports/cashflow-quarter?period=2071-06")
        head = next(r for r in data["rows"] if r["type"] == "head")
        assert head["line_no"] == 1 and all(v is None for v in head["cells"])

    def test_导出七栏与接口一致(self):
        raw = api("GET", p("/api/reports/export/cashflow-quarter?period=2071-06"), raw=True)[1]
        headers, rows = xlsx_rows(raw)
        assert headers == Q_COLS
        target = next(r for r in rows if r[0] == CF_SALE)
        assert (target[2], target[3], target[4]) == (210000, 60000, 150000)
        assert target[5] in (None, "") and target[6] in (None, "")

    def test_导出与账面现金勾稽(self):
        raw = api("GET", p("/api/reports/export/cashflow-quarter?period=2071-06"), raw=True)[1]
        _headers, rows = xlsx_rows(raw)
        end = next(r for r in rows if r[0] == CF_END)
        book = get(p("/api/reports/cashflow-table?period=2071-06"))[1]["book_ending_cash"]
        assert end[2] == book == 510000
