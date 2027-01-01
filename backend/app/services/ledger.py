"""核心会计计算：余额、账簿、报表。

设计原则：
- 所有金额 r2() 保留 2 位小数。
- 借方为正的净额 net = 借 - 贷。
- 负债/权益/收入类以贷方为正列示（= -net）。
- 只有叶子科目允许记账/录入期初，汇总按科目编码前缀上卷。
- 报表恒等式：Σ全部科目净额 = 0 ⇒ 资产 = 负债 + 所有者权益 + 本期净利润，
  其中 未分配利润 = 本年利润/利润分配科目(默认 3103/3104，可被结转配置改写；贷方)
  + 未结转本年损益净额，保证任何结转/冲销状态下资产负债表均平衡。
"""
import json
from decimal import Decimal, ROUND_HALF_UP
from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from ..models import (
    Account, Voucher, VoucherEntry, OpeningBalance, Setting, CashflowItem,
)


def r2(x) -> float:
    return float(Decimal(str(x if x is not None else 0)).quantize(Decimal("0.01"), ROUND_HALF_UP))


def get_setting(db: Session, key: str, default: str = "") -> str:
    s = db.query(Setting).filter(Setting.key == key).first()
    return s.value if s and s.value not in (None, "") else default


def valid_period(period: str) -> bool:
    if not period or len(period) != 7 or period[4] != "-":
        return False
    try:
        y, m = int(period[:4]), int(period[5:7])
        return 1 <= m <= 12 and y > 1990
    except ValueError:
        return False


def period_range(from_period: str, to_period: str):
    if not valid_period(from_period) or not valid_period(to_period) or from_period > to_period:
        return []
    out, y, m = [], int(from_period[:4]), int(from_period[5:7])
    ty, tm = int(to_period[:4]), int(to_period[5:7])
    while (y, m) <= (ty, tm):
        out.append(f"{y:04d}-{m:02d}")
        m += 1
        if m > 12:
            m, y = 1, y + 1
    return out


def account_by_code(db: Session, code: str):
    return db.query(Account).filter(Account.code == code).first()


# 标准收入科目家族（损益类-收入）
INCOME_CODE_PREFIXES = ("5001", "5051", "5111", "5301")


def infer_category(code: str, direction: str = "D") -> str:
    """按科目编码推断核算类型：资产/负债/权益/成本/损益（收入/费用）"""
    c = (code or "")[:1]
    if c == "1":
        return "asset"
    if c == "2":
        return "liability"
    if c == "3":
        return "equity"
    if c == "4":
        return "cost"
    if code.startswith(INCOME_CODE_PREFIXES):
        return "income"
    return "expense"


def account_ids_for(db: Session, code: str, rollup: bool = True) -> list:
    acc = account_by_code(db, code)
    if not acc:
        return []
    if not rollup:
        return [acc.id]
    return [a.id for a in db.query(Account).filter(Account.code.like(f"{code}%")).all()]


DEFAULT_PROFIT_CODES = ("3103", "3104")


def profit_account_codes(db: Session) -> list:
    """本年利润/利润分配科目编码：默认 3103/3104 + 结转配置里指定的利润科目。

    结转本期损益、结转未分配利润两步的记账科目都可以在【结转配置】中改到自建科目
    （如自建 3105 本年利润）。报表若只认 3103/3104，改配置后结转出来的利润会被
    归到「其他权益」，未分配利润漏计、资产负债表与利润表对不上。
    """
    codes = list(DEFAULT_PROFIT_CODES)
    for key in ("profit_account", "retained_account"):
        v = get_setting(db, key, "")
        if v:
            codes.append(str(v).strip())
    raw = get_setting(db, "carryover_config", "")
    if raw:
        try:
            saved = json.loads(raw)
        except ValueError:
            saved = {}
        steps = saved.get("steps") or {}
        for kind, roles in (("profit", ("profit",)),
                            ("retain_profit", ("profit", "retained"))):
            accounts = ((steps.get(kind) or {}).get("accounts") or {})
            for role in roles:
                v = accounts.get(role)
                if v:
                    codes.append(str(v).strip())
    return [c for c in dict.fromkeys(codes) if c]


def profit_account_ids(db: Session) -> list:
    """本年利润/利润分配科目 id（含下级）"""
    ids = []
    for code in profit_account_codes(db):
        ids.extend(account_ids_for(db, code, rollup=True))
    return list(dict.fromkeys(ids))


def _entry_sums(db: Session, ids, from_period=None, to_period=None, period=None,
                exclude_kind=None):
    q = db.query(
        func.coalesce(func.sum(VoucherEntry.debit), 0.0),
        func.coalesce(func.sum(VoucherEntry.credit), 0.0),
    ).join(Voucher, Voucher.id == VoucherEntry.voucher_id).filter(
        VoucherEntry.account_id.in_(ids), Voucher.status == "posted"
    )
    if exclude_kind:
        q = q.filter((Voucher.carryover_kind.is_(None)) | (Voucher.carryover_kind != exclude_kind))
    if period:
        q = q.filter(Voucher.period == period)
    else:
        if from_period:
            q = q.filter(Voucher.period >= from_period)
        if to_period:
            q = q.filter(Voucher.period <= to_period)
    d, c = q.one()
    return r2(d or 0), r2(c or 0)


def _years_with_opening(db: Session, before_period: str, nonzero_only: bool = False):
    """≤ before_period 年度中已有期初数据的年度（升序）"""
    year = before_period[:4]
    q = db.query(OpeningBalance.year).filter(OpeningBalance.year <= year)
    if nonzero_only:
        q = q.filter(or_(OpeningBalance.debit != 0, OpeningBalance.credit != 0,
                         OpeningBalance.quantity != 0))
    return sorted({r[0] for r in q.distinct()})


