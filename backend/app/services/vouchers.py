"""凭证服务：编号、校验、现金流量自动对照、红字冲销、冲销关系识别"""
import re
from datetime import datetime
from sqlalchemy.orm import Session
from ..models import (
    Account, Voucher, VoucherEntry, AccountCashflowMap, CashflowItem, Period,
)
from . import ledger as L

CASH_CODES = ("1001", "1002", "1012")


def now_str():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def is_period_closed(db: Session, period: str) -> bool:
    p = db.query(Period).filter(Period.period == period).first()
    return bool(p and p.status == "closed")


def ensure_period(db: Session, period: str):
    p = db.query(Period).filter(Period.period == period).first()
    if not p:
        p = Period(period=period, status="open")
        db.add(p)
        db.flush()
    return p


def next_voucher_no(db: Session, period: str, vtype: str) -> str:
    prefix = vtype or "记"
    key = f"{prefix}-{period.replace('-', '')}-"
    rows = db.query(Voucher.voucher_no).filter(
        Voucher.voucher_no.like(f"{key}%")).all()
    max_seq = 0
    for (no,) in rows:
        try:
            max_seq = max(max_seq, int(no[len(key):]))
        except ValueError:
            pass
    return f"{key}{max_seq + 1:03d}"


def is_cash_account(acc: Account) -> bool:
    return acc.code in CASH_CODES or (
        acc.code.startswith(("1001", "1002", "1012")) and acc.code[:4] in CASH_CODES
    )


def find_cashflow_code(db: Session, acc: Account) -> str:
    """按科目自身→上级逐级回退查现金流量对照（对照表/科目默认项目同口径）"""
    code = acc.code
    while code:
        a = account_map_by_code(db, code)
        if a:
            m = db.query(AccountCashflowMap).filter(
                AccountCashflowMap.account_id == a.id).first()
            if m:
                return m.cashflow_code
            if a.cashflow_code:
                return a.cashflow_code
        code = code[:-1]
    return None


def set_account_cashflow_map(db: Session, acc: Account, code: str):
    """科目默认现金流量项目 ↔ 科目现金流量对照表 双向同步（空=清除对照）"""
    m = db.query(AccountCashflowMap).filter(
        AccountCashflowMap.account_id == acc.id).first()
    if code:
        if not m:
            db.add(AccountCashflowMap(account_id=acc.id, cashflow_code=code))
        elif m.cashflow_code != code:
            m.cashflow_code = code
    elif m:
        db.delete(m)


def sync_account_cashflow_map(db: Session, fill_ids=None) -> int:
    """科目表变更后同步科目现金流量对照表：

    - 清理指向已删除科目的孤儿对照行（科目删除后对照表随之更新）；
    - 为指定的新科目按【默认对照表 → 上级科目对照/默认项目】自动补默认对照，
      使导入/新增科目后对照表随科目表对应更新（可后续在设置中修改）。
    只补缺失、不覆盖已有对照，也不会重建用户手工删除的对照。
    返回新建对照条数。
    """
    from ..seed import DEFAULT_CASHFLOW_MAP
    valid = {c.code for c in db.query(CashflowItem).all()}
    accounts = db.query(Account).all()
    alive = {a.id for a in accounts}
    existing = {}
    for m in db.query(AccountCashflowMap).all():
        if m.account_id not in alive:
            db.delete(m)  # 孤儿对照行（科目已删除）
        else:
            existing[m.account_id] = m
    added = 0
    if fill_ids:
        by_id = {a.id: a for a in accounts}
        for aid in fill_ids:
            a = by_id.get(aid)
            if not a or a.id in existing:
                continue
            # 与凭证自动对照同口径：先按上级科目对照回退，再查默认对照表
            code = find_cashflow_code(db, a) or DEFAULT_CASHFLOW_MAP.get(a.code)
            if not code or code not in valid:
                continue
            db.add(AccountCashflowMap(account_id=a.id, cashflow_code=code))
            existing[a.id] = True
            if not a.cashflow_code:
                a.cashflow_code = code
            added += 1
    return added


def account_map_by_code(db: Session, code: str):
    return db.query(Account).filter(Account.code == code).first()


