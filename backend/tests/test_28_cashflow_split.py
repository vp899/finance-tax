"""现金流量表「按对方科目拆分」回归测试（V28，跑在独立账套 cf28）

对应用户反馈：
现金流量表的「本年累计」列、现金流量表季报的各个季度列里，
【收到其他与经营活动有关的现金】【支付的职工薪酬】【支付其他与经营活动有关的现金】
三行金额不对：同一张凭证的现金分录被整笔归到「金额最大的那个对方科目」，
工资/社保/公积金/代扣个税/代垫款混在一笔付款里时，两个项目互相串账；
对方科目金额相等时（社保单位部分与个人部分金额常常相同），到底算哪个项目
还取决于分录在库里的先后顺序，不固定。

修复口径：一笔现金分录的金额按对方科目逐项拆分，各自归入其现金流量项目
（ledger.cashflow_amounts → _cashflow_portions）。
"""
import pytest

from conftest import delete, get, post, put

B = "book_id=cf28"
YEAR = "2042"


def p(path):
    return path + ("&" if "?" in path else "?") + B


def aid(code):
    for a in get(p("/api/accounts"))[1]:
        if a["code"] == code:
            return a["id"]
    raise AssertionError(f"科目不存在：{code}")


def voucher(date, lines):
    entries = [{"account_id": aid(c), "summary": s, "debit": d, "credit": c2}
               for c, s, d, c2 in lines]
    return post(p("/api/vouchers"), {"date": date, "vtype": "记", "entries": entries})


def cf(from_period, to_period=None):
    """返回 (按项目取值的 dict, 原始返回)"""
    to_period = to_period or from_period
    st, r = get(p(f"/api/reports/cashflow?from_period={from_period}&to_period={to_period}"))
    assert st == 200, r
    by_name = {x["name"]: x["amount"] for x in r["rows"]}
    out = {}
    for k, name in STMT.items():
        if name in by_name:
            out[k] = by_name[name]
    out.update({k: v for k, v in by_name.items() if k not in STMT.values()})
    return out, r


def cf_table(period=None, **kw):
    q = f"period={period}" if period else \
        "&".join(f"{k}={v}" for k, v in kw.items())
    st, r = get(p(f"/api/reports/cashflow-table?{q}"))
    assert st == 200, r
    return r


def cf_quarter(period):
    st, r = get(p(f"/api/reports/cashflow-quarter?period={period}"))
    assert st == 200, r
    return r


def row(table, name):
    for r_ in table["rows"]:
        if r_["name"].strip() == name:
            return r_["cells"]
    raise AssertionError(f"表样无此行：{name}")