def opening_anchor_year(db: Session, before_period: str) -> str:
    """期初锚定年度：取 ≤ before_period 年份的最近一个“已录入期初”的年度。

    - “已录入”= 该年度存在非零期初行；只有全零期初行的年度视为年期初尚未更新，
      自动忽略并继续向更早年度锚定，跨年连续累计（避免新年度余额被错误清零）。
    - 从未录入过期初（如只导入了多年度凭证）时，锚定到最早有已记账凭证的年度，
      使余额/报表自建账起连续累计（否则每年年初余额被清成 0、期末余额漏掉以前年度）。
    - 新年度录入了非零期初即以该年度为准（重新建账口径），全部科目同基准，
      保证资产负债表在任意年度都恒平。
    """
    year = before_period[:4]
    nz = _years_with_opening(db, before_period, nonzero_only=True)
    if nz:
        return nz[-1]
    # 无任何非零期初：锚定到最早有已记账凭证的年度（跨年连续累计）
    first = (db.query(func.min(Voucher.period))
             .filter(Voucher.status == "posted").scalar() or "")
    fy = str(first)[:4]
    return fy if fy and fy <= year else year


def account_opening_anchor(db: Session, account_id: int, before_period: str) -> str:
    """科目的期初锚定年度（与 opening_sums 同基准）"""
    return opening_anchor_year(db, before_period)


def net_side(od: float, oc: float):
    """借/贷毛额 → 单边余额（余额表期初/期末口径：余额只列在余额方向一侧）"""
    net = r2((od or 0) - (oc or 0))
    return (net, 0.0) if net >= 0 else (0.0, -net)


def opening_sums(db: Session, ids, before_period: str):
    """before_period 之前的期初 + 发生额（跨年锚定到最近已录入期初的年度）"""
    ids = list(dict.fromkeys(ids or []))
    if not ids:
        return 0.0, 0.0
    anchor = opening_anchor_year(db, before_period)
    ob = db.query(
        func.coalesce(func.sum(OpeningBalance.debit), 0.0),
        func.coalesce(func.sum(OpeningBalance.credit), 0.0),
    ).filter(OpeningBalance.account_id.in_(ids), OpeningBalance.year == anchor).one()
    od, oc = r2(ob[0] or 0), r2(ob[1] or 0)
    q = db.query(
        func.coalesce(func.sum(VoucherEntry.debit), 0.0),
        func.coalesce(func.sum(VoucherEntry.credit), 0.0),
    ).join(Voucher, Voucher.id == VoucherEntry.voucher_id).filter(
        VoucherEntry.account_id.in_(ids), Voucher.status == "posted",
        Voucher.period >= f"{anchor}-01", Voucher.period < before_period,
    )
    d, c = q.one()
    return r2(od + (d or 0)), r2(oc + (c or 0))


def balance_block(db: Session, ids, period=None, from_period=None, to_period=None):
    start = period or from_period or f"{to_period[:4]}-01"
    od, oc = opening_sums(db, ids, start)
    pd, pc = _entry_sums(db, ids, from_period=from_period, to_period=to_period, period=period)
    if period:
        pd, pc = _entry_sums(db, ids, period=period)
    net = r2((od + pd) - (oc + pc))
    cd, cc = (net, 0.0) if net >= 0 else (0.0, -net)
    # 期初按余额口径列示（单边），避免把区间前的借贷累计发生额当成期初余额
    odn, ocn = net_side(od, oc)
    return {
        "opening_debit": odn, "opening_credit": ocn,
        "period_debit": pd, "period_credit": pc,
        "closing_debit": cd, "closing_credit": cc,
    }


def signed_balance(db: Session, ids, to_period: str) -> float:
    """截至 to_period 期末的净额（借方为正）。

    期初余额按年度存放，因此发生额必须限定在同一年度内，
    否则跨年数据会把以前年度分录重复计入。
    """
    year_start = f"{to_period[:4]}-01"
    od, oc = opening_sums(db, ids, year_start)
    d, c = _entry_sums(db, ids, from_period=year_start, to_period=to_period)
    return r2((od + d) - (oc + c))


def all_time_balance(db: Session, ids) -> float:
    """全部期初 + 全部发生额的净额（借方为正），与账簿期末余额同口径"""
    d, c = opening_sums(db, ids, "9999-12")
    return r2(d - c)


# ---------------- 账簿 ----------------

def general_ledger(db: Session, period: str = None, from_period: str = None,
                   to_period: str = None):
    rows = []
    for a in db.query(Account).order_by(Account.code).all():
        ids = account_ids_for(db, a.code, rollup=True)
        b = balance_block(db, ids, period=period, from_period=from_period,
                          to_period=to_period)
        rows.append({"code": a.code, "name": a.name, "level": a.level,
                     "direction": a.direction, **b})
    return rows


def balance_table(db: Session, period: str = None, from_period: str = None,
                  to_period: str = None):
    return general_ledger(db, period=period, from_period=from_period,
                          to_period=to_period)


def detail_ledger(db: Session, code: str, from_period: str, to_period: str, rollup: bool = True):
    acc = account_by_code(db, code)
    if not acc:
        return {"account": None, "opening": {"debit": 0, "credit": 0}, "rows": []}
    ids = account_ids_for(db, code, rollup=rollup)
    od, oc = opening_sums(db, ids, from_period)
    odn, ocn = net_side(od, oc)
    acc_map = {a.id: a for a in db.query(Account).all()}
    rows = []
    net = r2(od - oc)
    entries = db.query(VoucherEntry, Voucher).join(
        Voucher, Voucher.id == VoucherEntry.voucher_id
    ).filter(
        VoucherEntry.account_id.in_(ids), Voucher.status == "posted",
        Voucher.period >= from_period, Voucher.period <= to_period,
    ).order_by(Voucher.date, Voucher.voucher_no, VoucherEntry.line_no).all()
    for e, v in entries:
        net = r2(net + e.debit - e.credit)
        rows.append({
            "date": v.date, "period": v.period, "voucher_no": v.voucher_no,
            "source_no": v.source_no or "",
            "summary": e.summary, "account_code": acc_map[e.account_id].code,
            "account_name": acc_map[e.account_id].name,
            "debit": e.debit, "credit": e.credit,
            "balance_debit": net if net >= 0 else 0.0,
            "balance_credit": -net if net < 0 else 0.0,
        })
    return {"account": {"code": acc.code, "name": acc.name, "direction": acc.direction},
            "opening": {"debit": odn, "credit": ocn}, "rows": rows}


