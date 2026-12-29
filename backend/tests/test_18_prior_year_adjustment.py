"""以前年度损益调整 × 利润表口径 回归测试（独立账套 py / 会计年度 2050）

对应用户反馈：“2026 年 9 月份的利润表计算有误”。

现象：导入其它系统的账（含 2021–2024 年工资/社保的红字冲销）后，2026-09 利润表
「管理费用」出现 -82458.77，比本年累计 -64458.77 还大，净利润 +84651.21，
与账簿、本年利润完全对不上。

根因：`carryover.detect_carryover_kind_by_summary` 用 `结转.*(本期)?损益` 匹配摘要，
把会计做的「以前年度损益调整」凭证
    （借 管理费用，贷 未分配利润；摘要“结转 9 月冲销 2022–2024 年费用凭证形成的
      贷方，不计入 2026 年度损益”）
也判成了「结转本期损益」，于是利润表把它整张剔除，而它的对手方——以前年度费用
的红字冲销凭证——仍留在损益里，本期费用瞬间被冲成大额负数。

修复（见 FIXES.md V25）：
1. 结构优先：「损益类科目 ↔ 利润分配（无本年利润）」= 以前年度损益调整，
   一律不识别为结转本期损益（`carryover.is_prior_year_adjustment`）；
2. 摘要兜底：出现「不计入 / 不影响…损益」的否定说法时不再判为结转本期损益
   （`_NEGATED_PL_RE`）；
3. 已导入的老数据可纠正：`sweep_carryover` 扫描时清除误标并撤掉随导入自动登记的
   结转记录；新增接口 `POST /api/vouchers/detect-carryover`。

手工推演（2050 年，期初 银行存款 200000 / 实收资本 200000）：
  09 月：收入 10000；计提工资 4500；冲销 2024 年计提工资 20000（贷管理费用）；
         以前年度损益调整 20000（借管理费用 / 贷未分配利润 310406）；结转本期损益
         → 管理费用 4500、净利润 5500、本年利润 3103 贷 5500
  10 月：收入 1000；冲销 2023 年计提工资 3000；以前年度损益调整 3000；结转本期损益
         → 管理费用 0、净利润 1000（老数据被误标时净利润会错成 4000）
"""
import io
import os
import sqlite3
import sys

import pytest
from openpyxl import Workbook

from conftest import api, delete, get, post, put, upload

# 让测试可以直接引用后端服务模块（纯函数口径测试用）
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

B = "book_id=py"

# 以前年度损益调整凭证的典型摘要（会计在其它系统里的写法）
PRIOR_YEAR_SUMMARY = "结转 9 月冲销 2022–2024 年费用凭证形成的贷方，不计入 2050 年度损益"

HEADERS = [
    "凭证类别", "凭证号", "凭证日期", "附单据数", "摘要", "科目编码", "科目名称",
    "借方金额", "贷方金额",
    "项目编码", "项目", "客户编码", "客户", "供应商编码", "供应商",
    "部门编码", "部门", "员工编码", "员工", "存货编码", "存货",
    "规格型号", "数量", "计量单位", "单价", "外币金额", "币种", "汇率", "制单人", "审核人",
]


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


def income(period):
    rows = get(p(f"/api/reports/income?period={period}&mode=month"))[1]["rows"]
    return {r["name"]: r for r in rows}


def row_value(period, name):
    return income(period)[name]["current"]


def net_profit(period):
    return row_value(period, "四、净利润（净亏损以“-”号填列）")


def balance_row(period, code):
    for r in get(p(f"/api/books/balance-table?period={period}"))[1]["rows"]:
        if r["code"] == code:
            return r
    raise AssertionError(f"余额表没有科目 {code}")


def voucher_by_no(period, source_no):
    rows = get(p(f"/api/vouchers?from_period={period}&to_period={period}&size=200"))[1]["rows"]
    for v in rows:
        if v["source_no"] == source_no:
            return v
    raise AssertionError(f"{period} 没有凭证 {source_no}")


def book_db_path():
    st, info = api("GET", p("/api/data/backup/info"))
    assert st == 200, info
    return info["db_path"]


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/py")
    st, r = post("/api/booksets", {"id": "py", "name": "以前年度损益调整", "opening_year": "2050"})
    assert st == 200, r
    assert put(p("/api/accounts/openings/save"), {"year": "2050", "rows": [
        {"account_id": aid("1002"), "debit": 200000},
        {"account_id": aid("3001"), "credit": 200000}]})[0] == 200
    yield
    delete("/api/booksets/py")