# /api/reports/cashflow 的行名（CASHFLOW_SECTIONS）
STMT = {
    "sales": "销售商品、提供劳务收到的现金",
    "other_in": "收到其他与经营活动有关的现金",
    "buy": "购买商品、接受劳务支付的现金",
    "salary": "支付给职工以及为职工支付的现金",
    "tax": "支付的各项税费",
    "other_out": "支付其他与经营活动有关的现金",
    "op_net": "经营活动产生的现金流量净额",
    "op_in": "经营活动现金流入小计",
    "op_out": "经营活动现金流出小计",
}
# 税局表样的行名（report_excel CASHFLOW_ROWS）
TBL = {
    "sales": "销售产成品、商品、提供劳务收到的现金",
    "other_in": "收到其他与经营活动有关的现金",
    "buy": "购买原材料、商品、接受劳务支付的现金",
    "salary": "支付的职工薪酬",
    "tax": "支付的税费",
    "other_out": "支付其他与经营活动有关的现金",
}


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/cf28")
    st, r = post("/api/booksets", {"id": "cf28", "name": "现金流量拆分回归",
                                   "opening_year": YEAR})
    assert st == 200, r
    # 期初：银行存款 500000 / 实收资本 500000
    assert put(p("/api/accounts/openings/save"), {
        "year": YEAR,
        "rows": [{"account_id": aid("1002"), "debit": 500000},
                 {"account_id": aid("3001"), "credit": 500000}]})[0] == 200

    # ---- 2042-01 ----
    # 1) 一笔付款同时冲减两类对方科目：工资 202 / 其他应付款 204
    assert voucher(f"{YEAR}-01-10", [
        ("221101", "发放工资", 6000, 0),
        ("2241", "归还郑德恩借款", 4000, 0),
        ("1002", "付款", 0, 10000)])[0] == 200
    # 2) 对方科目金额相等，且分录顺序与上一张相反：结果必须与顺序无关
    assert voucher(f"{YEAR}-01-12", [
        ("2241", "归还往来款", 2000, 0),
        ("221101", "发放工资", 2000, 0),
        ("1002", "付款", 0, 4000)])[0] == 200
    # 3) 红字冲销：整张凭证负数，拆分后仍在各自项目里按负数冲减
    assert voucher(f"{YEAR}-01-15", [
        ("221101", "红冲上月多发工资", -3000, 0),
        ("2241", "红冲上月往来款", -1000, 0),
        ("1002", "红冲上月付款", 0, -4000)])[0] == 200
    # 4) 含税销售收现：销售 10000 + 销项税 300，现金流入按含税额 10300 列示
    assert voucher(f"{YEAR}-01-20", [
        ("1002", "销售收现", 10300, 0),
        ("5001", "销售", 0, 10000),
        ("222101", "销项税额", 0, 300)])[0] == 200
    # 5) 单独缴纳增值税：只有应交税费一个对方科目 → 支付的税费
    assert voucher(f"{YEAR}-01-25", [
        ("222101", "缴纳增值税", 300, 0),
        ("1002", "缴税", 0, 300)])[0] == 200
    # 6) 支付管理费用：支付其他
    assert voucher(f"{YEAR}-01-28", [
        ("560204", "办公费", 1000, 0),
        ("1002", "支付办公费", 0, 1000)])[0] == 200

    # ---- 2042-02 ----
    # 7) 工资 + 代垫社保一起付
    assert voucher(f"{YEAR}-02-10", [
        ("221101", "发放工资", 7000, 0),
        ("2241", "代垫社保", 1500, 0),
        ("1002", "付款", 0, 8500)])[0] == 200
    # 8) 工资净额付现 + 代扣个税挂账：个税未付现，不能摊到现金之外的科目
    assert voucher(f"{YEAR}-02-20", [
        ("221101", "发放工资净额", 3000, 0),
        ("1002", "付款", 0, 2500),
        ("222113", "代扣个人所得税", 0, 500)])[0] == 200

    # ---- 2042-03 ----
    # 9) 缴纳个税 → 支付的税费；10) 含税采购 → 购买商品支付的现金按含税额
    assert voucher(f"{YEAR}-03-05", [
        ("222113", "缴纳个税", 500, 0),
        ("1002", "缴税", 0, 500)])[0] == 200
    assert voucher(f"{YEAR}-03-10", [
        ("1405", "采购库存商品", 2000, 0),
        ("222101", "进项税额", 260, 0),
        ("1002", "付货款", 0, 2260)])[0] == 200
    # 11) 收回其他应收款 → 收到其他与经营活动有关的现金
    assert voucher(f"{YEAR}-03-15", [
        ("1002", "收回备用金", 800, 0),
        ("1221", "收回备用金", 0, 800)])[0] == 200
    yield


class TestSplitByContra:
    def test_一笔付款按对方科目拆到两个项目(self):
        m, _ = cf(f"{YEAR}-01")
        # 工资 6000+2000-3000 = 5000；其他应付款 4000+2000-1000 + 办公费 1000 = 6000
        assert m["salary"] == 5000
        assert m["other_out"] == 6000

    def test_相等金额不再取决于分录顺序(self):
        # 第 1 张凭证 221101 在前、第 2 张 224101 在前，两张都必须是各 2000
        m, _ = cf(f"{YEAR}-01")
        assert m["op_out"] == 10300 + 1000
        # 两张凭证的 202/204 各 2000，未因分录顺序变成 4000/0
        assert m["salary"] == 5000 and m["other_out"] == 6000

    def test_红字冲销按符号冲减各项目(self):
        # 1 月含红冲 -3000/-1000：只剩 5000/5000。若红字串到别的项目，这里会不等
        m, _ = cf(f"{YEAR}-01")
        assert m["buy"] == 0
        assert m["tax"] == 300  # 只交了增值税 300

    def test_含税销售按含税额列示(self):
        m, _ = cf(f"{YEAR}-01")
        assert m["sales"] == 10300  # 10000 + 销项税 300，不从销售额里剔税

    def test_代扣个税挂账不摊现金(self):
        m, _ = cf(f"{YEAR}-02")
        assert m["salary"] == 7000 + 2500  # 2 月：7000（与代垫社保同付）+ 2500（净额付现）
        assert m["other_out"] == 1500
        assert m["tax"] == 0  # 代扣未缴，不产生税费支出

    def test_含税采购按含税额列示(self):
        m, _ = cf(f"{YEAR}-03")
        assert m["buy"] == 2260
        assert m["tax"] == 500
        assert m["other_in"] == 800


