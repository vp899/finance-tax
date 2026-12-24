"""红字冲销测试（会计年度 2045 / 2046）

红字冲销的口径：
- 生成一张红字（负数）凭证，科目、借贷方向与原凭证一致，金额取负；
- 原凭证保留（不修改、不作废），两张凭证净影响为 0；
- 同一凭证不允许重复冲销；已作废凭证、草稿凭证、已结账期间不允许冲销。
"""
import pytest

from conftest import acc_id, delete, get, make_voucher, post, put


@pytest.fixture(scope="module", autouse=True)
def _need_server(accounts):
    pass


def _voucher(date, lines, accounts, vtype="记", summary_status=None):
    entries = [{"account_id": acc_id(c, accounts), "summary": s, "debit": d, "credit": c_}
               for c, s, d, c_ in lines]
    body = {"date": date, "vtype": vtype, "entries": entries}
    if summary_status:
        body["status"] = summary_status
    return post("/api/vouchers", body)


def _gl(period):
    rows = get(f"/api/books/general-ledger?period={period}")[1]["rows"]
    return {r["code"]: r for r in rows}


def _income(period):
    rows = get(f"/api/reports/income?period={period}&mode=month")[1]["rows"]
    return {r["name"].strip(): r for r in rows}


@pytest.fixture(scope="module")
def origin(accounts):
    """基本冲销场景：2045-01 一张费用凭证"""
    st, v = _voucher("2045-01-10", [
        ("560204", "购买办公用品", 500, 0),
        ("1002", "购买办公用品", 0, 500)], accounts)
    assert st == 200, v
    return v


class TestReverseBasic:
    """基本冲销：负数同方向、原凭证保留、关联关系"""

    def test_冲销生成红字凭证(self, origin):
        st, r = post(f"/api/vouchers/{origin['id']}/reverse")
        assert st == 200, r
        assert r["status"] == "posted"
        assert r["date"] == "2045-01-10" and r["period"] == "2045-01"
        # 借贷合计为负数（红字），且仍然平衡
        assert r["total_debit"] == -500 and r["total_credit"] == -500
        assert r["reverse_of_id"] == origin["id"]
        assert r["remark"] == f"红字冲销 {origin['voucher_no']}"
        # 科目与方向不变，金额取负
        by_code = {e["account_code"]: e for e in r["entries"]}
        assert by_code["560204"]["debit"] == -500 and by_code["560204"]["credit"] == 0
        assert by_code["1002"]["debit"] == 0 and by_code["1002"]["credit"] == -500
        # 摘要打上冲销标记，便于账簿追溯
        assert all(e["summary"].startswith("冲销：") for e in r["entries"])

    def test_原凭证保留且标记已冲销(self, origin):
        st, d = get(f"/api/vouchers/{origin['id']}")
        assert st == 200
        assert d["status"] == "posted"          # 原凭证不被修改
        assert d["total_debit"] == 500          # 金额保持原样
        assert d["is_reversed"] is True
        assert len(d["reversed_by"]) == 1
        assert d["reversed_by"][0]["total_debit"] == -500

    def test_列表返回冲销标记(self, origin):
        rows = get("/api/vouchers?period=2045-01")[1]["rows"]
        target = next(r for r in rows if r["id"] == origin["id"])
        assert target["is_reversed"] is True
        assert target["reversed_by_no"].startswith("记-204501-")

    def test_冲销后净影响为零_试算平衡(self):
        tb = get("/api/books/trial-balance?period=2045-01")[1]
        assert tb["balanced"] is True
        gl = _gl("2045-01")
        assert gl["560204"]["closing_debit"] == 0
        assert gl["1002"]["closing_debit"] == 0
        assert _income("2045-01")["管理费用"]["current"] == 0

    def test_重复冲销被拒(self, origin):
        st, r = post(f"/api/vouchers/{origin['id']}/reverse")
        assert st == 400 and "不能重复冲销" in r["detail"]

    def test_已冲销凭证不能修改(self, origin):
        st, r = put(f"/api/vouchers/{origin['id']}", {
            "date": "2045-01-10",
            "entries": [
                {"account_id": acc_id("560204"), "summary": "改金额", "debit": 600},
                {"account_id": acc_id("1002"), "summary": "改金额", "credit": 600}]})
        assert st == 400 and "红字冲销" in r["detail"]

    def test_已冲销凭证不能作废(self, origin):
        st, r = post(f"/api/vouchers/{origin['id']}/void")
        assert st == 400 and "冲销凭证" in r["detail"]

    def test_冲销凭证可查看其原凭证(self, origin):
        rows = get("/api/vouchers?period=2045-01")[1]["rows"]
        rev = next(r for r in rows if r["reverse_of_id"] == origin["id"])
        d = get(f"/api/vouchers/{rev['id']}")[1]
        assert d["reverse_of"]["voucher_no"] == origin["voucher_no"]
        assert d["is_reversed"] is False

    def test_作废冲销凭证后可再次冲销(self, origin):
        rows = get("/api/vouchers?period=2045-01")[1]["rows"]
        rev = next(r for r in rows if r["reverse_of_id"] == origin["id"])
        assert post(f"/api/vouchers/{rev['id']}/void")[0] == 200
        # 冲销凭证失效后，原凭证恢复为“可冲销”，并且可以作废
        d = get(f"/api/vouchers/{origin['id']}")[1]
        assert d["is_reversed"] is False
        st, again = post(f"/api/vouchers/{origin['id']}/reverse")
        assert st == 200 and again["reverse_of_id"] == origin["id"]
        # 收尾：再次作废冲销凭证，保证后续用例数据干净
        assert post(f"/api/vouchers/{again['id']}/void")[0] == 200