class TestSummaryDetection:
    """摘要识别口径：否定式摘要不得判成结转本期损益（纯函数，不走服务）"""

    def test_否定式摘要不识别为结转本期损益(self):
        from app.services.carryover import detect_carryover_kind_by_summary
        for text in [
            PRIOR_YEAR_SUMMARY,
            "结转冲销以前年度费用形成的贷方，不计入本期损益",
            "以前年度红字冲销，不影响本年损益",
            "结转以前年度费用贷方，不结转损益",
        ]:
            assert detect_carryover_kind_by_summary([text]) != "profit", text

    def test_正常结转本期损益仍能识别(self):
        from app.services.carryover import detect_carryover_kind_by_summary
        for text in ["结转9月损益", "结转本月损益", "结转本期损益", "结转 9 月损益"]:
            assert detect_carryover_kind_by_summary([text]) == "profit", text

    def test_结转未分配利润仍能识别(self):
        from app.services.carryover import detect_carryover_kind_by_summary
        assert detect_carryover_kind_by_summary(["结转本年利润至未分配利润"]) == "retain_profit"

    def test_以前年度损益调整结构不识别(self):
        from app.services.carryover import (detect_carryover_kind,
                                            is_prior_year_adjustment)
        pl_ids, profit_ids, retain_ids = {1, 2}, {9}, {10}
        aids = [1, 10]  # 损益类 ↔ 利润分配，无本年利润
        assert is_prior_year_adjustment(aids, pl_ids, profit_ids, retain_ids) is True
        assert detect_carryover_kind(aids, pl_ids, profit_ids, retain_ids) == ""
        # 正常结转本期损益 / 结转未分配利润不受影响
        assert detect_carryover_kind([1, 9], pl_ids, profit_ids, retain_ids) == "profit"
        assert detect_carryover_kind([9, 10], pl_ids, profit_ids, retain_ids) == "retain_profit"
        # 带其它科目（如银行）的混合凭证：既不是以前年度调整，也不是结转
        assert is_prior_year_adjustment([1, 10, 3], pl_ids, profit_ids, retain_ids) is False


class TestSeptemberIncomeStatement:
    """导入含以前年度损益调整的 9 月数据：利润表按本期真实经营成果出表"""

    @classmethod
    def setup_class(cls):
        data = xlsx([
            # 9 月收入 10000
            row("001", "2050-09-30", "提现收入", "1002", "银行存款", 10000, 0),
            row("001", "2050-09-30", "提现收入", "5001", "主营业务收入", 0, 10000),
            # 9 月计提工资 4500
            row("002", "2050-09-30", "计提 2050 9月份工资", "560201", "管理费用_管理人员职工薪酬", 4500, 0),
            row("002", "2050-09-30", "计提 2050 9月份工资", "221101", "应付职工薪酬_应付职工工资", 0, 4500),
            # 冲销 2024 年计提的工资 20000（贷管理费用，属以前年度）
            row("003", "2050-09-30", "冲销 2024 年计提工资", "221101", "应付职工薪酬_应付职工工资", 20000, 0),
            row("003", "2050-09-30", "冲销 2024 年计提工资", "560201", "管理费用_管理人员职工薪酬", 0, 20000),
            # 以前年度损益调整：把上面冲出的贷方转入未分配利润，不计入本年损益
            row("004", "2050-09-30", PRIOR_YEAR_SUMMARY, "560201", "管理费用_管理人员职工薪酬", 20000, 0),
            row("004", "2050-09-30", PRIOR_YEAR_SUMMARY, "3104", "利润分配", 0, 20000),
        ])
        cls.res = upload(p("/api/data/import/vouchers"), "prior_year.xlsx", data)

    def test_导入成功且以前年度损益调整未被剔除(self):
        st, r = self.res
        assert st == 200, r
        assert r["created"] == 4, r
        assert r["carryover_corrected"] == 0
        # 计提工资被识别为 salary（结转步骤口径），以前年度损益调整（004）不标记
        assert voucher_by_no("2050-09", "002")["carryover_kind"] == "salary"
        assert voucher_by_no("2050-09", "004")["carryover_kind"] is None

    def test_九月管理费用只含本期计提工资(self):
        # 修复前：管理费用 = 4500 - 20000 - 20000(被剔除的调整) = -35500 一类的大额负数
        assert row_value("2050-09", "　　　管理费用") == 4500.0

    def test_九月净利润为本期真实成果(self):
        assert row_value("2050-09", "一、营业收入") == 10000.0
        assert net_profit("2050-09") == 5500.0

    def test_结转本期损益后本年利润与利润表一致(self):
        st, r = post(p("/api/carryover/profit"), {"period": "2050-09"})
        assert st == 200, r
        assert net_profit("2050-09") == 5500.0  # 结转凭证被剔除，利润表不变
        b = balance_row("2050-09", "3103")
        assert round((b["closing_credit"] or 0) - (b["closing_debit"] or 0), 2) == 5500.0

    def test_资产负债表仍平衡且以前年度调整直接进未分配利润(self):
        r = get(p("/api/reports/balance-sheet?period=2050-09"))[1]
        m = {x["name"]: x for x in r["rows"]}
        assert r["balanced"] is True
        delta = round(m["未分配利润"]["ending"] - m["未分配利润"]["beginning"], 2)
        # 未分配利润变动 = 本期净利润 5500 + 以前年度损益调整 20000（不经本年利润）
        assert delta == 25500.0
        assert round(delta - net_profit("2050-09"), 2) == 20000.0