class TestStatementIntegrity:
    def test_期末现金与账面一致(self):
        _, r = cf(f"{YEAR}-01", f"{YEAR}-03")
        assert r["balanced"] is True
        assert r["difference"] == 0
        # 期初 500000；1 月 -1000；2 月 -11000；3 月 -2260+800-500 = -1960
        assert r["book_ending_cash"] == 500000 - 1000 - 11000 - 1960

    def test_经营活动净额等于各项目加减(self):
        m, _ = cf(f"{YEAR}-01", f"{YEAR}-03")
        assert (m["sales"] + m["other_in"] - m["buy"] - m["salary"] - m["tax"] - m["other_out"]
                == m["op_net"])

    def test_本月等于当月各笔之和(self):
        jan, _ = cf(f"{YEAR}-01")
        assert jan["sales"] == 10300 and jan["salary"] == 5000

    def test_本年累计等于各月之和(self):
        ytd, _ = cf(f"{YEAR}-01", f"{YEAR}-03")
        total = {}
        for mth in ("01", "02", "03"):
            m, _ = cf(f"{YEAR}-{mth}")
            for k, v in m.items():
                total[k] = round(total.get(k, 0) + v, 2)
        for k in ("sales", "other_in", "buy", "salary", "tax", "other_out"):
            assert total[k] == ytd[k], k


class TestStandardTables:
    def test_本年累计列取年初至今(self):
        t = cf_table(f"{YEAR}-03")
        assert t["columns"] == ["项目", "行次", "本月金额", "本年累计金额"]
        assert row(t, TBL["salary"])[1] == 5000 + 9500 + 0  # 1 月 5000、2 月 9500
        assert row(t, TBL["other_out"])[1] == 6000 + 1500 + 0  # 1 月 6000、2 月 1500

    def test_季报各季度与本年累计(self):
        t = cf_quarter(f"{YEAR}-03")
        assert t["columns"][:3] == ["项目", "行次", "本年累计"]
        assert t["current_quarter"] == 1
        # 一季度 = 1-3 月合计；所选在 1 季度，2-4 季度留空
        assert row(t, TBL["salary"])[0] == 14500
        assert row(t, TBL["salary"])[1] == 14500
        assert row(t, TBL["salary"])[2] is None
        assert row(t, TBL["other_out"])[0] == 7500
        assert row(t, TBL["other_out"])[1] == 7500

    def test_季报季度列等于该季各月之和(self):
        t = cf_quarter(f"{YEAR}-12")
        cols = t["columns"]
        for qi, qname in enumerate(("第一季度", "第二季度", "第三季度", "第四季度")):
            cells = row(t, TBL["salary"])
            got = cells[cols.index(qname) - 2]
            months = [f"{YEAR}-{m:02d}" for m in range(qi * 3 + 1, qi * 3 + 4)]
            want = 0.0
            for mth in months:
                m, _ = cf(mth)
                want = round(want + m["salary"], 2)
            assert got == want, qname
        # 四季合计 = 本年累计
        sal = row(t, TBL["salary"])
        assert sal[0] == round(sum(sal[cols.index(q) - 2] for q in
                                   ("第一季度", "第二季度", "第三季度", "第四季度")), 2)


class TestMappingTakesEffectImmediately:
    def test_改对照表后报表重算而不是用分录缓存的项目(self):
        before, _ = cf(f"{YEAR}-01")
        assert before["salary"] == 5000
        assert post(p("/api/settings/cashflow-map"),
                    {"account_id": aid("221101"), "cashflow_code": "203"})[0] == 200
        try:
            after, _ = cf(f"{YEAR}-01")
            assert after["salary"] == 0
            assert after["tax"] == 300 + 5000
        finally:
            assert post(p("/api/settings/cashflow-map"),
                        {"account_id": aid("221101"), "cashflow_code": "202"})[0] == 200
        again, _ = cf(f"{YEAR}-01")
        assert again["salary"] == 5000
