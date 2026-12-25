"""导入冲销凭证的识别（账套 t16 / 会计年度 2037）

场景：其它系统导出的账里，冲销凭证与普通凭证结构完全一样，只在摘要里写被冲销的凭证：
      【冲销 2023-02-28 记-011号凭证】 发放2023年1月工资
以前导入后查看凭证看不到任何冲销状态，只能人工看摘要；现在导入即识别：
- 冲销凭证 reverse_of_id 指向原凭证，列表/详情显示【红冲凭证】并可跳转；
- 原凭证显示【已红冲】（is_reversed），且不能再修改/作废/重复冲销；
- 识别按摘要引用解析（日期 + 凭证号），找不到原凭证只报告不猜测。
"""
import io

import pytest
from openpyxl import Workbook

from conftest import api, delete, get, post, put, upload

B = "book_id=t16"

HEADERS = [
    "凭证类别", "凭证号", "凭证日期", "附单据数", "摘要", "科目编码", "科目名称",
    "借方金额", "贷方金额",
    "项目编码", "项目", "客户编码", "客户", "供应商编码", "供应商",
    "部门编码", "部门", "员工编码", "员工", "存货编码", "存货",
    "规格型号", "数量", "计量单位", "单价", "外币金额", "币种", "汇率", "制单人", "审核人",
]


def p(path):
    return path + ("&" if "?" in path else "?") + B


def row(no, date, summary, code, name, debit, credit, **kw):
    values = {
        "凭证类别": "记", "凭证号": no, "凭证日期": date, "附单据数": 1,
        "摘要": summary, "科目编码": code, "科目名称": name,
        "借方金额": debit, "贷方金额": credit,
        "币种": "CNY", "汇率": 1, "制单人": "张三", "审核人": "李四",
    }
    values.update(kw)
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


def import_rows(rows):
    return upload(p("/api/data/import/vouchers"), "v.xlsx", xlsx(rows))


def vouchers(year="2037"):
    rows = get(p(f"/api/vouchers?year={year}&size=200"))[1]["rows"]
    return {v["source_no"]: v for v in rows}


def detail(vid):
    return get(p(f"/api/vouchers/{vid}"))[1]


@pytest.fixture(scope="module", autouse=True)
def book(server):
    delete("/api/booksets/t16")
    st, r = post("/api/booksets", {"id": "t16", "name": "冲销识别测试账套",
                                   "opening_year": "2037"})
    assert st == 200, r
    yield
    delete("/api/booksets/t16")


class TestImportDetect:
    """导入即识别冲销关系：原凭证已红冲、冲销凭证可追溯"""

    def test_导入冲销凭证后原凭证标记已红冲(self):
        st, r = import_rows([
            # 原凭证：发放 2037 年 1 月工资
            row("记-101", "2037-01-31", "发放2023年1月工资", "221101", "工资", 5000, 0),
            row("记-101", "2037-01-31", "发放2023年1月工资", "1002", "银行存款", 0, 5000),
            # 冲销凭证：红字（负数）同方向，摘要写明冲销的是哪张凭证
            row("记-102", "2037-02-28",
                "【冲销 2037-01-31 记-101号凭证】 发放2023年1月工资",
                "221101", "工资", -5000, 0),
            row("记-102", "2037-02-28",
                "【冲销 2037-01-31 记-101号凭证】 发放2023年1月工资",
                "1002", "银行存款", 0, -5000),
        ])
        assert st == 200, r
        assert r["errors"] == []
        assert r["reversed_marked"] == 1
        assert r["reverse_unmatched"] == [] and r["reverse_warnings"] == []

        vs = vouchers()
        origin, rev = vs["记-101"], vs["记-102"]
        # 原凭证：已红冲，并指出被谁冲销
        assert origin["is_reversed"] is True
        assert origin["reversed_by_no"] == rev["voucher_no"]
        assert origin["reverse_of_id"] is None
        # 冲销凭证：红冲凭证，指向原凭证
        assert rev["reverse_of_id"] == origin["id"]
        assert rev["reverse_of_no"] == origin["voucher_no"]
        assert rev["is_reversed"] is False

        # 详情接口同样带冲销关系，便于前端跳转
        d = detail(rev["id"])
        assert d["reverse_of"]["id"] == origin["id"]
        assert d["reverse_of"]["voucher_no"] == origin["voucher_no"]
        assert d["is_reversed"] is False
        od = detail(origin["id"])
        assert od["is_reversed"] is True
        assert [x["voucher_no"] for x in od["reversed_by"]] == [rev["voucher_no"]]

    def test_冲销后账簿净额归零(self):
        """红字冲销与原凭证净影响为 0：发生额合计归零、余额不残留"""
        st, tb = get(p("/api/books/trial-balance?from_period=2037-01&to_period=2037-02"))
        assert st == 200, tb
        row_ = {r["code"]: r for r in tb["rows"]}["221101"]
        assert row_["period_debit"] == 0 and row_["period_credit"] == 0
        assert row_["closing_debit"] == 0 and row_["closing_credit"] == 0
        assert tb["balanced"] is True