def journal(db: Session, from_period: str, to_period: str):
    acc_map = {a.id: a for a in db.query(Account).all()}
    entries = db.query(VoucherEntry, Voucher).join(
        Voucher, Voucher.id == VoucherEntry.voucher_id
    ).filter(
        Voucher.status == "posted",
        Voucher.period >= from_period, Voucher.period <= to_period,
    ).order_by(Voucher.date, Voucher.voucher_no, VoucherEntry.line_no).all()
    rows = []
    for e, v in entries:
        a = acc_map[e.account_id]
        rows.append({
            "date": v.date, "period": v.period, "voucher_no": v.voucher_no,
            "source_no": v.source_no or "",
            "vtype": v.vtype, "summary": e.summary,
            "account_code": a.code, "account_name": a.name,
            "debit": e.debit, "credit": e.credit,
            "quantity": e.quantity, "unit": e.unit,
        })
    return rows


def multi_column_ledger(db: Session, code: str, from_period: str, to_period: str):
    acc = account_by_code(db, code)
    if not acc:
        return {"account": None, "columns": [], "rows": [], "total": {}}
    children = db.query(Account).filter(Account.parent_code == code).order_by(Account.code).all()
    if not children:
        children = [acc]
    col_map = {a.id: a for a in children}
    entries = db.query(VoucherEntry, Voucher).join(
        Voucher, Voucher.id == VoucherEntry.voucher_id
    ).filter(
        VoucherEntry.account_id.in_(list(col_map.keys())), Voucher.status == "posted",
        Voucher.period >= from_period, Voucher.period <= to_period,
    ).order_by(Voucher.date, Voucher.voucher_no, VoucherEntry.line_no).all()
    rows = []
    for e, v in entries:
        a = col_map[e.account_id]
        cols = {c.code: 0.0 for c in children}
        cols[a.code] = r2(e.debit - e.credit)
        rows.append({
            "date": v.date, "voucher_no": v.voucher_no, "summary": e.summary,
            "account_code": a.code, "account_name": a.name,
            "columns": cols, "debit": e.debit, "credit": e.credit,
        })
    total = {c.code: r2(sum(r["columns"][c.code] for r in rows)) for c in children}
    return {"account": {"code": acc.code, "name": acc.name},
            "columns": [{"code": c.code, "name": c.name} for c in children],
            "rows": rows, "total": total}


def trial_balance(db: Session, period: str = None, from_period: str = None,
                  to_period: str = None):
    """试算平衡表（支持单期间或起止区间）。

    口径：
    - 覆盖全部末级科目，以及历史上被直接记账/录入期初的非末级科目，
      保证 Σ期初 + Σ发生 始终纳入合计，避免个别科目被漏计导致“试算不平衡”。
    - 期初 = 区间开始前余额（跨年锚定），本期 = 区间发生额，期末 = 期初 + 本期。
    """
    to_period = to_period or period
    from_period = from_period or to_period
    if not (valid_period(from_period) and valid_period(to_period)) or from_period > to_period:
        raise ValueError("期间格式应为 YYYY-MM，且起始期间不能晚于截止期间")

    # 科目范围：全部末级 + 有期初/发生额的非末级（历史数据兜底）
    scope = []
    for a in db.query(Account).order_by(Account.code).all():
        if a.is_leaf:
            scope.append(a)
            continue
        ob = (db.query(OpeningBalance.id)
              .filter(OpeningBalance.account_id == a.id).first())
        if ob:
            scope.append(a)
            continue
        d, c = _entry_sums(db, [a.id], from_period=from_period, to_period=to_period)
        if d or c:
            scope.append(a)

    td = tc = 0.0
    tod = toc = tpd = tpc = 0.0
    rows = []
    for a in scope:
        od, oc = opening_sums(db, [a.id], from_period)
        pd, pc = _entry_sums(db, [a.id], from_period=from_period, to_period=to_period)
        net = r2((od + pd) - (oc + pc))
        d = net if net > 0 else 0.0
        c = -net if net < 0 else 0.0
        td, tc = r2(td + d), r2(tc + c)
        odn, ocn = net_side(od, oc)
        tod, toc = r2(tod + odn), r2(toc + ocn)
        tpd, tpc = r2(tpd + pd), r2(tpc + pc)
        rows.append({
            "code": a.code, "name": a.name, "debit": d, "credit": c,
            "is_leaf": bool(a.is_leaf),
            "opening_debit": odn, "opening_credit": ocn,
            "period_debit": pd, "period_credit": pc,
            "closing_debit": d, "closing_credit": c,
        })
    return {"rows": rows, "total_debit": td, "total_credit": tc,
            "total_opening_debit": tod, "total_opening_credit": toc,
            "total_period_debit": tpd, "total_period_credit": tpc,
            "balanced": abs(td - tc) < 0.005,
            "difference": r2(td - tc),
            "period": to_period, "from_period": from_period, "to_period": to_period}


# ---------------- 报表 ----------------

def _code_net(db: Session, code: str, to_period: str = None, from_period: str = None,
              exclude_kind: str = None) -> float:
    """科目（含下级）净额；to_period 截止余额，或 from..to 区间发生净额"""
    ids = account_ids_for(db, code, rollup=True)
    if not ids:
        return 0.0
    if from_period is not None:
        d, c = _entry_sums(db, ids, from_period=from_period, to_period=to_period,
                           exclude_kind=exclude_kind)
        return r2(d - c)
    return signed_balance(db, ids, to_period=to_period)


def _accounts_with_own_data(db: Session) -> set:
    """自身有期初或发生额的科目（含被直接记账的非末级科目）"""
    ids = {r[0] for r in db.query(OpeningBalance.account_id).distinct()}
    ids |= {r[0] for r in db.query(VoucherEntry.account_id).distinct()}
    return ids


def pl_net_total(db: Session, to_period: str = None, before_period: str = None) -> float:
    """损益类科目净额合计（借方为正）= 尚未结转的经营成果

    口径：末级科目 + 历史上被直接记账/录入期初的非末级损益科目（只计自身发生额，
    不重复上卷）；已结转部分经结转损益凭证进入 3103/3104，故此值即“未结转本年损益”。
    可跨年累计：第二年及以后，未结转的以前年度损益仍应计入未分配利润。
    """
    own = _accounts_with_own_data(db)
    total = 0.0
    for a in db.query(Account).filter(Account.category.in_(("income", "expense"))).all():
        if not (a.is_leaf or a.id in own):
            continue
        if before_period is not None:
            d, c = opening_sums(db, [a.id], before_period)
            total = r2(total + d - c)
        else:
            total = r2(total + signed_balance(db, [a.id], to_period=to_period))
    return total