def auto_cashflow(db: Session, entries_data: list, account_map: dict):
    """为现金科目的分录自动补现金流量项目（按金额最大的对方科目对照，仅作录入提示）

    注：报表口径不依赖这里的单值——现金流量表会把一笔现金分录按对方科目拆开分别
    归类（ledger.cashflow_amounts）；这里给出的项目是“主对方科目”的建议值，对方科目
    金额相同时按科目编码排序取定，避免同一张凭证早录晚录得到不同结果。
    """
    contra = []  # (amount, account)
    for e in entries_data:
        acc = account_map.get(e.get("account_id"))
        if acc and not is_cash_account(acc):
            amt = abs(L.r2(e.get("debit", 0)) - L.r2(e.get("credit", 0)))
            contra.append((amt, acc))
    contra.sort(key=lambda t: (-t[0], t[1].code))
    for e in entries_data:
        acc = account_map.get(e.get("account_id"))
        if acc and is_cash_account(acc) and not e.get("cashflow_code"):
            code = None
            for _amt, cacc in contra:
                code = find_cashflow_code(db, cacc)
                if code:
                    break
            # 收付方向按分录所在借贷方向判断（红字退回仍是付款，不能因为金额为负归到收现）
            e["cashflow_code"] = code or ("204" if L.r2(e.get("credit", 0)) != 0 else "103")
    return entries_data


def _decimal_places(value: float) -> int:
    s = f"{value:.10f}".rstrip("0")
    return len(s.split(".", 1)[1]) if "." in s else 0


def validate_entries(db: Session, entries_data: list, require_balance: bool = True,
                     allow_nonleaf: bool = False, allow_disabled: bool = False):
    """校验分录合法性，返回 (account_map, 错误列表)；require_balance=False 时允许借贷不平（草稿）

    allow_nonleaf：仅用于历史数据导入（如明细账导入），允许直接记到非末级科目，
    试算平衡与账簿对这类历史数据有兑底口径。
    allow_disabled：仅用于红字冲销，停用科目的历史凭证也要能被红字冲减掉。

    金额允许为负：红字（负数）金额原样保留（红字展示），如其它平台的负数利息收入；
    同一行借方与贷方不能同时有值。
    """
    errors = []
    if not entries_data:
        return {}, ["凭证至少需要一行分录"]
    qty_dp = int(L.get_setting(db, "decimal_qty", "2") or 2)
    rate_dp = int(L.get_setting(db, "decimal_rate", "6") or 6)
    ids = [e.get("account_id") for e in entries_data if e.get("account_id")]
    accounts = db.query(Account).filter(Account.id.in_(ids)).all() if ids else []
    amap = {a.id: a for a in accounts}
    total_d = total_c = 0.0
    for i, e in enumerate(entries_data, 1):
        acc = amap.get(e.get("account_id"))
        if not acc:
            errors.append(f"第{i}行：科目不存在")
            continue
        if not acc.is_leaf and not allow_nonleaf:
            errors.append(f"第{i}行：科目 {acc.code} {acc.name} 不是末级科目，不能记账")
        if acc.is_disabled and not allow_disabled:
            errors.append(f"第{i}行：科目 {acc.code} {acc.name} 已停用，不能记账")
        d_raw = float(e.get("debit", 0) or 0)
        c_raw = float(e.get("credit", 0) or 0)
        if abs(d_raw - round(d_raw, 2)) > 1e-9 or abs(c_raw - round(c_raw, 2)) > 1e-9:
            errors.append(f"第{i}行：金额最多两位小数")
        qty_raw = float(e.get("quantity", 0) or 0)
        if abs(qty_raw - round(qty_raw, qty_dp)) > 1e-9:
            errors.append(f"第{i}行：数量最多 {qty_dp} 位小数")
        rate_raw = float(e.get("exchange_rate", 1) or 1)
        if abs(rate_raw - round(rate_raw, rate_dp)) > 1e-9:
            errors.append(f"第{i}行：汇率最多 {rate_dp} 位小数")
        d = L.r2(d_raw)
        c = L.r2(c_raw)
        if d and c:
            errors.append(f"第{i}行：借方与贷方金额不能同时有值")
        if d == 0 and c == 0:
            errors.append(f"第{i}行：借贷方金额不能同时为零")
        if abs(d - L.r2(d)) > 1e-9 or abs(c - L.r2(c)) > 1e-9:
            errors.append(f"第{i}行：金额最多两位小数")
        total_d, total_c = L.r2(total_d + d), L.r2(total_c + c)
    if require_balance and abs(total_d - total_c) >= 0.005:
        errors.append(f"借贷不平衡：借方合计 {total_d:.2f}，贷方合计 {total_c:.2f}")
    return amap, errors