class TestSummaryVariants:
    """摘要写法的兼容：日期可有可无、括号可有可无、年月日写法"""

    def test_四种摘要写法都能识别(self):
        cases = [
            ("记-201", "冲销 记-201号凭证 发放2037年2月工资"),
            ("记-202", "红字冲销【记-202号凭证】发放2037年2月工资"),
            ("记-203", "【红字冲销：2037-03-10 记-203号凭证】 发放工资"),
            ("记-204", "冲销2037年3月10日 记-204号凭证 发放工资"),
        ]
        st, r = import_rows([
            row("记-201", "2037-03-10", "发放2037年2月工资", "221101", "工资", 800, 0),
            row("记-201", "2037-03-10", "发放2037年2月工资", "1002", "银行存款", 0, 800),
            row("记-202", "2037-03-10", "发放2037年2月工资", "221101", "工资", 700, 0),
            row("记-202", "2037-03-10", "发放2037年2月工资", "1002", "银行存款", 0, 700),
            row("记-203", "2037-03-10", "发放2037年2月工资", "221101", "工资", 600, 0),
            row("记-203", "2037-03-10", "发放2037年2月工资", "1002", "银行存款", 0, 600),
            row("记-204", "2037-03-10", "发放2037年2月工资", "221101", "工资", 500, 0),
            row("记-204", "2037-03-10", "发放2037年2月工资", "1002", "银行存款", 0, 500),
            # 四种写法的冲销凭证（红字）
            row("记-211", "2037-03-31", cases[0][1], "221101", "工资", -800, 0),
            row("记-211", "2037-03-31", cases[0][1], "1002", "银行存款", 0, -800),
            row("记-212", "2037-03-31", cases[1][1], "221101", "工资", -700, 0),
            row("记-212", "2037-03-31", cases[1][1], "1002", "银行存款", 0, -700),
            row("记-213", "2037-03-31", cases[2][1], "221101", "工资", -600, 0),
            row("记-213", "2037-03-31", cases[2][1], "1002", "银行存款", 0, -600),
            row("记-214", "2037-03-31", cases[3][1], "221101", "工资", -500, 0),
            row("记-214", "2037-03-31", cases[3][1], "1002", "银行存款", 0, -500),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 4, r
        vs = vouchers()
        for src, rev_src in zip(["记-201", "记-202", "记-203", "记-204"],
                                ["记-211", "记-212", "记-213", "记-214"]):
            assert vs[src]["is_reversed"] is True, src
            assert vs[rev_src]["reverse_of_id"] == vs[src]["id"], rev_src

    def test_普通摘要不被误判(self):
        """没有冲销引用的摘要（含“冲销：”前缀、普通文字）不建立关系"""
        st, r = import_rows([
            row("记-221", "2037-04-10", "冲销上月计提的工资", "221101", "工资", 100, 0),
            row("记-221", "2037-04-10", "冲销上月计提的工资", "1002", "银行存款", 0, 100),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 0
        v = vouchers()["记-221"]
        assert v["reverse_of_id"] is None and v["is_reversed"] is False


class TestUnmatched:
    """引用对不上时的处理：只报告，不猜测"""

    def test_原凭证不存在时不建立关系(self):
        st, r = import_rows([
            row("记-301", "2037-05-10",
                "【冲销 2037-05-01 记-999号凭证】 支付房租", "560204", "办公费", -300, 0),
            row("记-301", "2037-05-10",
                "【冲销 2037-05-01 记-999号凭证】 支付房租", "1002", "银行存款", 0, -300),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 0
        assert len(r["reverse_unmatched"]) == 1
        assert r["reverse_unmatched"][0]["ref_no"] == "记-999"
        v = vouchers()["记-301"]
        assert v["reverse_of_id"] is None and v["is_reversed"] is False

    def test_日期对不上时不建立关系(self):
        """摘要写明的日期与凭证实际日期不在同一期间，视为引用不可靠"""
        st, r = import_rows([
            row("记-311", "2037-05-10", "支付房租", "560204", "办公费", 400, 0),
            row("记-311", "2037-05-10", "支付房租", "1002", "银行存款", 0, 400),
            row("记-312", "2037-05-31",
                "【冲销 2037-01-10 记-311号凭证】 支付房租", "560204", "办公费", -400, 0),
            row("记-312", "2037-05-31",
                "【冲销 2037-01-10 记-311号凭证】 支付房租", "1002", "银行存款", 0, -400),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 0
        assert any(u["ref_no"] == "记-311" for u in r["reverse_unmatched"])
        assert vouchers()["记-311"]["is_reversed"] is False


class TestWarnings:
    """金额方向提示：同方向正数的“冲销”不会让净额归零"""

    def test_同方向正数冲销给出提示(self):
        st, r = import_rows([
            row("记-401", "2037-06-10", "购买办公用品", "560204", "办公费", 300, 0),
            row("记-401", "2037-06-10", "购买办公用品", "1002", "银行存款", 0, 300),
            row("记-402", "2037-06-30",
                "【冲销 2037-06-10 记-401号凭证】 购买办公用品",
                "560204", "办公费", 300, 0),
            row("记-402", "2037-06-30",
                "【冲销 2037-06-10 记-401号凭证】 购买办公用品",
                "1002", "银行存款", 0, 300),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 1  # 关系照常识别
        assert len(r["reverse_warnings"]) == 1
        assert "同方向正数" in r["reverse_warnings"][0]["message"]
        assert r["reverse_warnings"][0]["reverse_of"].startswith("记-")


class TestIdempotent:
    """重复识别 / 重复导入都不重复建立关系"""

    def test_重复调用识别接口幂等(self):
        st, r = post(p("/api/vouchers/detect-reversals"))
        assert st == 200, r
        assert r["marked"] == 0
        st, r2 = post(p("/api/vouchers/detect-reversals"))
        assert st == 200 and r2["marked"] == 0

    def test_重复导入同一文件不重复标记(self):
        st, r = import_rows([
            row("记-101", "2037-01-31", "发放2023年1月工资", "221101", "工资", 5000, 0),
            row("记-101", "2037-01-31", "发放2023年1月工资", "1002", "银行存款", 0, 5000),
            row("记-102", "2037-02-28",
                "【冲销 2037-01-31 记-101号凭证】 发放2023年1月工资",
                "221101", "工资", -5000, 0),
            row("记-102", "2037-02-28",
                "【冲销 2037-01-31 记-101号凭证】 发放2023年1月工资",
                "1002", "银行存款", 0, -5000),
        ])
        assert st == 200, r
        assert r["reversed_marked"] == 0  # 已是冲销关系，不重复处理
        vs = vouchers()
        assert vs["记-101"]["is_reversed"] is True
        assert vs["记-102"]["reverse_of_id"] == vs["记-101"]["id"]


class TestProtection:
    """识别出的冲销关系同样受红字冲销规则保护"""

    def test_已冲销的原凭证不能修改和作废(self):
        vs = vouchers()
        origin = vs["记-101"]
        st, r = put(p(f"/api/vouchers/{origin['id']}"), {
            "date": origin["date"], "vtype": "记",
            "entries": [{"account_id": e["account_id"], "summary": e["summary"],
                         "debit": e["debit"], "credit": e["credit"]}
                        for e in detail(origin["id"])["entries"]],
        })
        assert st == 400 and "红字冲销" in r["detail"]
        st, r = post(p(f"/api/vouchers/{origin['id']}/void"))
        assert st == 400 and "红字冲销" in r["detail"]

    def test_已冲销的原凭证不能再手工冲销(self):
        vs = vouchers()
        origin = vs["记-101"]
        st, r = post(p(f"/api/vouchers/{origin['id']}/reverse"))
        assert st == 400 and "不能重复冲销" in r["detail"]


class TestManualDetect:
    """手工录入的冲销引用也能通过识别接口补状态"""

    def test_手工凭证按摘要识别(self):
        accs = get(p("/api/accounts"))[1]
        aid = {a["code"]: a["id"] for a in accs}
        st, origin = post(p("/api/vouchers"), {
            "date": "2037-07-10", "vtype": "记",
            "entries": [
                {"account_id": aid["560204"], "summary": "购买办公用品", "debit": 200, "credit": 0},
                {"account_id": aid["1002"], "summary": "购买办公用品", "debit": 0, "credit": 200},
            ],
        })
        assert st == 200, origin
        # 摘要引用原凭证的编号（voucher_no 形如 记-203707-001）
        st, rev = post(p("/api/vouchers"), {
            "date": "2037-07-31", "vtype": "记",
            "entries": [
                {"account_id": aid["560204"],
                 "summary": f"【冲销 2037-07-10 {origin['voucher_no']}号凭证】 购买办公用品",
                 "debit": -200, "credit": 0},
                {"account_id": aid["1002"],
                 "summary": f"【冲销 2037-07-10 {origin['voucher_no']}号凭证】 购买办公用品",
                 "debit": 0, "credit": -200},
            ],
        })
        assert st == 200, rev
        assert detail(rev["id"])["reverse_of_id"] is None  # 手工录入时还没有关系

        st, r = post(p("/api/vouchers/detect-reversals"))
        assert st == 200, r
        assert r["marked"] == 1
        assert detail(rev["id"])["reverse_of_id"] == origin["id"]
        assert detail(origin["id"])["is_reversed"] is True
