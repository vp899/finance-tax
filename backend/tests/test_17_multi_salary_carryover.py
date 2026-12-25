"""多笔计提工资 × 结转本期损益 回归测试（独立账套 ms / 会计年度 2049）

对应用户反馈：“结转的时候，发现计提工资多个时有误，计算本期损益有误”。

两个根因（均已修复，见 FIXES.md V24）：

1. 上期金额只取了一笔
   `carryover._last_amount` 取“上一期间的结转额”时只 `first()` 取一条记录。
   同一期间执行两次计提工资（如 4000 + 6000）后，下月按上期金额计提时
   只会带出其中一笔，费用少计/多计，随之把本期损益算错。
   修复：按“最近一个有记录的期间”把同类记录金额合计。

2. 非末级损益科目自身发生额漏结转
   `carryover.plan_profit` 只遍历末级科目。计提工资先记在 560201，之后在
   560201 下新增明细科目（父科目中途变成非末级），父科目上的余额就不参与
   “结转本期损益”；而利润表/结账检查按科目编码上卷仍会计入，于是
   利润表净利润 ≠ 本年利润，结账还会提示“本期损益尚未结平”，怎么结都结不了。
   修复：与 ledger.pl_net_total / 试算口径一致——末级科目 + 自身有记账的非末级
   损益科目都结转，非末级科目直接记账（allow_nonleaf）。

手工推演（2049 年，期初 银行存款 300000 / 实收资本 300000）：
  01 月：销售 103000（收入 100000 + 销项税 3000）；计提工资 4000 + 6000
          → 本期费用 10000、净利润 90000
  02 月：按上期金额计提工资（应为 10000，而不是 6000/4000）→ 净利润 -10000
  03 月：销售 50000；计提工资 3000（记 560201）→ 新增 56020101 使 560201 变
          非末级 → 再计提 2000 → 本期费用合计 5000、净利润 45000
  04 月：销售 10000；计提工资 1000 + 2000；结转本期损益 → 净利润 7000；
          反结转 2000 那张工资凭证后重新结转 → 净利润 9000（本年利润同步调整）
"""
import pytest

from conftest import get, post, put, delete

BOOK = "book_id=ms"


def p(path):
    return path + ("&" if "?" in path else "?") + BOOK


def aid(code):
    for a in get(p("/api/accounts"))[1]:
        if a["code"] == code:
            return a["id"]
    raise AssertionError(f"科目不存在：{code}")


def voucher(date, lines):
    entries = [{"account_id": aid(c), "summary": s, "debit": d, "credit": cr}
               for c, s, d, cr in lines]
    return post(p("/api/vouchers"), {"date": date, "vtype": "记", "entries": entries})


def salary(period, amount):
    return post(p("/api/carryover/salary"), {"period": period, "amount": amount})


def profit(period):
    return post(p("/api/carryover/profit"), {"period": period})


def records(period, kind=None):
    rows = get(p(f"/api/carryover/records?period={period}"))[1]
    if kind:
        rows = [x for x in rows if x["kind"] == kind]
    return rows


def preview_profit(period):
    return get(p(f"/api/carryover/preview/profit?period={period}"))[1]


def balance_row(period, code):
    rows = get(p(f"/api/books/balance-table?period={period}"))[1]["rows"]
    for r in rows:
        if r["code"] == code:
            return r
    raise AssertionError(f"余额表没有科目 {code}")


def credit_balance(period, code):
    """科目截至期末的贷方余额（贷方为正）"""
    r = balance_row(period, code)
    return round((r.get("closing_credit") or 0) - (r.get("closing_debit") or 0), 2)


def tb(period):
    return get(p(f"/api/books/trial-balance?period={period}"))[1]


def income(period, mode="month"):
    return {x["name"]: x for x in get(
        p(f"/api/reports/income?period={period}&mode={mode}"))[1]["rows"]}


def net_profit(period, mode="month"):
    return income(period, mode)["四、净利润（净亏损以“-”号填列）"]["current"]


def net_profit_ytd(period):
    return get(p(f"/api/reports/income?period={period}&mode=range"))[1]["net_profit_ytd"]


def bs(period):
    r = get(p(f"/api/reports/balance-sheet?period={period}"))[1]
    return r, {x["name"]: x for x in r["rows"]}