def build_entries(voucher: Voucher, entries_data: list, account_map: dict,
                  qty_dp: int = 2, rate_dp: int = 6):
    voucher.entries.clear()
    for i, e in enumerate(entries_data, 1):
        acc = account_map[e["account_id"]]
        voucher.entries.append(VoucherEntry(
            line_no=i,
            account_id=acc.id,
            summary=(e.get("summary") or "")[:200],
            debit=L.r2(e.get("debit", 0) or 0),
            credit=L.r2(e.get("credit", 0) or 0),
            currency=e.get("currency") or acc.currency or "CNY",
            exchange_rate=round(float(e.get("exchange_rate", 1) or 1), rate_dp),
            quantity=round(float(e.get("quantity", 0) or 0), qty_dp),
            unit=e.get("unit") or "",
            cashflow_code=e.get("cashflow_code") or None,
            spec=(e.get("spec") or "")[:100],
            price=L.r2(e.get("price", 0) or 0),
            orig_amount=L.r2(e.get("orig_amount", 0) or 0),
            aux_json=(e.get("aux_json") or "")[:2000],
        ))


def create_voucher(db: Session, *, date: str, vtype: str = "记", entries: list,
                   status: str = "posted", source: str = "manual",
                   carryover_kind: str = None, remark: str = "",
                   voucher_no: str = None, source_no: str = None,
                   attachment_count: int = 0, maker: str = "", reviewer: str = "",
                   require_balance: bool = True, allow_nonleaf: bool = False,
                   reverse_of_id: int = None,
                   allow_disabled: bool = False) -> Voucher:
    period = date[:7]
    if not L.valid_period(period):
        raise ValueError(f"日期无效：{date}")
    if is_period_closed(db, period):
        raise ValueError(f"会计期间 {period} 已结账，不能新增凭证")
    amap, errors = validate_entries(db, entries, require_balance=require_balance,
                                    allow_nonleaf=allow_nonleaf,
                                    allow_disabled=allow_disabled)
    if errors:
        raise ValueError("；".join(errors))
    entries = auto_cashflow(db, entries, amap)
    ensure_period(db, period)
    v = Voucher(
        voucher_no=voucher_no or next_voucher_no(db, period, vtype),
        source_no=(source_no or "")[:30],
        vtype=vtype or "记", date=date, period=period, status=status,
        source=source, carryover_kind=carryover_kind,
        attachment_count=int(attachment_count or 0),
        maker=(maker or "")[:50], reviewer=(reviewer or "")[:50],
        created_at=now_str(), posted_at=now_str() if status == "posted" else "",
        remark=remark[:200],
        reverse_of_id=reverse_of_id,
    )
    db.add(v)
    db.flush()
    build_entries(v, entries, amap,
                  qty_dp=int(L.get_setting(db, "decimal_qty", "2") or 2),
                  rate_dp=int(L.get_setting(db, "decimal_rate", "6") or 6))
    return v


# ---------------- 红字冲销（负数冲减，原凭证保留） ----------------

RED_SUMMARY_PREFIX = "冲销："


def _neg(x) -> float:
    """取负数（红字）；避免出现 -0.0，保证前端不显示“-0.00”"""
    v = L.r2(-(x or 0))
    return 0.0 if v == 0 else v


def _neg_qty(x, dp: int = 2) -> float:
    v = round(-(x or 0), dp)
    return 0.0 if v == 0 else v