def undistributed_profit(db: Session, to_period: str = None, before_period: str = None) -> float:
    """未分配利润（贷方为正）= 本年利润/利润分配余额 + 未结转本年损益

    本年利润/利润分配科目 = 3103/3104 + 结转配置中指定的科目（见 profit_account_codes），
    任何结转状态下都成立，且跨年连续：年初未分配利润 = 上年末未分配利润。
    """
    ids = profit_account_ids(db)
    if before_period is not None:
        d, c = opening_sums(db, ids, before_period)
        bal = r2(d - c)
    else:
        bal = signed_balance(db, ids, to_period=to_period)
    return r2(-(bal + pl_net_total(db, to_period=to_period, before_period=before_period)))


def _leaf_sum(db: Session, predicate, to_period=None, from_period=None,
              exclude_kind=None) -> float:
    """口径同 pl_net_total：末级科目 + 历史上被直接记账/录入期初的非末级科目，
    只计各科目自身发生额（不上卷、不重复）。

    非末级损益科目自身也可能有发生额（工资先记在子科目、之后才新增下级；
    其它系统导入的凭证直接记在上级科目），漏掉这部分会让营业收入/营业成本
    比账簿少算，利润表与“本年利润”对不上。
    """
    own = _accounts_with_own_data(db)
    total = 0.0
    for a in db.query(Account).all():
        if not (a.is_leaf or a.id in own):
            continue
        if predicate(a):
            if from_period is not None:
                d, c = _entry_sums(db, [a.id], from_period=from_period,
                                   to_period=to_period, exclude_kind=exclude_kind)
                total = r2(total + (d - c))
            else:
                total = r2(total + signed_balance(db, [a.id], to_period=to_period))
    return total


def pl_components(db: Session, from_period: str, to_period: str, exclude_kind: str = None):
    """损益类各组成（发生净额；收入类为贷方正，费用类为借方正）

    exclude_kind="profit" 时剔除结转损益凭证，用于利润表/所得税计提，
    使结转后报表仍能反映真实经营成果。
    """
    def move(code, sign):
        v = _code_net(db, code, to_period=to_period, from_period=from_period,
                      exclude_kind=exclude_kind)
        return v if sign == "D" else r2(-v)

    def cat_move(pred, sign):
        v = _leaf_sum(db, pred, to_period=to_period, from_period=from_period,
                      exclude_kind=exclude_kind)
        return v if sign == "D" else r2(-v)

    is_income = lambda a: a.category == "income"
    is_expense = lambda a: a.category == "expense"
    revenue = cat_move(lambda a: is_income(a) and not a.code.startswith(("5111", "5301")), "C")
    cost = cat_move(lambda a: is_expense(a) and not a.code.startswith(("5403", "5601", "5602", "5603", "5711", "5801")), "D")
    return {
        "revenue": revenue,
        "cost": cost,
        "tax_surcharge": move("5403", "D"),
        "selling": move("5601", "D"),
        "admin": move("5602", "D"),
        "finance": move("5603", "D"),
        "invest_income": move("5111", "C"),
        "nonop_income": move("5301", "C"),
        "nonop_expense": move("5711", "D"),
        "income_tax": move("5801", "D"),
    }


def profit_net(db: Session, from_period: str, to_period: str) -> float:
    p = pl_components(db, from_period, to_period)
    return r2(p["revenue"] - p["cost"] - p["tax_surcharge"] - p["selling"]
              - p["admin"] - p["finance"] + p["invest_income"] + p["nonop_income"]
              - p["nonop_expense"] - p["income_tax"])


def profit_net_ytd(db: Session, to_period: str) -> float:
    return profit_net(db, f"{to_period[:4]}-01", to_period)


INCOME_ROWS = [
    ("一、营业收入", "revenue", 1),
    ("　减：营业成本", "cost", -1),
    ("　　　营业税金及附加", "tax_surcharge", -1),
    ("　　　销售费用", "selling", -1),
    ("　　　管理费用", "admin", -1),
    ("　　　财务费用", "finance", -1),
    ("　加：投资收益（损失以“-”号填列）", "invest_income", 1),
    ("二、营业利润（亏损以“-”号填列）", "op_profit", None),
    ("　加：营业外收入", "nonop_income", 1),
    ("　减：营业外支出", "nonop_expense", -1),
    ("三、利润总额（亏损以“-”号填列）", "total_profit", None),
    ("　减：所得税费用", "income_tax", -1),
    ("四、净利润（净亏损以“-”号填列）", "net_profit", None),
]


def _build_income_rows(p: dict):
    rows, calc = [], {}
    for name, key, sign in INCOME_ROWS:
        if sign is not None:
            v = r2(p[key])
            calc[key] = v
            rows.append({"name": name, "value": v, "type": "line"})
        elif key == "op_profit":
            v = r2(calc["revenue"] - calc["cost"] - calc["tax_surcharge"]
                   - calc["selling"] - calc["admin"] - calc["finance"] + calc["invest_income"])
            rows.append({"name": name, "value": v, "type": "calc"})
            calc[key] = v
        elif key == "total_profit":
            v = r2(calc["op_profit"] + calc["nonop_income"] - calc["nonop_expense"])
            rows.append({"name": name, "value": v, "type": "calc"})
            calc[key] = v
        else:
            v = r2(calc["total_profit"] - calc["income_tax"])
            rows.append({"name": name, "value": v, "type": "calc"})
            calc[key] = v
    return rows


def quarter_start(period: str) -> str:
    """period（YYYY-MM）所在季度的第一个月"""
    q = (int(period[5:7]) - 1) // 3
    return f"{period[:4]}-{q * 3 + 1:02d}"


