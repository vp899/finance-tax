"""红字冲销 × 资产负债表 / 利润表 勾稽回归测试（独立账套 rb，会计年度 2050/2051）

对应用户反馈：冲销之后资产负债表算得不对（未分配利润与利润表净利润对不上）。

口径：
- 资产负债表：未分配利润 = 本年利润/利润分配科目余额 + 未结转本年损益；
- 任何冲销、结转、反结转之后，都必须满足
  未分配利润(期末) − 未分配利润(年初) = 利润表净利润(本年累计)，
  且 资产总计 = 负债和所有者权益总计；
- 冲销「结转本期损益」凭证时，冲销凭证沿用该结转类型，利润表按类型剔除时同样剔除，
  不能把结转金额在利润表里再算一遍（否则净利润翻倍、与资产负债表不勾稽）。
"""
import pytest

from conftest import acc_id, api, delete, get, post, put

BOOK = "book_id=rb"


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


def bs(period):
    r = get(p(f"/api/reports/balance-sheet?period={period}"))[1]
    return r, {x["name"]: x for x in r["rows"]}


def bs_undistributed(period):
    return bs(period)[1]["未分配利润"]


def net_profit_ytd(period):
    return get(p(f"/api/reports/income?period={period}&mode=range"))[1]["net_profit_ytd"]


def rec(kind, period):
    rows = get(p(f"/api/carryover/records?period={period}"))[1]
    hit = [x for x in rows if x["kind"] == kind and x["status"] != "reversed"]
    assert hit, f"{period} 没有有效的 {kind} 结转记录：{rows}"
    return hit[-1]


def assert_tie(period):
    """资产负债表未分配利润与利润表净利润勾稽 + 表内平衡"""
    r, m = bs(period)
    assert r["balanced"] is True, f"{period} 资产负债表不平：{m['资产总计']['ending']} " \
                                  f"vs {m['负债和所有者权益总计']['ending']}"
    delta = round(m["未分配利润"]["ending"] - m["未分配利润"]["beginning"], 2)
    assert delta == round(net_profit_ytd(period), 2), \
        f"{period} 未分配利润变动 {delta} ≠ 利润表净利润 {net_profit_ytd(period)}"


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/rb")
    st, r = post("/api/booksets", {"id": "rb", "name": "冲销报表回归", "opening_year": "2050"})
    assert st == 200, r
    assert put(p("/api/accounts/openings/save"), {"year": "2050", "rows": [
        {"account_id": aid("1002"), "debit": 100000},
        {"account_id": aid("3001"), "credit": 100000}]})[0] == 200
    yield
    delete("/api/booksets/rb")


class TestReverseBalanceSheet:
    """冲销业务凭证：资产、未分配利润同步回退，且三表勾稽"""

    def test_冲销前资产负债表平衡(self):
        assert voucher("2050-04-10", [("1002", "销售", 6000, 0),
                                      ("5001", "销售", 0, 6000)])[0] == 200
        assert voucher("2050-04-15", [("560204", "办公费", 1000, 0),
                                      ("1002", "办公费", 0, 1000)])[0] == 200
        r, m = bs("2050-04")
        assert r["balanced"] is True
        assert m["货币资金"]["ending"] == 105000
        assert m["未分配利润"]["ending"] == 5000
        assert_tie("2050-04")

    def test_冲销后未分配利润回退(self):
        rows = get(p("/api/vouchers?period=2050-04"))[1]["rows"]
        v = next(x for x in rows if x["total_debit"] == 1000)
        before = bs_undistributed("2050-04")["ending"]
        st, rev = post(p(f"/api/vouchers/{v['id']}/reverse"))
        assert st == 200, rev
        after = bs_undistributed("2050-04")["ending"]
        assert round(after - before, 2) == 1000          # 费用被冲回，利润 +1000
        r, m = bs("2050-04")
        assert r["balanced"] is True
        assert m["货币资金"]["ending"] == 106000          # 现金退回
        assert m["未分配利润"]["ending"] == 6000
        assert net_profit_ytd("2050-04") == 6000.0
        assert_tie("2050-04")

    def test_冲销后跨月不串期(self):
        _, m3 = bs("2050-03")
        assert m3["未分配利润"]["ending"] == 0
        assert_tie("2050-03")
        _, m5 = bs("2050-05")
        assert m5["未分配利润"]["ending"] == 6000          # 04 月净额延续到 05 月期初

    def test_重复冲销被拒(self):
        rows = get(p("/api/vouchers?period=2050-04"))[1]["rows"]
        v = next(x for x in rows if x["is_reversed"])
        st, r = post(p(f"/api/vouchers/{v['id']}/reverse"))
        assert st == 400 and "不能重复冲销" in r["detail"]