class TestReverseGuards:
    """冲销的前置条件校验"""

    def test_已作废凭证不能冲销(self, accounts):
        st, v = _voucher("2045-02-03", [
            ("560204", "作废测试", 10, 0), ("1002", "作废测试", 0, 10)], accounts)
        assert st == 200
        assert post(f"/api/vouchers/{v['id']}/void")[0] == 200
        st, r = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 400 and "已作废" in r["detail"]

    def test_草稿凭证不能冲销(self, accounts):
        st, v = _voucher("2045-02-04", [
            ("560204", "草稿测试", 20, 0), ("1002", "草稿测试", 0, 20)],
            accounts, summary_status="draft")
        assert st == 200 and v["status"] == "draft"
        st, r = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 400 and "已记账" in r["detail"]

    def test_凭证不存在返回404(self):
        st, r = post("/api/vouchers/9999999/reverse")
        assert st == 404

    def test_已结账期间不能冲销(self, accounts):
        st, v = _voucher("2046-01-15", [
            ("560204", "结账测试", 30, 0), ("1002", "结账测试", 0, 30)], accounts)
        assert st == 200
        assert post("/api/carryover/close",
                    {"period": "2046-01", "skip_checks": True})[0] == 200
        st, r = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 400 and "已结账" in r["detail"]
        # 反结账后可正常冲销
        assert post("/api/carryover/open", {"period": "2046-01"})[0] == 200
        st, rev = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 200 and rev["period"] == "2046-01"

    def test_不能冲销到已结账期间(self, accounts):
        st, v = _voucher("2046-02-20", [
            ("560204", "跨期冲销", 40, 0), ("1002", "跨期冲销", 0, 40)], accounts)
        assert st == 200
        assert post("/api/carryover/close",
                    {"period": "2046-01", "skip_checks": True})[0] == 200
        st, r = post(f"/api/vouchers/{v['id']}/reverse", {"date": "2046-01-25"})
        assert st == 400 and "已结账" in r["detail"]
        assert post("/api/carryover/open", {"period": "2046-01"})[0] == 200

    def test_冲销日期非法被拒(self, accounts):
        st, v = _voucher("2045-02-05", [
            ("560204", "非法日期", 5, 0), ("1002", "非法日期", 0, 5)], accounts)
        st, r = post(f"/api/vouchers/{v['id']}/reverse", {"date": "2045-13-01"})
        assert st == 400 and "日期无效" in r["detail"]

    def test_停用科目仍可红字冲销(self, accounts):
        """科目停用后，其历史凭证必须还能被红冲掉，否则余额无法清理"""
        st, v = _voucher("2045-02-06", [
            ("560102", "停用科目冲销", 66, 0), ("1002", "停用科目冲销", 0, 66)], accounts)
        assert st == 200
        aid = acc_id("560102", accounts)
        assert put(f"/api/accounts/{aid}", {"is_disabled": 1})[0] == 200
        try:
            # 正常录入被停用科目仍然拒绝
            st, r = _voucher("2045-02-07", [
                ("560102", "停用科目记账", 1, 0), ("1002", "停用科目记账", 0, 1)], accounts)
            assert st == 400 and "已停用" in r["detail"]
            # 红字冲销不受停用限制
            st, rev = post(f"/api/vouchers/{v['id']}/reverse")
            assert st == 200, rev
            assert any(e["account_code"] == "560102" and e["debit"] == -66
                       for e in rev["entries"])
        finally:
            put(f"/api/accounts/{aid}", {"is_disabled": 0})