def assert_tie(period):
    """资产负债表平衡 + 未分配利润变动 = 利润表净利润"""
    r, m = bs(period)
    assert r["balanced"] is True, \
        f"{period} 资产负债表不平：{m['资产总计']['ending']} vs {m['负债和所有者权益总计']['ending']}"
    delta = round(m["未分配利润"]["ending"] - m["未分配利润"]["beginning"], 2)
    assert delta == round(net_profit_ytd(period), 2), \
        f"{period} 未分配利润变动 {delta} ≠ 利润表净利润 {net_profit_ytd(period)}"


def month_status(period):
    rows = get(p("/api/carryover/periods"))[1]
    for r in rows:
        if r["period"] == period:
            return r
    raise AssertionError(f"月份列表没有 {period}")


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/ms")
    st, r = post("/api/booksets", {"id": "ms", "name": "多笔计提工资结转", "opening_year": "2049"})
    assert st == 200, r
    assert put(p("/api/accounts/openings/save"), {"year": "2049", "rows": [
        {"account_id": aid("1002"), "debit": 300000},
        {"account_id": aid("3001"), "credit": 300000}]})[0] == 200
    yield
    delete("/api/booksets/ms")


class TestMultiSalarySamePeriod:
    """01 月：同一期间两笔计提工资，结转本期损益按合计结转"""

    def test_01_两笔计提工资各自成凭证(self):
        assert voucher("2049-01-05", [
            ("1002", "销售商品", 103000, 0),
            ("5001", "销售商品", 0, 100000),
            ("222101", "销售商品", 0, 3000)])[0] == 200
        st1, r1 = salary("2049-01", 4000)
        st2, r2 = salary("2049-01", 6000)
        assert st1 == 200 and st2 == 200
        assert r1["amount"] == 4000 and r2["amount"] == 6000
        assert r1["voucher_no"] != r2["voucher_no"]
        rows = records("2049-01", "salary")
        assert len(rows) == 2, rows
        assert sorted(x["amount"] for x in rows) == [4000, 6000]

    def test_02_结转损益预览按合计计算(self):
        pv = preview_profit("2049-01")
        assert pv["total_income"] == 100000
        assert pv["total_expense"] == 10000          # 4000 + 6000，不是其中一笔
        assert pv["net_profit"] == 90000
        lines = [x for x in pv["lines"] if x["account_code"] == "560201"]
        assert len(lines) == 1 and lines[0]["amount"] == 10000

    def test_03_结转本期损益金额正确(self):
        st, r = profit("2049-01")
        assert st == 200, r
        assert r["amount"] == 100000                 # 借方合计 = 收入 100000
        assert credit_balance("2049-01", "3103") == 90000
        entry = {e["account_code"]: e for e in get(p(f"/api/vouchers/{r['voucher_id']}"))[1]["entries"]}
        assert entry["5001"]["debit"] == 100000
        assert entry["560201"]["credit"] == 10000
        assert entry["3103"]["credit"] == 90000

    def test_04_利润表与本年利润一致(self):
        assert net_profit("2049-01") == 90000
        assert net_profit_ytd("2049-01") == 90000
        assert tb("2049-01")["balanced"] is True
        assert_tie("2049-01")
        r, m = bs("2049-01")
        assert m["未分配利润"]["ending"] == 90000
        assert m["应付职工薪酬"]["ending"] == 10000

    def test_05_月份状态显示已结平(self):
        st = month_status("2049-01")
        assert st["carryover"]["profit_closed"] is True
        assert st["carryover"]["pl_net"] == 0
        assert st["carryover"]["count"] == 3         # 2 笔工资 + 1 笔结转损益

    def test_06_可以正常结账(self):
        assert post(p("/api/carryover/close"), {"period": "2049-01"})[0] == 200
        assert month_status("2049-01")["status"] == "closed"