def income_statement(db: Session, period: str, mode: str = "month",
                     from_period: str = None, to_period: str = None):
    """利润表 / 利润表季报 / 区间利润表（剔除结转损益凭证，结转后仍显示真实成果）

    mode=month   当期=本月，本年累计=年初至今，quarter=本季累计
    mode=quarter 当期=本季（期初月至 period），本年累计=年初至今
    mode=range   当期=from_period..to_period 区间合计，本年累计=年初至 to_period
    """
    year = period[:4]
    q_from = quarter_start(period)
    if mode == "range" and from_period and to_period:
        cur_from, cur_to = from_period, to_period
    elif mode == "quarter":
        cur_from, cur_to = q_from, period
    else:
        cur_from, cur_to = period, period
    # 本年累计恒从年初起算（季报的第二、三、四季度同样要从年初累计，
    # 不能从本季首月起算，否则“本年累计”等于“本季”）
    from_p = f"{year}-01"
    cur_rows = _build_income_rows(pl_components(db, cur_from, cur_to,
                                                exclude_kind="profit"))
    ytd_rows = _build_income_rows(pl_components(db, from_p, to_period or period,
                                                exclude_kind="profit"))
    # “本季/区间金额”列：区间=区间合计、季报=本季合计、月报=本季累计
    if mode in ("range", "quarter"):
        seq_rows = cur_rows
    else:
        seq_rows = _build_income_rows(pl_components(db, q_from, period,
                                                    exclude_kind="profit"))
    rows = [{
        "name": c["name"],
        "current": c["value"], "ytd": y["value"], "quarter": s["value"],
        "type": c["type"],
    } for c, y, s in zip(cur_rows, ytd_rows, seq_rows)]
    return {"rows": rows, "period": period, "mode": mode,
            "from_period": cur_from, "to_period": cur_to,
            "net_profit_ytd": ytd_rows[-1]["value"]}


# 资产负债表行定义
BS_ROWS = [
    ("line", "货币资金", "asset_cur", ["1001", "1002", "1012"]),
    ("line", "应收票据", "asset_cur", ["1121"]),
    ("line", "应收账款", "asset_cur", ["1122"]),
    ("line", "预付账款", "asset_cur", ["1123"]),
    ("line", "应收股利", "asset_cur", ["1131"]),
    ("line", "应收利息", "asset_cur", ["1132"]),
    ("line", "其他应收款", "asset_cur", ["1221"]),
    ("line", "存货", "asset_cur", ["1401", "1402", "1403", "1404", "1405", "1406", "1407", "1408", "1411"]),
    ("line", "短期投资", "asset_cur", ["1101"]),
    ("line", "其他流动资产", "asset_cur", ["1901"]),
    ("sub", "流动资产合计", "asset_cur"),
    ("line", "长期债券投资", "asset_ncur", ["1501"]),
    ("line", "长期股权投资", "asset_ncur", ["1511"]),
    ("line", "固定资产净额", "asset_ncur", ["1601", "1602"]),
    ("line", "在建工程", "asset_ncur", ["1604"]),
    ("line", "工程物资", "asset_ncur", ["1605"]),
    ("line", "固定资产清理", "asset_ncur", ["1606"]),
    ("line", "无形资产", "asset_ncur", ["1701", "1702"]),
    ("line", "长期待摊费用", "asset_ncur", ["1801"]),
    ("sub", "非流动资产合计", "asset_ncur"),
    ("total", "资产总计", "asset_total"),
    ("line", "短期借款", "liab_cur", ["2001"]),
    ("line", "应付票据", "liab_cur", ["2201"]),
    ("line", "应付账款", "liab_cur", ["2202"]),
    ("line", "预收账款", "liab_cur", ["2203"]),
    ("line", "应付职工薪酬", "liab_cur", ["2211"]),
    ("line", "应交税费", "liab_cur", ["2221"]),
    ("line", "应付利息", "liab_cur", ["2231"]),
    ("line", "应付股利", "liab_cur", ["2232"]),
    ("line", "其他应付款", "liab_cur", ["2241"]),
    ("sub", "流动负债合计", "liab_cur"),
    ("line", "长期借款", "liab_ncur", ["2501"]),
    ("line", "长期应付款", "liab_ncur", ["2701"]),
    ("line", "递延收益", "liab_ncur", ["2401"]),
    ("sub", "非流动负债合计", "liab_ncur"),
    ("sub", "负债合计", "liab_total"),
    ("line", "实收资本", "equity", ["3001"]),
    ("line", "资本公积", "equity", ["3002"]),
    ("line", "盈余公积", "equity", ["3101"]),
    ("line", "未分配利润", "equity", ["__undistributed__"]),
    ("line", "其他权益", "equity", ["__other_equity__"]),
    ("sub", "所有者权益合计", "equity_total"),
    ("total", "负债和所有者权益总计", "le_total"),
]

BS_COVERED = set()
for _k, _n, _g, *_rest in BS_ROWS:
    if _k == "line":
        for _c in _rest[0]:
            if not _c.startswith("__"):
                BS_COVERED.add(_c)


def _line_value(db: Session, codes, to_period=None, from_period=None, beginning=False,
                extra: float = 0.0):
    if codes == ["__other_equity__"]:
        return r2(extra)
    if codes == ["__undistributed__"]:
        if beginning:
            return r2(undistributed_profit(db, before_period=f"{to_period[:4]}-01") + extra)
        return r2(undistributed_profit(db, to_period=to_period) + extra)
    total = r2(extra)
    for code in codes:
        if beginning:
            ids = account_ids_for(db, code, rollup=True)
            d, c = opening_sums(db, ids, f"{to_period[:4]}-01")
            total = r2(total + (d - c))
        elif from_period is not None:
            total = r2(total + _code_net(db, code, to_period=to_period, from_period=from_period))
        else:
            total = r2(total + _code_net(db, code, to_period=to_period))
    return total