class TestReverseCrossPeriod:
    """跨期冲销：原凭证在 03 月，冲销凭证放在 04 月"""

    def test_指定日期生成冲销凭证(self, accounts):
        st, v = _voucher("2045-03-08", [
            ("560101", "计提工资", 1000, 0), ("221101", "计提工资", 0, 1000)], accounts)
        assert st == 200
        st, rev = post(f"/api/vouchers/{v['id']}/reverse", {"date": "2045-04-02"})
        assert st == 200
        assert rev["period"] == "2045-04" and rev["date"] == "2045-04-02"
        # 03 月保持原成本，04 月为红字冲减
        assert _gl("2045-03")["560101"]["closing_debit"] == 1000
        gl4 = _gl("2045-04")
        assert gl4["560101"]["closing_debit"] == 0
        assert gl4["560101"]["period_debit"] == -1000
        # 两月合计净额为 0
        inc = get("/api/reports/income?from_period=2045-03&to_period=2045-04")[1]
        row = next(r for r in inc["rows"] if r["name"].strip() == "销售费用")
        assert row["current"] == 0
        tb = get("/api/books/trial-balance?from_period=2045-01&to_period=2045-12")[1]
        assert tb["balanced"] is True


class TestReverseDetails:
    """数量、现金流量、多行凭证的冲销细节"""

    def test_数量核算红字取负(self, accounts):
        st, v = post("/api/vouchers", {
            "date": "2045-05-06",
            "entries": [
                {"account_id": acc_id("1405", accounts), "summary": "进货",
                 "debit": 300, "quantity": 3, "unit": "台"},
                {"account_id": acc_id("1002", accounts), "summary": "进货", "credit": 300}]})
        assert st == 200, v
        st, rev = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 200
        e = next(x for x in rev["entries"] if x["account_code"] == "1405")
        assert e["debit"] == -300 and e["quantity"] == -3 and e["unit"] == "台"

    def test_现金流量项目沿用(self, accounts):
        st, v = _voucher("2045-06-09", [
            ("560301", "支付手续费", 88, 0), ("1002", "支付手续费", 0, 88)], accounts)
        assert st == 200
        origin = get(f"/api/vouchers/{v['id']}")[1]
        code = next(e for e in origin["entries"] if e["account_code"] == "1002")["cashflow_code"]
        assert code  # 现金科目自动对照了现金流量项目
        st, rev = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 200
        rcode = next(e for e in rev["entries"] if e["account_code"] == "1002")["cashflow_code"]
        assert rcode == code
        # 现金流量表按带符号金额净额出表
        cf = get("/api/reports/cashflow?from_period=2045-06&to_period=2045-06")[1]
        assert abs(cf.get("difference", 0)) < 0.005

    def test_多行凭证逐行一一对冲(self, accounts):
        st, v = _voucher("2045-07-11", [
            ("1405", "销售成本", 600, 0),
            ("560204", "办公费", 100, 0),
            ("1002", "合计付款", 0, 400),
            ("2202", "合计付款", 0, 300)], accounts)
        assert st == 200, v
        st, rev = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 200
        origin = get(f"/api/vouchers/{v['id']}")[1]
        pairs = list(zip(origin["entries"], rev["entries"]))
        assert len(pairs) == len(origin["entries"]) == 4
        for o, r in pairs:
            assert o["account_id"] == r["account_id"]
            assert r["debit"] == -o["debit"] and r["credit"] == -o["credit"]
            assert r["line_no"] == o["line_no"]
        tb = get("/api/books/trial-balance?period=2045-07")[1]
        assert tb["balanced"] is True
        # 本月发生额被完全对冲：各科目本期借贷发生额均为 0
        gl = _gl("2045-07")
        for code in ("1405", "560204", "1002", "2202"):
            assert gl[code]["period_debit"] == 0, code
            assert gl[code]["period_credit"] == 0, code

    def test_删除原凭证后冲销凭证不悬空(self, accounts):
        st, v = _voucher("2045-08-12", [
            ("560204", "待删除", 12, 0), ("1002", "待删除", 0, 12)], accounts)
        st, rev = post(f"/api/vouchers/{v['id']}/reverse")
        assert st == 200
        assert delete(f"/api/vouchers/{v['id']}")[0] == 200
        st, d = get(f"/api/vouchers/{rev['id']}")
        assert st == 200 and d["reverse_of"] is None
        assert d["reverse_of_id"] is None


class TestReverseCarryover:
    """结转凭证的红字冲销：结转记录同步置为已反向，避免反结转重复冲销"""

    def test_冲销结转凭证同步结转记录(self, accounts):
        st, r = post("/api/carryover/salary", {"period": "2046-03", "amount": 2000})
        assert st == 200, r
        vid = r["voucher_id"]
        st, rev = post(f"/api/vouchers/{vid}/reverse")
        assert st == 200, rev
        recs = get("/api/carryover/records?period=2046-03")[1]
        rec = next(x for x in recs if x["voucher_id"] == vid)
        assert rec["status"] == "reversed"
        assert rev["voucher_no"] in (rec.get("note") or "")
        # 结转凭证已被红字冲销后，反结转应被拒绝（避免二次冲销）
        st, rr = post(f"/api/carryover/reverse/{rec['id']}")
        assert st == 400 and "已反结转" in rr["detail"]