class TestReverseAfterCarryover:
    """先结转本期损益、再冲销业务凭证：资产负债表不变形、利润表不双计"""

    def test_结转后资产负债表不变(self):
        assert voucher("2050-05-10", [("1002", "销售", 4000, 0),
                                      ("5001", "销售", 0, 4000)])[0] == 200
        assert voucher("2050-05-15", [("560204", "办公费", 500, 0),
                                      ("1002", "办公费", 0, 500)])[0] == 200
        before = bs_undistributed("2050-05")["ending"]
        assert post(p("/api/carryover/profit"), {"period": "2050-05"})[0] == 200
        after = bs_undistributed("2050-05")["ending"]
        assert after == before == 9500                    # 结转只是损益→本年利润，不改未分配
        assert_tie("2050-05")

    def test_结转后冲销业务凭证(self):
        rows = get(p("/api/vouchers?period=2050-05"))[1]["rows"]
        v = next(x for x in rows if x["total_debit"] == 500 and not x.get("reverse_of_id"))
        st, rev = post(p(f"/api/vouchers/{v['id']}/reverse"))
        assert st == 200, rev
        _, m = bs("2050-05")
        assert m["未分配利润"]["ending"] == 10000          # 营业费用冲回 +500
        assert net_profit_ytd("2050-05") == 10000.0
        assert_tie("2050-05")

    def test_冲销结转损益凭证_利润表不双计(self):
        profit_rec = rec("profit", "2050-05")
        before_und = bs_undistributed("2050-05")["ending"]
        before_np = net_profit_ytd("2050-05")
        st, rev = post(p(f"/api/vouchers/{profit_rec['voucher_id']}/reverse"))
        assert st == 200, rev
        # 冲销结转凭证只是把损益“还原为未结转”，既不改变未分配利润，也不改变利润表
        assert bs_undistributed("2050-05")["ending"] == before_und == 10000
        assert net_profit_ytd("2050-05") == before_np == 10000.0
        assert_tie("2050-05")
        # 冲销凭证沿用结转类型，利润表按类型剔除时同样被剔除
        assert rev["carryover_kind"] == "profit"

    def test_冲销后重新结转本期损益(self):
        assert post(p("/api/carryover/profit"), {"period": "2050-05"})[0] == 200
        assert bs_undistributed("2050-05")["ending"] == 10000
        assert net_profit_ytd("2050-05") == 10000.0
        assert_tie("2050-05")


class TestReverseCrossYear:
    """跨年：冲销不影响下一年年初与上年末的衔接"""

    def test_年初等于上年末(self):
        _, end = bs("2050-12")
        _, beg = bs("2051-01")
        for name in ("货币资金", "未分配利润", "资产总计", "负债和所有者权益总计"):
            assert beg[name]["beginning"] == end[name]["ending"], name

    def test_跨年冲销后年初仍衔接(self):
        st, v = voucher("2050-12-20", [("560204", "年末办公费", 300, 0),
                                       ("1002", "年末办公费", 0, 300)])
        assert st == 200
        end_before = bs("2050-12")[1]["未分配利润"]["ending"]
        assert post(p(f"/api/vouchers/{v['id']}/reverse"),
                    {"date": "2051-02-05"})[0] == 200
        _, end = bs("2050-12")
        _, beg = bs("2051-01")
        assert end["未分配利润"]["ending"] == end_before     # 2050 年不变
        assert beg["未分配利润"]["beginning"] == end_before  # 2051 年初不老
        assert_tie("2051-02")


class TestCustomProfitAccount:
    """结转配置把“本年利润”改到自建科目后，未分配利润仍要算进来"""

    def test_自定义本年利润科目并入未分配利润(self):
        st, r = post(p("/api/accounts"), {"code": "3105", "name": "本年利润(自建)",
                                          "category": "equity", "direction": "C"})
        assert st == 200, r
        cfg = get(p("/api/carryover/config"))[1]
        cfg["steps"]["profit"]["accounts"]["profit"] = "3105"
        assert put(p("/api/carryover/config"), cfg)[0] == 200
        assert voucher("2050-06-10", [("1002", "销售", 2000, 0),
                                      ("5001", "销售", 0, 2000)])[0] == 200
        before = bs_undistributed("2050-06")["ending"]
        assert post(p("/api/carryover/profit"), {"period": "2050-06"})[0] == 200
        after = bs_undistributed("2050-06")["ending"]
        # 结转只是损益→本年利润：未分配利润不变（自建科目也必须算进来，否则会掉到“其他权益”）
        assert after == before == 12000
        _, m = bs("2050-06")
        assert m["其他权益"]["ending"] == 0                 # 不被重复计入“其他权益”
        assert_tie("2050-06")
        # 冲销该结转凭证后同样成立
        profit_rec = rec("profit", "2050-06")
        assert post(p(f"/api/vouchers/{profit_rec['voucher_id']}/reverse"))[0] == 200
        assert bs_undistributed("2050-06")["ending"] == after
        assert_tie("2050-06")