def reversal_entries(db: Session, voucher: Voucher) -> list:
    """由原凭证生成红字冲销分录数据。

    规则（红字冲销的会计口径）：
    - 科目不变、借贷方向不变，金额取负（红字），因此原凭证 + 冲销凭证 = 净发生额为 0；
    - 摘要统一加“冲销：”前缀，便于账簿/序时账追溯；
    - 数量、外币金额同步取负；单价（与原数量配套）保持原值，金额=单价×数量仍为负；
    - 现金流量项目沿用原分录，现金流量表按带符号金额自动净额出表。
    """
    qty_dp = int(L.get_setting(db, "decimal_qty", "2") or 2)
    out = []
    for e in voucher.entries:
        d, c = L.r2(e.debit or 0), L.r2(e.credit or 0)
        if d == 0 and c == 0:
            continue  # 零金额行不参与冲销
        base = (e.summary or "").strip() or voucher.voucher_no
        if base.startswith(RED_SUMMARY_PREFIX):
            summary = base  # 已经是冲销摘要，避免“冲销：冲销：…”
        else:
            summary = f"{RED_SUMMARY_PREFIX}{base}"
        out.append({
            "account_id": e.account_id,
            "summary": summary[:200],
            "debit": _neg(d),
            "credit": _neg(c),
            "currency": e.currency or "CNY",
            "exchange_rate": e.exchange_rate or 1,
            "quantity": _neg_qty(e.quantity, qty_dp),
            "unit": e.unit or "",
            "cashflow_code": e.cashflow_code or "",
            "spec": e.spec or "",
            "price": L.r2(e.price or 0),
            "orig_amount": _neg(e.orig_amount or 0),
            "aux_json": e.aux_json or "",
        })
    return out


def active_reversal(db: Session, voucher_id: int):
    """该凭证当前有效的红字冲销凭证（已作废/删除的不算）"""
    return db.query(Voucher).filter(
        Voucher.reverse_of_id == voucher_id, Voucher.status != "voided"
    ).order_by(Voucher.id).first()


def reverse_voucher(db: Session, voucher: Voucher, date: str = None,
                    vtype: str = None) -> Voucher:
    """红字冲销：生成一张红字（负数）凭证冲减原凭证，原凭证保持原状便于追溯。

    date 可指定冲销凭证的日期（默认与原凭证同日，可放在当前未结账期间）。
    """
    if voucher.status == "voided":
        raise ValueError(f"凭证 {voucher.voucher_no} 已作废，无需红字冲销")
    if voucher.status != "posted":
        raise ValueError("只有已记账凭证才能红字冲销（草稿凭证直接修改或删除）")
    if is_period_closed(db, voucher.period):
        raise ValueError(f"会计期间 {voucher.period} 已结账，请先反结账再红字冲销")
    existing = active_reversal(db, voucher.id)
    if existing:
        raise ValueError(f"该凭证已由 {existing.voucher_no} 红字冲销，不能重复冲销")

    date = (date or voucher.date or "").strip()
    period = date[:7]
    if not L.valid_period(period):
        raise ValueError(f"日期无效：{date}")
    if is_period_closed(db, period):
        raise ValueError(f"会计期间 {period} 已结账，不能在该期间生成冲销凭证")

    entries = reversal_entries(db, voucher)
    if not entries:
        raise ValueError(f"凭证 {voucher.voucher_no} 没有可冲销的金额")

    nv = create_voucher(
        db, date=date, vtype=vtype or voucher.vtype, entries=entries,
        status="posted", source="manual",
        # 继承结转类型：利润表 / 所得税计提按 carryover_kind 剔除结转凭证，
        # 冲销结转凭证的分录必须同样被剔除，否则冲销后利润表会把结转金额再算一遍
        carryover_kind=voucher.carryover_kind,
        remark=f"红字冲销 {voucher.voucher_no}",
        reverse_of_id=voucher.id,
        # 历史导入凭证可能直接记在非末级科目上，冲销按其原样一对一生成；
        # 已停用科目的历史凭证同样要能被红字冲减掉
        allow_nonleaf=True, allow_disabled=True,
    )

    # 被冲销的是结转生成的凭证时，同步结转记录状态，避免“反结转”重复冲销
    from ..models import CarryoverRecord
    for rec in db.query(CarryoverRecord).filter(
            CarryoverRecord.voucher_id == voucher.id,
            CarryoverRecord.status == "active").all():
        rec.status = "reversed"
        note = (rec.note or "").strip()
        rec.note = (f"{note}（红字冲销 {nv.voucher_no}）" if note
                    else f"红字冲销 {nv.voucher_no}")[:200]
    return nv


