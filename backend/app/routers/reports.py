"""财务报表 + 报表导出"""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from ..database import get_db
from ..services import ledger as L
from ..services import excel_io as X
from ..services import report_excel as RX

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/balance-sheet")
def balance_sheet(period: str = None, year: str = None, db: Session = Depends(get_db)):
    if year and not period:
        period = f"{year}-12"
    if not L.valid_period(period or ""):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    return L.balance_sheet(db, period)


@router.get("/income")
def income(period: str = None, mode: str = "month", year: str = None,
           from_period: str = None, to_period: str = None,
           db: Session = Depends(get_db)):
    """mode=month 利润表；mode=quarter 利润表季报；mode=range 区间合计
    （也可用 year=YYYY 或 from_period/to_period 指定区间）"""
    if year and not period:
        period = f"{year}-12"
        from_period, to_period = f"{year}-01", f"{year}-12"
        mode = "range"
    elif from_period and to_period and not period:
        period = to_period
        mode = "range"
    if not L.valid_period(period or ""):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    return L.income_statement(db, period, mode, from_period=from_period,
                              to_period=to_period)


@router.get("/cashflow")
def cashflow(from_period: str = None, to_period: str = None, year: str = None,
             period: str = None, db: Session = Depends(get_db)):
    if year and not from_period:
        from_period, to_period = f"{year}-01", f"{year}-12"
    if period and not from_period:
        from_period, to_period = f"{period[:4]}-01", period
    if not (L.valid_period(from_period or "") and L.valid_period(to_period or "")):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    return L.cashflow_statement(db, from_period, to_period)


# ---- 标准表样（屏幕与导出共用 report_excel 的同一套口径） ----

def _period_of(period: str = None, year: str = None, default_month: str = "12") -> str:
    """统一取期间：period 优先，其次 year-12"""
    p = period or (f"{year}-{default_month}" if year else None)
    if not L.valid_period(p or ""):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    return p


@router.get("/income-quarter")
def income_quarter(period: str = None, year: str = None, db: Session = Depends(get_db)):
    """利润表季报 7 栏：项目 | 行次 | 本年累计 | 第一季度..第四季度

    所选月份所在季度为第 n 季度，n+1 及以后的季度列留空。"""
    return RX.income_quarter_table(db, _period_of(period, year))


@router.get("/cashflow-table")
def cashflow_table(period: str = None, from_period: str = None, to_period: str = None,
                   year: str = None, db: Session = Depends(get_db)):
    """现金流量表 4 栏：项目 | 行次 | 本月金额 | 本年累计金额

    按月：本月金额 = 当月；按区间：第 3 栏为区间金额；按年度：第 3 栏为本年金额。"""
    if year and not from_period:
        from_period, to_period = f"{year}-01", f"{year}-12"
    if period and not from_period:
        from_period, to_period = period, period
    if not (L.valid_period(from_period or "") and L.valid_period(to_period or "")):
        raise HTTPException(400, "期间格式应为 YYYY-MM")
    label = None
    if from_period != to_period and from_period[5:] == "01" and to_period[5:] == "12":
        label = "本年金额"
    return RX.cashflow_month_table(db, from_period, to_period, label=label)


@router.get("/cashflow-quarter")
def cashflow_quarter(period: str = None, year: str = None, db: Session = Depends(get_db)):
    """现金流量表季报 7 栏：项目 | 行次 | 本年累计 | 第一季度..第四季度

    所选月份所在季度为第 n 季度，n+1 及以后的季度列留空。"""
    return RX.cashflow_quarter_table(db, _period_of(period, year))


def _stream(buf, filename):
    return StreamingResponse(
        buf,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@router.get("/export/{kind}")
def export_report(kind: str, period: str = None, from_period: str = None,
                  to_period: str = None, mode: str = "month", year: str = None,
                  db: Session = Depends(get_db)):
    if year and not period:
        period = f"{year}-12"
    period = period or to_period
    if kind == "balance-sheet":
        if not L.valid_period(period):
            raise HTTPException(400, "期间格式应为 YYYY-MM")
        return _stream(RX.export_balance_sheet_twocol(db, period),
                       f"balance_sheet_{period}.xlsx")
    if kind == "income":
        if not L.valid_period(period):
            raise HTTPException(400, "期间格式应为 YYYY-MM")
        # 标准表样：项目 | 行次 | 本年累计 + 四个季度列（月报/季报导出同一表样）
        return _stream(RX.export_income_standard(db, period),
                       f"income_{period}.xlsx")
    if kind == "income-quarter":
        p = _period_of(period, year)
        return _stream(RX.export_income_standard(db, p), f"income_quarter_{p}.xlsx")
    if kind == "cashflow":
        if year and not from_period:
            from_period, to_period = f"{year}-01", f"{year}-12"
        if period and not from_period:
            from_period, to_period = period, period
        if not (L.valid_period(from_period or "") and L.valid_period(to_period or "")):
            raise HTTPException(400, "期间格式应为 YYYY-MM")
        return _stream(RX.export_cashflow_standard(db, from_period, to_period),
                       f"cashflow_{from_period}_{to_period}.xlsx")
    if kind == "cashflow-quarter":
        p = _period_of(period, year)
        return _stream(RX.export_cashflow_quarter(db, p), f"cashflow_quarter_{p}.xlsx")
    if kind == "voucher-summary":
        fp = from_period or f"{period[:4]}-01"
        tp = to_period or period
        data = L.voucher_summary(db, fp, tp)
        headers = ["凭证类型", "凭证张数", "借方合计", "贷方合计"]
        rows = [[r["vtype"], r["count"], r["debit"], r["credit"]] for r in data["rows"]]
        rows.append(["合计", data["count"], data["total_debit"], data["total_credit"]])
        return _stream(X.export_table("凭证汇总表", headers, rows, [2, 3]),
                       f"voucher_summary_{fp}_{tp}.xlsx")
    raise HTTPException(404, f"未知报表类型：{kind}")