def _bs_extras(db: Session, period: str, year: str):
    """报表行兕底金额：未被固定行覆盖的科目（用户自建科目/成本类）按类别归集，
    保证任意科目表下资产负债表恒等式依然成立。

    - 成本类（4xxx 生产成本/制造费用）→ 并入存货
    - 其他资产类 → 其他流动资产
    - 其他负债类 → 其他应付款
    - 其他权益类 → 其他权益
    返回 (期末 dict, 年初 dict)，key 为报表行名称。
    """
    covered = set()
    for kind, name, grp, *rest in BS_ROWS:
        if kind == "line":
            for code in rest[0]:
                if not code.startswith("__"):
                    covered.update(account_ids_for(db, code, rollup=True))
    covered.update(profit_account_ids(db))  # 3103/3104 + 结转配置的利润科目（已并入未分配利润）
    names = {"cost": "存货", "asset": "其他流动资产",
             "liability": "其他应付款", "equity": "其他权益"}
    end = {v: 0.0 for v in names.values()}
    beg = {v: 0.0 for v in names.values()}
    year_start = f"{year}-01"
    own = _accounts_with_own_data(db)
    for a in db.query(Account).all():
        # 末级科目 + 历史上被直接记账的非末级科目（只计自身发生额，不重复上卷）
        if not (a.is_leaf or a.id in own):
            continue
        if a.id in covered or a.category in ("income", "expense"):
            continue
        name = names.get(a.category)
        if not name:
            continue
        net_end = signed_balance(db, [a.id], to_period=period)
        d, c = opening_sums(db, [a.id], year_start)
        end[name] = r2(end[name] + net_end)
        beg[name] = r2(beg[name] + r2(d - c))
    return end, beg


def balance_sheet(db: Session, period: str):
    year = period[:4]
    extra_end, extra_beg = _bs_extras(db, period, year)
    rows = []
    vals_end, vals_beg = {}, {}
    for kind, name, grp, *rest in BS_ROWS:
        if kind == "line":
            codes = rest[0]
            neg = grp in ("liab_cur", "liab_ncur", "equity") \
                and codes != ["__undistributed__"]
            e = _line_value(db, codes, to_period=period, extra=extra_end.get(name, 0.0))
            b = _line_value(db, codes, to_period=f"{year}-01", beginning=True,
                            extra=extra_beg.get(name, 0.0))
            if neg:  # 负债/权益类以贷方为正列示
                e, b = r2(-e), r2(-b)
            vals_end[name], vals_beg[name] = e, b
            rows.append({"name": name, "ending": e, "beginning": b,
                         "group": grp, "type": "line"})
        elif kind == "sub":
            keys = {
                "流动资产合计": ["asset_cur"], "非流动资产合计": ["asset_ncur"],
                "流动负债合计": ["liab_cur"], "非流动负债合计": ["liab_ncur"],
                "所有者权益合计": ["equity"],
            }
            if name in keys:
                e = r2(sum(r["ending"] for r in rows
                           if r["type"] == "line" and r["group"] in keys[name]))
                b = r2(sum(r["beginning"] for r in rows
                           if r["type"] == "line" and r["group"] in keys[name]))
            else:  # 负债合计
                e = r2(vals_end["流动负债合计"] + vals_end["非流动负债合计"])
                b = r2(vals_beg["流动负债合计"] + vals_beg["非流动负债合计"])
            vals_end[name], vals_beg[name] = e, b
            rows.append({"name": name, "ending": e, "beginning": b,
                         "group": grp, "type": "sub"})
        else:
            if name == "资产总计":
                e = r2(vals_end["流动资产合计"] + vals_end["非流动资产合计"])
                b = r2(vals_beg["流动资产合计"] + vals_beg["非流动资产合计"])
            else:
                e = r2(vals_end["负债合计"] + vals_end["所有者权益合计"])
                b = r2(vals_beg["负债合计"] + vals_beg["所有者权益合计"])
            vals_end[name], vals_beg[name] = e, b
            rows.append({"name": name, "ending": e, "beginning": b,
                         "group": grp, "type": "total"})
    return {"rows": rows, "period": period,
            "balanced": abs(vals_end["资产总计"] - (vals_end["负债合计"] + vals_end["所有者权益合计"])) < 0.01,
            "asset_total": vals_end["资产总计"],
            "liability_equity_total": r2(vals_end["负债合计"] + vals_end["所有者权益合计"])}


# 现金流量表表样（与其它平台逐项可比）
# 每个小计区组：category / direction / 小计行名 / 折入未识别项目的“其他”行名 / 明细行
CASHFLOW_SECTIONS = [
    {"category": "operating", "direction": "in", "subtotal": "经营活动现金流入小计",
     "other": "收到其他与经营活动有关的现金", "items": [
        ("销售商品、提供劳务收到的现金", ["101"], "D"),
        ("收到的税费返还", ["102"], "D"),
        ("收到其他与经营活动有关的现金", ["103"], "D"),
    ]},
    {"category": "operating", "direction": "out", "subtotal": "经营活动现金流出小计",
     "other": "支付其他与经营活动有关的现金", "items": [
        ("购买商品、接受劳务支付的现金", ["201"], "C"),
        ("支付给职工以及为职工支付的现金", ["202"], "C"),
        ("支付的各项税费", ["203"], "C"),
        ("支付其他与经营活动有关的现金", ["204"], "C"),
    ]},
    {"category": "investing", "direction": "in", "subtotal": "投资活动现金流入小计",
     "other": "收到其他与投资活动有关的现金", "items": [
        ("收回投资收到的现金", ["301"], "D"),
        ("取得投资收益收到的现金", ["302"], "D"),
        ("处置固定资产、无形资产和其他非流动资产收回的现金净额", ["303"], "D"),
        ("处置子公司及其他营业单位收到的现金净额", ["304"], "D"),
        ("收到其他与投资活动有关的现金", ["305"], "D"),
    ]},
    {"category": "investing", "direction": "out", "subtotal": "投资活动现金流出小计",
     "other": "支付其他与投资活动有关的现金", "items": [
        ("购建固定资产、无形资产和其他非流动资产支付的现金", ["401"], "C"),
        ("投资支付的现金", ["402"], "C"),
        ("取得子公司及其他营业单位支付的现金净额", ["403"], "C"),
        ("支付其他与投资活动有关的现金", ["404"], "C"),
    ]},
    {"category": "financing", "direction": "in", "subtotal": "筹资活动现金流入小计",
     "other": "收到其他与筹资活动有关的现金", "items": [
        ("吸收投资收到的现金", ["501"], "D"),
        ("取得借款收到的现金", ["502"], "D"),
        ("收到其他与筹资活动有关的现金", ["503"], "D"),
    ]},
    {"category": "financing", "direction": "out", "subtotal": "筹资活动现金流出小计",
     "other": "支付其他与筹资活动有关的现金", "items": [
        ("偿还债务支付的现金", ["601"], "C"),
        ("分配股利、利润或偿付利息支付的现金", ["602", "604", "605"], "C"),
        ("支付其他与筹资活动有关的现金", ["603"], "C"),
    ]},
]