# ---------------- 冲销关系识别（按摘要引用，导入数据补状态） ----------------

# 其它系统导出的冲销凭证没有结构化关联字段，只在摘要里写被冲销的凭证，例如：
#   【冲销 2023-02-28 记-011号凭证】 发放2023年1月工资
#   【红字冲销：2023-02-28 记-11 号凭证】…
#   【冲销 第011号凭证】…
# 下面两个正则只负责“解析引用”，是否真的建立关联由 sweep_reversals 解析目标凭证后决定。
_REF_DATE = (r"(?:(?P<year>\d{4})\s*[-/.年]\s*(?P<month>\d{1,2})\s*[-/.月]\s*"
             r"(?P<day>\d{1,2})\s*[日号]?\s*)?")

# 主形态：……冲销 [日期] 记-011号凭证
REVERSAL_REF_RE = re.compile(
    r"[【\[]?\s*(?:红字)?冲销(?:凭证)?\s*[：:]?\s*[【\[]?\s*" + _REF_DATE +
    r"(?P<no>[^\s，,。；;：:】\[\]（）()]{1,20}?)\s*(?:号\s*)?(?:记账)?凭证"
)

# 括号收尾形态：……【冲销 记-011】……（编号须含数字，避免误判普通文字）
REVERSAL_REF_BRACKET_RE = re.compile(
    r"【\s*(?:红字)?冲销(?:凭证)?\s*[：:]?\s*" + _REF_DATE +
    r"(?P<no>[^\s】]{0,10}\d{1,8})\s*】"
)


def parse_reversal_ref(summary: str):
    """从摘要中解析被冲销凭证的引用，返回 {"date": "YYYY-MM-DD"|None, "no": "记-011", "text": 原始片段}

    识别不到返回 None。本系统自己生成的“冲销：xxx”摘要没有凭证号，不会命中。
    """
    text = (summary or "").strip()
    if not text or "冲销" not in text:
        return None
    m = REVERSAL_REF_RE.search(text) or REVERSAL_REF_BRACKET_RE.search(text)
    if not m:
        return None
    no = (m.group("no") or "").strip(" 　:：-—")
    if not no:
        return None
    date = None
    if m.group("year"):
        try:
            y, mo, d = int(m.group("year")), int(m.group("month")), int(m.group("day"))
            date = f"{y:04d}-{mo:02d}-{d:02d}"
        except (TypeError, ValueError):
            date = None
    return {"date": date, "no": no, "text": m.group(0).strip()}


def _no_parts(no: str):
    """凭证号拆成（凭证字前缀, 序号），用于跨格式比对

    “记-011” →（记, 11）；“记-202302-011” →（记, 11）；“第011号” →（'', 11）；
    “011” →（'', 11）。前缀只在两边都有值时参与比对（兼容导入系统自造编号）。
    """
    t = (no or "").strip().replace("号", "").replace("凭证", "").replace("第", "")
    for ch in "—－–_ 　":
        t = t.replace(ch, "-")
    parts = [p for p in t.split("-") if p != ""]
    if not parts:
        return ("", None)
    tail = parts[-1]
    if tail.isdigit():
        seq, pre = int(tail), (parts[0] if len(parts) > 1 else "")
    else:
        m = re.search(r"(\d+)$", tail)
        if not m:
            return ("", None)
        seq = int(m.group(1))
        pre = tail[:m.start()] or (parts[0] if len(parts) > 1 else "")
    if pre.isdigit():
        pre = ""
    return (pre, seq)