def _simulate_legacy_mismark(period, source_no):
    """把一张以前年度损益调整凭证按老版本的行为改成「结转本期损益」（模拟历史误判数据）"""
    path = book_db_path()
    assert os.path.exists(path), path
    conn = sqlite3.connect(path)
    try:
        cur = conn.execute(
            "SELECT id FROM vouchers WHERE period=? AND source_no=?", (period, source_no))
        row_ = cur.fetchone()
        assert row_, f"{period} 没有凭证 {source_no}"
        vid = row_[0]
        conn.execute("UPDATE vouchers SET carryover_kind='profit' WHERE id=?", (vid,))
        conn.execute(
            "INSERT INTO carryover_records (kind, period, voucher_id, amount, status,"
            " created_at, note) VALUES ('profit', ?, ?, 3000, 'active', '2050-11-01 00:00:00',"
            " '导入识别：结转本期损益')", (period, vid))
        conn.commit()
        return vid
    finally:
        conn.close()


class TestCorrectionOfImportedData:
    """已导入的老数据：误标数据可被 /api/vouchers/detect-carryover 纠正"""

    @classmethod
    def setup_class(cls):
        data = xlsx([
            row("001", "2050-10-31", "提现收入", "1002", "银行存款", 1000, 0),
            row("001", "2050-10-31", "提现收入", "5001", "主营业务收入", 0, 1000),
            row("002", "2050-10-31", "冲销 2023 年计提工资", "221101",
                "应付职工薪酬_应付职工工资", 3000, 0),
            row("002", "2050-10-31", "冲销 2023 年计提工资", "560201",
                "管理费用_管理人员职工薪酬", 0, 3000),
            row("003", "2050-10-31", "结转冲销以前年度费用形成的贷方，不计入 2050 年度损益",
                "560201", "管理费用_管理人员职工薪酬", 3000, 0),
            row("003", "2050-10-31", "结转冲销以前年度费用形成的贷方，不计入 2050 年度损益",
                "3104", "利润分配", 0, 3000),
        ])
        st, r = upload(p("/api/data/import/vouchers"), "prior_year_10.xlsx", data)
        assert st == 200, r
        post(p("/api/carryover/profit"), {"period": "2050-10"})
        cls.vid = _simulate_legacy_mismark("2050-10", "003")

    def test_误标数据会让十月管理费用变成负数(self):
        assert row_value("2050-10", "　　　管理费用") == -3000.0
        assert net_profit("2050-10") == 4000.0

    def test_重新识别结转后利润表恢复正确口径(self):
        st, r = post(p("/api/vouchers/detect-carryover"))
        assert st == 200, r
        assert r["corrected"] == 1
        assert voucher_by_no("2050-10", "003")["carryover_kind"] is None
        assert row_value("2050-10", "　　　管理费用") == 0.0
        assert net_profit("2050-10") == 1000.0

    def test_纠正后本年利润与利润表一致且报表平衡(self):
        assert net_profit("2050-10") == 1000.0
        b = balance_row("2050-10", "3103")
        assert round((b["closing_credit"] or 0) - (b["closing_debit"] or 0), 2) == 6500.0
        assert get(p("/api/reports/balance-sheet?period=2050-10"))[1]["balanced"] is True

    def test_再次识别幂等且不再产生新的结转记录(self):
        before = get(p("/api/carryover/records?period=2050-10"))[1]
        st, r = post(p("/api/vouchers/detect-carryover"))
        assert st == 200 and r["corrected"] == 0 and r["marked"] == 0
        after = get(p("/api/carryover/records?period=2050-10"))[1]
        assert len(after) == len(before)

    def test_误标记录已从月份状态撤掉(self):
        rows = get(p("/api/carryover/periods"))[1]
        rec = [x for x in rows if x["period"] == "2050-10"][0]
        nos = [r["voucher_no"] for r in rec["carryover"]["records"]]
        assert all("003" not in n for n in nos), nos
        assert rec["carryover"]["profit_closed"] is True