CASHFLOW_NET_NAMES = {
    "operating": "经营活动产生的现金流量净额",
    "investing": "投资活动产生的现金流量净额",
    "financing": "筹资活动产生的现金流量净额",
}

CASHFLOW_END_NAMES = {
    "net_inc": "现金及现金等价物净增加额",
    "begin": "加：期初现金及现金等价物余额",
    "end": "期末现金及现金等价物余额",
}

CASH_CODES = ["1001", "1002", "1012"]


def _cash_ids(db: Session) -> list:
    ids = []
    for c in CASH_CODES:
        ids.extend(account_ids_for(db, c, rollup=True))
    return ids


def cashflow_bucket(code: str, meta: dict, inflow: float, outflow: float) -> tuple:
    """现金流量项目归属：(类别, 流入/流出)；表样外项目按编码与毛额推断"""
    cat, dirn = meta.get(code, (None, None))
    if not cat:
        head = (code or "")[:1]
        cat = ("operating" if head in ("1", "2")
               else "investing" if head in ("3", "4") else "financing")
        dirn = "C" if outflow > inflow else "D"
    if dirn == "C":
        return cat, "out"
    return cat, "in"


def cashflow_row_of(code: str, meta: dict, inflow: float, outflow: float) -> str:
    """表样外的现金流量项目 → 折入同类别同方向的“其他”行（保证不漏项）"""
    cat, want = cashflow_bucket(code, meta, inflow, outflow)
    for sec in CASHFLOW_SECTIONS:
        if sec["category"] == cat and sec["direction"] == want:
            return sec["other"]
    return CASHFLOW_SECTIONS[0]["other"]


def _cashflow_code_of(db: Session, contra: list, acc_map: dict, side: str) -> str:
    """无法按对方科目确定项目时的方向兑底：收现 103（收到其他经营活动现金）、付现 204

    收付方向按分录所在借贷方向判断，不看金额正负：红字（负数）退回的付款仍属付款方
    向，只是金额为负，仍在“支付”类项目里冲减。
    """
    from .vouchers import find_cashflow_code
    for ce in contra:
        acc = acc_map.get(ce.account_id)
        if not acc:
            continue
        code = find_cashflow_code(db, acc)
        if code:
            return code
    return "204" if side == "C" else "103"


def _is_vat_account(acc) -> bool:
    """应交增值税类科目（价外税）：金额随同货物/服务的收付一起归类"""
    if acc is None or not (acc.code or "").startswith("2221"):
        return False
    name = acc.name or ""
    return "增值税" in name or acc.code in ("2221", "222101")


def _cashflow_portions(db: Session, contra: list, total: float, side: str,
                       acc_map: dict, code_cache: dict = None) -> list:
    """把一笔现金分录的金额按对方科目拆开：[(现金流量项目, 金额), ...]

    直接法的口径是「这笔现金收付对应哪个对方科目，就归哪个现金流量项目」。同一笔银行
    付款经常同时冲减多个性质不同的对方科目（例如单位社保 202 与个人社保代扣 204、
    社保与公积金、费用与代垫款），必须按各对方科目的金额比例拆分；整笔归到“金额最大
    的那个对方科目”会把不同项目串在一起（V28 修的就是这个）。

    - side="D"：现金借方（收现），由净贷方的对方科目提供；side="C" 反之；
    - 金额可为负（红字冲销/退回），按符号分组分摊，保证拆出的份额与现金金额同号、
      合计恰好等于该笔现金金额（尾数落在最后一个对方科目上）；
    - 应交增值税是价外税，随销售的「销售商品收到的现金」/采购的「购买商品支付的现金」
      按含税额列示，不单列为“支付的税费”（只有单独缴税时才归 203）；
    - 对方科目没有对照项目时按方向兑底（103/204），保证不漏项。
    """
    from .vouchers import find_cashflow_code
    sign = 1.0 if total > 0 else -1.0
    pool = []
    for e in contra:
        net = r2((e.credit or 0) - (e.debit or 0))          # 对方科目净贷方
        supply = net if side == "D" else r2(-net)           # 该科目能为现金借方/贷方提供多少
        if r2(supply * sign) > 0:
            pool.append((e, supply))

    def _code(e):
        acc = acc_map.get(e.account_id)
        if acc is None:
            return None
        if code_cache is not None and acc.id in code_cache:
            return code_cache[acc.id]
        code = find_cashflow_code(db, acc)
        if code_cache is not None:
            code_cache[acc.id] = code
        return code

    if len(pool) > 1:
        vat_ids = {id(e) for e, _s in pool if _is_vat_account(acc_map.get(e.account_id))}
        if vat_ids and any((_code(e) or "") in ("101", "201")
                           for e, _s in pool if id(e) not in vat_ids):
            pool = [(e, s) for e, s in pool if id(e) not in vat_ids]

    pool.sort(key=lambda t: (-abs(t[1]), (acc_map.get(t[0].account_id).code
                                          if acc_map.get(t[0].account_id) else "")))
    base = r2(sum(s for _e, s in pool))
    if not pool or base == 0:
        return [(_cashflow_code_of(db, contra, acc_map, side), r2(total))]
    out, used = [], 0.0
    for i, (e, supply) in enumerate(pool):
        part = r2(total - used) if i == len(pool) - 1 else r2(total * supply / base)
        used = r2(used + part)
        code = _code(e)
        out.append((code or ("204" if side == "C" else "103"), part))
    return out