class TestLastAmountWithMultiRecords:
    """02 月：上期有多笔计提工资时，“按上期金额”应为合计而不是单笔"""

    def test_01_上期金额取合计(self):
        pv = get(p("/api/carryover/preview/salary?period=2049-02"))[1]
        assert pv["suggested_amount"] == 10000, pv     # 4000 + 6000

    def test_02_一键结转按合计计提(self):
        st, r = post(p("/api/carryover/run-all"), {
            "period": "2049-02", "kinds": ["salary", "profit"]})
        assert st == 200, r
        got = {x["kind"]: x for x in r["results"]}
        assert got["salary"]["status"] == "created"
        assert got["salary"]["amount"] == 10000
        assert got["profit"]["status"] == "created"
        assert credit_balance("2049-02", "221101") == 20000   # 01 月 10000 + 02 月 10000

    def test_03_本期损益随合计金额结转(self):
        assert net_profit("2049-02") == -10000
        assert credit_balance("2049-02", "3103") == 80000
        assert tb("2049-02")["balanced"] is True
        assert_tie("2049-02")
        _, m = bs("2049-02")
        assert m["未分配利润"]["ending"] == 80000
        assert month_status("2049-02")["carryover"]["profit_closed"] is True

    def test_04_只取最近一个期间的合计(self):
        """02 月只有一笔 10000，03 月按上期金额应为 10000（不会把 01 月的 4000+6000 再叠进来）"""
        pv = get(p("/api/carryover/preview/salary?period=2049-03"))[1]
        assert pv["suggested_amount"] == 10000, pv


class TestNonLeafPLAccount:
    """03 月：多笔工资记在不同层级（父科目自身有余额）也要结平"""

    def test_01_父科目记账后再加明细(self):
        assert voucher("2049-03-06", [
            ("1002", "销售商品", 50000, 0),
            ("5001", "销售商品", 0, 50000)])[0] == 200
        assert salary("2049-03", 3000)[0] == 200
        st, r = post(p("/api/accounts"), {
            "code": "56020101", "name": "管理部门工资", "parent_code": "560201",
            "direction": "D", "category": "expense"})
        assert st == 200, r
        assert salary("2049-03", 2000)[0] == 200

    def test_02_预览包含父科目自身发生额(self):
        pv = preview_profit("2049-03")
        assert pv["total_expense"] == 5000, pv
        assert pv["net_profit"] == 45000
        codes = {x["account_code"] for x in pv["lines"]}
        assert "560201" in codes, pv

    def test_03_结转凭证直接记在父科目上(self):
        st, r = profit("2049-03")
        assert st == 200, r
        v = get(p(f"/api/vouchers/{r['voucher_id']}"))[1]
        rows = [e for e in v["entries"] if e["account_code"] == "560201"]
        assert len(rows) == 1 and rows[0]["credit"] == 3000
        # 父科目本期余额结平、子科目也结平
        assert round((balance_row("2049-03", "560201")["period_debit"]
                      - balance_row("2049-03", "560201")["period_credit"]), 2) == 0

    def test_04_利润表与本年利润一致且能结账(self):
        assert net_profit("2049-03") == 45000
        assert credit_balance("2049-03", "3103") == 125000
        assert tb("2049-03")["balanced"] is True
        assert_tie("2049-03")
        assert month_status("2049-03")["carryover"]["profit_closed"] is True
        assert post(p("/api/carryover/close"), {"period": "2049-03"})[0] == 200


class TestReverseAndRecarry:
    """04 月：多笔工资 → 结转 → 反结转一笔 → 重新结转，本年利润同步调整"""

    def test_01_两笔工资并结转(self):
        assert voucher("2049-04-08", [
            ("1002", "销售商品", 10000, 0),
            ("5001", "销售商品", 0, 10000)])[0] == 200
        assert salary("2049-04", 1000)[0] == 200
        assert salary("2049-04", 2000)[0] == 200
        assert profit("2049-04")[0] == 200
        assert net_profit("2049-04") == 7000
        assert credit_balance("2049-04", "3103") == 132000

    def test_02_反结转一笔工资后重新结转(self):
        rows = [x for x in records("2049-04", "salary") if x["amount"] == 2000]
        assert len(rows) == 1
        assert post(p(f"/api/carryover/reverse/{rows[0]['id']}"))[0] == 200
        # 月末仍有未结转差额，此时应提示未结平
        assert month_status("2049-04")["carryover"]["profit_closed"] is False
        st, r = profit("2049-04")
        assert st == 200, r
        assert net_profit("2049-04") == 9000
        assert credit_balance("2049-04", "3103") == 134000
        assert tb("2049-04")["balanced"] is True
        assert_tie("2049-04")
        assert month_status("2049-04")["carryover"]["profit_closed"] is True