def _no_matches(no_a: str, no_b: str) -> bool:
    """两个凭证号是否指向同一张凭证（序号一致，且前缀一致或有一方为空）"""
    pa = _no_parts(no_a)
    pb = _no_parts(no_b)
    if pa[1] is None or pb[1] is None:
        return False
    if pa[1] != pb[1]:
        return False
    return not pa[0] or not pb[0] or pa[0] == pb[0]


def _match_reversal_target(vouchers: list, ref: dict, source: Voucher):
    """按摘要引用找到被冲销的原凭证：同日期优先 → 同期次之；排除自身/已作废"""
    ref_no = ref.get("no") or ""
    ref_date = ref.get("date")
    best, best_score = None, 0
    for v in vouchers:
        if v.id == source.id or v.status == "voided":
            continue
        if not (_no_matches(v.source_no, ref_no) or _no_matches(v.voucher_no, ref_no)):
            continue
        score = 1  # 编号命中
        if ref_date:
            if v.date == ref_date:
                score += 3
            elif v.period == ref_date[:7]:
                score += 1
            else:
                continue  # 摘要写明了日期却对不上，不作为目标
        if (v.source_no or "").strip() == ref_no or (v.voucher_no or "").strip() == ref_no:
            score += 1  # 编号完全一致再加一分
        if score > best_score:
            best, best_score = v, score
    return best


def _same_side_positive(source_entries, target_entries) -> bool:
    """冲销凭证是否“同方向正数”（等于把原凭证又记一遍，净额不会归零）"""
    sides = set()
    for e in target_entries:
        if L.r2(e.debit or 0) > 0:
            sides.add((e.account_id, "D"))
        if L.r2(e.credit or 0) > 0:
            sides.add((e.account_id, "C"))
    for e in source_entries:
        if L.r2(e.debit or 0) > 0 and (e.account_id, "D") in sides:
            return True
        if L.r2(e.credit or 0) > 0 and (e.account_id, "C") in sides:
            return True
    return False


def sweep_reversals(db: Session) -> dict:
    """识别“冲销凭证”并按摘要引用回填 reverse_of_id（幂等，可反复执行）。

    导入其它系统的数据时，冲销凭证与原凭证只是两张普通凭证，凭证列表/详情看不出
    冲销关系。这里解析摘要中的引用（如“【冲销 2023-02-28 记-011号凭证】…”），
    把冲销凭证的 reverse_of_id 指向原凭证：原凭证显示“已红冲”，冲销凭证显示
    “红冲凭证”并可跳转，后续修改/重复冲销/作废的保护规则也随之生效。

    - 只处理 status=posted 且尚未挂接原凭证的凭证（已有关系不覆盖）；
    - 引用的原凭证必须存在于本账套（找不到只记录 unmatched，不猜测）；
    - 冲销结转凭证时继承其 carryover_kind，避免利润表把结转金额再算一遍；
    - 金额为“同方向正数”时给出 warnings（净额不会归零，需人工核对）。
    """
    vouchers = db.query(Voucher).order_by(Voucher.date, Voucher.id).all()
    marked, unmatched, warnings = 0, [], []
    for v in vouchers:
        if v.status != "posted" or v.reverse_of_id:
            continue
        ref = None
        for e in v.entries:
            ref = parse_reversal_ref(e.summary)
            if ref:
                break
        if not ref:
            continue
        target = _match_reversal_target(vouchers, ref, v)
        if not target:
            unmatched.append({
                "voucher_no": v.voucher_no, "source_no": v.source_no or "",
                "date": v.date, "ref": ref["text"], "ref_no": ref["no"],
            })
            continue
        v.reverse_of_id = target.id
        marked += 1
        if target.carryover_kind and not v.carryover_kind:
            v.carryover_kind = target.carryover_kind
        if _same_side_positive(v.entries, target.entries):
            warnings.append({
                "voucher_no": v.voucher_no, "date": v.date,
                "reverse_of": target.voucher_no,
                "message": (f"{v.voucher_no} 摘要声明冲销 {target.voucher_no}，"
                            "但金额为同方向正数（未按红字取负），"
                            "冲销后净额不会归零，请核对金额方向"),
            })
    db.flush()
    return {"marked": marked, "unmatched": unmatched, "warnings": warnings}