def cashflow_amounts(db: Session, from_period: str, to_period: str):
    """按现金流量项目汇总现金及现金等价物发生额：{项目编码: (流入, 流出)}

    - 只统计现金类科目（1001/1002/1012 及下级）上的分录；整张凭证都是现金科目的
      内部划转（提现/存现/转户）不产生现金流量，直接跳过（否则流入流出虚增）。
    - 一笔现金分录的金额始终按对方科目拆分后归类（见 _cashflow_portions），不再按
      「凭证上金额最大的那个对方科目」整笔归类：这样一张凭证里混合了工资/社保/公积金/
      代扣个税等多个项目时，各项目金额才是对的。
    - 无法确定对方科目项目时按方向兑底，保证每笔现金流动都被归类、不遗漏
      （否则表内合计对不上账面现金）。
    """
    cash_ids = _cash_ids(db)
    if not cash_ids:
        return {}
    cash_set = set(cash_ids)
    entries = db.query(VoucherEntry, Voucher).join(
        Voucher, Voucher.id == VoucherEntry.voucher_id
    ).filter(
        VoucherEntry.account_id.in_(cash_ids), Voucher.status == "posted",
        Voucher.period >= from_period, Voucher.period <= to_period,
    ).all()
    if not entries:
        return {}
    vids = {v.id for _e, v in entries}
    by_voucher = {}
    for e in db.query(VoucherEntry).filter(VoucherEntry.voucher_id.in_(vids)).all():
        by_voucher.setdefault(e.voucher_id, []).append(e)
    acc_map = {a.id: a for a in db.query(Account).all()}
    code_cache = {}
    result = {}
    for es in by_voucher.values():
        cash_es = [e for e in es if e.account_id in cash_set]
        if not cash_es:
            continue
        contra = [e for e in es if e.account_id not in cash_set]
        if not contra:
            continue  # 现金内部划转，不产生现金流量
        for side in ("D", "C"):
            total = r2(sum((e.debit if side == "D" else e.credit) or 0 for e in cash_es))
            if total == 0:
                continue
            for code, part in _cashflow_portions(db, contra, total, side, acc_map, code_cache):
                inflow, outflow = result.get(code, (0.0, 0.0))
                if side == "D":
                    result[code] = (r2(inflow + part), outflow)
                else:
                    result[code] = (inflow, r2(outflow + part))
    return result


def cashflow_statement(db: Session, from_period: str, to_period: str):
    """现金流量表：每笔现金流动都被归类，合计恒等于账面现金变动

    - 小计/净额按带符号口径合计（负数即红字冲回），不做绝对值截断，
      故 经营+投资+筹资净额 = 现金及现金等价物净增加额 = 账面现金变动；
    - difference = 表内期末现金 − 账面现金，正常应为 0。
    """
    amounts = cashflow_amounts(db, from_period, to_period)
    meta = {c.code: (c.category, c.direction) for c in db.query(CashflowItem).all()}
    row_of = {}
    for sec in CASHFLOW_SECTIONS:
        for name, codes, _d in sec["items"]:
            for c in codes:
                row_of.setdefault(c, name)
    for code, (inflow, outflow) in amounts.items():
        if code not in row_of:
            row_of[code] = cashflow_row_of(code, meta, inflow, outflow)

    def code_net(code):
        inflow, outflow = amounts.get(code, (0.0, 0.0))
        return r2(inflow - outflow)  # 净流入为正

    rows, store, section_net = [], {}, {}
    for sec in CASHFLOW_SECTIONS:
        total = 0.0
        for name, _codes, row_dir in sec["items"]:
            net = r2(sum(code_net(c) for c, r in row_of.items() if r == name))
            v = net if row_dir == "D" else r2(-net)  # 流出类项目：支付额为正
            rows.append({"name": name, "amount": v, "type": "line"})
            store[name] = v
            total = r2(total + v)
        rows.append({"name": sec["subtotal"], "amount": total, "type": "sub"})
        store[sec["subtotal"]] = total
        section_net[(sec["category"], sec["direction"])] = total
        if sec["direction"] == "out":
            v = r2(section_net[(sec["category"], "in")] - total)
            rows.append({"name": CASHFLOW_NET_NAMES[sec["category"]], "amount": v,
                         "type": "calc"})
            store[CASHFLOW_NET_NAMES[sec["category"]]] = v

    net_inc = r2(sum(store[CASHFLOW_NET_NAMES[c]] for c in ("operating", "investing", "financing")))
    rows.append({"name": CASHFLOW_END_NAMES["net_inc"], "amount": net_inc, "type": "calc"})
    cash_ids = _cash_ids(db)
    d, c = opening_sums(db, cash_ids, from_period)
    begin = r2(d - c)
    rows.append({"name": CASHFLOW_END_NAMES["begin"], "amount": begin, "type": "calc"})
    end = r2(begin + net_inc)
    rows.append({"name": CASHFLOW_END_NAMES["end"], "amount": end, "type": "calc"})
    book_end = signed_balance(db, cash_ids, to_period=to_period)
    return {"rows": rows, "from_period": from_period, "to_period": to_period,
            "book_ending_cash": book_end, "difference": r2(end - book_end),
            "balanced": abs(end - book_end) < 0.01}


def voucher_summary(db: Session, from_period: str, to_period: str):
    from ..models import Voucher as V
    vouchers = db.query(V).filter(
        V.status != "voided", V.period >= from_period, V.period <= to_period,
    ).order_by(V.period, V.vtype).all()
    agg = {}
    for v in vouchers:
        agg.setdefault(v.vtype, {"vtype": v.vtype, "count": 0, "debit": 0.0, "credit": 0.0})
        agg[v.vtype]["count"] += 1
        for e in v.entries:
            agg[v.vtype]["debit"] = r2(agg[v.vtype]["debit"] + e.debit)
            agg[v.vtype]["credit"] = r2(agg[v.vtype]["credit"] + e.credit)
    rows = list(agg.values())
    for r in rows:
        r["debit"], r["credit"] = r2(r["debit"]), r2(r["credit"])
    total_d = r2(sum(r["debit"] for r in rows))
    total_c = r2(sum(r["credit"] for r in rows))
    return {"rows": rows, "total_debit": total_d, "total_credit": total_c,
            "count": sum(r["count"] for r in rows),
            "balanced": abs(total_d - total_c) < 0.005}
