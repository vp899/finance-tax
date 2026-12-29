"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet, apiPost, apiDel, curPeriod, defaultRange, downloadUrl, fmtMoney,
  fmtPrice, fmtQty, rangeFromTo, rangeQuery,
} from "@/lib/api";
import { Alert, Badge, Empty, Modal, PeriodRange, Tabs, Amt } from "@/components/ui";
import VoucherEditor from "@/components/VoucherEditor";

const STATUS = {
  posted: { label: "已记账", color: "green" },
  draft: { label: "草稿", color: "amber" },
  voided: { label: "已作废", color: "red" },
};

export default function VouchersPage() {
  const [tab, setTab] = useState("list");
  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-bold text-slate-900">凭证管理</h1>
      <Tabs
        tabs={[
          { key: "list", label: "凭证列表" },
          { key: "summary", label: "凭证汇总表" },
        ]}
        active={tab}
        onChange={setTab}
      />
      {tab === "list" ? <VoucherList /> : <VoucherSummary />}
    </div>
  );
}

function VoucherSummary() {
  const [range, setRange] = useState(defaultRange());
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    setError("");
    const { fp, tp } = rangeFromTo(range);
    apiGet(`/api/vouchers/summary?from_period=${fp}&to_period=${tp}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [range]);

  useEffect(load, [load]);
  const { fp, tp } = rangeFromTo(range);

  return (
    <div className="card">
      <div className="flex flex-wrap items-center gap-3 p-4 border-b border-slate-200">
        <PeriodRange value={range} onChange={setRange} />
        <button className="btn-ghost" onClick={load}>查询</button>
        <div className="flex-1" />
        <a className="btn-ghost" href={downloadUrl(`/api/reports/export/voucher-summary?from_period=${fp}&to_period=${tp}`)}>
          导出 Excel
        </a>
      </div>
      {error && <div className="p-4"><Alert onClose={() => setError("")}>{error}</Alert></div>}
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th className="th">凭证类型</th>
              <th className="th text-right">凭证张数</th>
              <th className="th text-right">借方合计</th>
              <th className="th text-right">贷方合计</th>
            </tr>
          </thead>
          <tbody>
            {data?.rows?.map((r) => (
              <tr key={r.vtype}>
                <td className="td">{r.vtype}</td>
                <td className="td-num">{r.count}</td>
                <td className="td-num"><Amt v={r.debit} /></td>
                <td className="td-num"><Amt v={r.credit} /></td>
              </tr>
            ))}
            {data && (
              <tr className="bg-slate-50 font-semibold">
                <td className="td">合计</td>
                <td className="td-num">{data.count}</td>
                <td className="td-num"><Amt v={data.total_debit} /></td>
                <td className="td-num"><Amt v={data.total_credit} /></td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {data && !data.balanced && (
        <div className="p-4"><Alert>凭证汇总借贷不平衡，请检查凭证数据</Alert></div>
      )}
      {!data?.rows?.length && <Empty text="该期间暂无凭证" />}
    </div>
  );
}

function VoucherList() {
  const [range, setRange] = useState(defaultRange());
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [data, setData] = useState({ rows: [], total: 0 });
  const [error, setError] = useState("");
  const [info, setInfo] = useState("");
  const [editor, setEditor] = useState(null); // null | {} | voucher
  const [view, setView] = useState(null);

  const load = useCallback(() => {
    const params = new URLSearchParams({ page: String(page), size: "20" });
    if (range.mode === "month") params.set("period", range.month);
    else if (range.mode === "year") params.set("year", range.year);
    else {
      params.set("from_period", range.from);
      params.set("to_period", range.to);
    }
    if (status) params.set("status", status);
    if (q) params.set("q", q);
    apiGet(`/api/vouchers?${params}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [range, status, q, page]);

  useEffect(load, [load]);

  const voidVoucher = async (v) => {
    if (!confirm(`确认${v.status === "voided" ? "恢复" : "作废"}凭证 ${v.voucher_no}？`)) return;
    try {
      await apiPost(`/api/vouchers/${v.id}/void`);
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  const copyVoucher = async (v) => {
    try {
      await apiPost(`/api/vouchers/${v.id}/copy`);
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  /* 红字冲销：生成一张红字（负数）凭证冲减原凭证，原凭证保留不动 */
  const reverseVoucher = async (v, closeView = false) => {
    if (
      !confirm(
        `确认对凭证 ${v.voucher_no} 执行红字冲销？\n` +
          `将生成一张红字（负数）凭证冲减原凭证，原凭证保留不动。`
      )
    )
      return;
    setError("");
    setInfo("");
    try {
      const r = await apiPost(`/api/vouchers/${v.id}/reverse`);
      if (closeView) {
        // 详情弹窗内冲销：切到新生成的冲销凭证，便于核对
        const d = await apiGet(`/api/vouchers/${r.id}`);
        setView(d);
        setInfo(`已生成红字冲销凭证 ${r.voucher_no}`);
      } else {
        setInfo(`已生成红字冲销凭证 ${r.voucher_no}`);
      }
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  const deleteVoucher = async (v) => {
    if (!confirm(`确认删除凭证 ${v.voucher_no}？删除后不可恢复（建议优先使用【作废】保留痕迹）。`)) return;
    try {
      const r = await apiDel(`/api/vouchers/${v.id}`);
      if (r.carryover_records_removed) {
        setError("");
      }
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  /* 识别冲销：按摘要中的【冲销 2023-02-28 记-011号凭证】引用补上冲销关系 */
  const detectReversals = async () => {
    setError("");
    setInfo("");
    try {
      const r = await apiPost("/api/vouchers/detect-reversals");
      const unmatched = r.unmatched?.length || 0;
      if (r.marked) {
        setInfo(
          `已识别 ${r.marked} 张冲销凭证，原凭证标记为【已红冲】` +
            (unmatched ? `；另有 ${unmatched} 张未找到被冲销凭证` : "")
        );
      } else {
        setInfo(
          unmatched
            ? `未识别到新的冲销关系：${unmatched} 张冲销凭证未找到被冲销的原凭证（摘要引用的凭证号或日期对不上）`
            : "未识别到新的冲销凭证（摘要中没有【冲销 日期 记-011号凭证】式引用）"
        );
      }
      if (r.warnings?.length) {
        setError(r.warnings.map((w) => w.message || w).join("；"));
      }
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  /* 识别结转：按分录结构 + 摘要识别结转类凭证，纠正以前年度损益调整被误标为结转本期损益 */
  const detectCarryover = async () => {
    setError("");
    setInfo("");
    try {
      const r = await apiPost("/api/vouchers/detect-carryover");
      const marked = r.marked || 0;
      const corrected = r.corrected || 0;
      if (!marked && !corrected) {
        setInfo("未识别到新的结转凭证（利润表口径无需调整）");
      } else {
        setInfo(
          [
            marked ? `新识别结转凭证 ${marked} 张` : "",
            corrected
              ? `纠正 ${corrected} 张被误标为“结转本期损益”的以前年度损益调整凭证（利润表不再剔除）`
              : "",
          ]
            .filter(Boolean)
            .join("；")
        );
      }
      load();
    } catch (e) {
      setError(e.message);
    }
  };

  return (
    <div className="space-y-4">
      {error && <Alert onClose={() => setError("")}>{error}</Alert>}
      {info && <Alert type="success" onClose={() => setInfo("")}>{info}</Alert>}
      <div className="card">
        <div className="flex flex-wrap items-center gap-3 p-4 border-b border-slate-200">
          <PeriodRange value={range} onChange={(v) => { setRange(v); setPage(1); }} />
          <select
            className="input w-36"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setPage(1);
            }}
          >
            <option value="">全部状态</option>
            <option value="posted">已记账</option>
            <option value="draft">草稿</option>
            <option value="voided">已作废</option>
          </select>
          <input
            className="input w-56"
            placeholder="搜索凭证号 / 摘要 / 备注"
            value={q}
            onChange={(e) => {
              setQ(e.target.value);
              setPage(1);
            }}
          />
          <button className="btn-ghost" onClick={load}>查询</button>
          <div className="flex-1" />
          <button
            className="btn-ghost"
            onClick={detectReversals}
            title="按摘要中的【冲销 2023-02-28 记-011号凭证】引用识别冲销关系，原凭证标记【已红冲】"
          >
            识别冲销
          </button>
          <button
            className="btn-ghost"
            onClick={detectCarryover}
            title="按分录结构/摘要识别结转类凭证；以前年度损益调整（不计入本期损益）不会被剔除出利润表"
          >
            识别结转
          </button>
          <a
            className="btn-ghost"
            href={downloadUrl(`/api/data/export/vouchers?from_period=${rangeFromTo(range).fp}&to_period=${rangeFromTo(range).tp}`)}
          >
            导出 Excel
          </a>
          <button className="btn-primary" onClick={() => setEditor({})}>＋ 新增凭证</button>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full">
            <thead>
              <tr>
                <th className="th">凭证号</th>
                <th className="th">日期</th>
                <th className="th">摘要</th>
                <th className="th text-right">借方合计</th>
                <th className="th text-right">贷方合计</th>
                <th className="th">状态</th>
                <th className="th">来源</th>
                <th className="th text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {data.rows.map((v) => (
                <tr key={v.id} className={`hover:bg-slate-50 ${v.status === "voided" ? "opacity-50" : ""}`}>
                  <td className="td">
                    <button
                      className="text-brand-600 hover:underline font-medium"
                      onClick={() => apiGet(`/api/vouchers/${v.id}`).then(setView)}
                    >
                      {v.voucher_no}
                    </button>
                  </td>
                  <td className="td">{v.date}</td>
                  <td className="td max-w-xs truncate">{v.first_summary || v.remark || "—"}</td>
                  <td className="td-num"><Amt v={v.total_debit} /></td>
                  <td className="td-num"><Amt v={v.total_credit} /></td>
                  <td className="td">
                    <div className="flex flex-wrap items-center gap-1">
                      <Badge color={STATUS[v.status]?.color}>{STATUS[v.status]?.label}</Badge>
                      {v.is_reversed && (
                        <span title={v.reversed_by_no ? `已被 ${v.reversed_by_no} 红字冲销` : "已红字冲销"}>
                          <Badge color="amber">已红冲</Badge>
                        </span>
                      )}
                      {v.reverse_of_id && (
                        <span title={v.reverse_of_no ? `冲销的是 ${v.reverse_of_no}` : "红字冲销凭证"}>
                          <Badge color="blue">红冲凭证</Badge>
                        </span>
                      )}
                    </div>
                  </td>
                  <td className="td text-xs text-slate-400">
                    {v.source === "carryover" ? "结转生成" : v.source === "import" ? "Excel 导入" : "手工录入"}
                  </td>
                  <td className="td text-right whitespace-nowrap">
                    <button className="text-brand-600 text-xs hover:underline mr-2"
                      onClick={() => apiGet(`/api/vouchers/${v.id}`).then((d) => setEditor(d))}>
                      查看/编辑
                    </button>
                    <button className="text-slate-500 text-xs hover:underline mr-2"
                      onClick={() => copyVoucher(v)}>
                      复制
                    </button>
                    <button
                      className={`text-xs hover:underline mr-2 ${
                        v.status === "posted" && !v.is_reversed
                          ? "text-amber-600"
                          : "text-slate-300 cursor-not-allowed"
                      }`}
                      disabled={v.status !== "posted" || v.is_reversed}
                      title={
                        v.is_reversed
                          ? `已被 ${v.reversed_by_no || "冲销凭证"} 红字冲销`
                          : v.status !== "posted"
                          ? "仅已记账凭证可红字冲销"
                          : "生成红字（负数）凭证冲减本凭证，原凭证保留"
                      }
                      onClick={() => reverseVoucher(v)}
                    >
                      红字冲销
                    </button>
                    <button
                      className={`text-xs hover:underline ${v.status === "voided" ? "text-emerald-600" : "text-rose-600"}`}
                      onClick={() => voidVoucher(v)}
                    >
                      {v.status === "voided" ? "恢复" : "作废"}
                    </button>
                    <button
                      className="text-rose-600 text-xs hover:underline ml-2"
                      onClick={() => deleteVoucher(v)}
                    >
                      删除
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {!data.rows.length && <Empty text="该条件下暂无凭证，点击右上角【新增凭证】开始记账" />}
        </div>

        <div className="flex items-center justify-between px-4 py-3 text-sm text-slate-500">
          <span>共 {data.total} 张凭证</span>
          <div className="flex gap-2">
            <button className="btn-ghost btn-sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span className="px-2 py-1.5">第 {page} 页</span>
            <button
              className="btn-ghost btn-sm"
              disabled={page * 20 >= data.total}
              onClick={() => setPage(page + 1)}
            >
              下一页
            </button>
          </div>
        </div>
      </div>

      <Modal
        open={!!editor}
        wide
        title={editor?.id ? `凭证 ${editor.voucher_no}` : "新增凭证"}
        onClose={() => setEditor(null)}
      >
        {editor && (
          <VoucherEditor
            voucher={editor.id ? editor : null}
            onCancel={() => setEditor(null)}
            onSaved={() => {
              setEditor(null);
              load();
            }}
          />
        )}
      </Modal>

      <Modal open={!!view} wide title={view ? `凭证 ${view.voucher_no}` : ""} onClose={() => setView(null)}>
        {view && (
          <div className="space-y-3">
            <div className="flex flex-wrap gap-6 text-sm text-slate-600">
              <span>日期：{view.date}</span>
              <span>类型：{view.vtype}</span>
              <span>
                状态：<Badge color={STATUS[view.status]?.color}>{STATUS[view.status]?.label}</Badge>
              </span>
              {view.remark && <span>备注：{view.remark}</span>}
            </div>
            {(view.reverse_of || view.reversed_by?.length > 0) && (
              <div className="rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800 space-y-1">
                {view.reverse_of && (
                  <div>
                    本凭证为红字冲销凭证，冲销的是{" "}
                    <button
                      className="font-medium underline"
                      onClick={() => apiGet(`/api/vouchers/${view.reverse_of.id}`).then(setView)}
                    >
                      {view.reverse_of.voucher_no}
                    </button>
                    （{view.reverse_of.date}）
                  </div>
                )}
                {view.reversed_by?.length > 0 && (
                  <div>
                    已被红字冲销：
                    {view.reversed_by.map((r) => (
                      <button
                        key={r.id}
                        className={`ml-1 underline ${r.status === "voided" ? "text-slate-400" : "font-medium"}`}
                        onClick={() => apiGet(`/api/vouchers/${r.id}`).then(setView)}
                      >
                        {r.voucher_no}
                        {r.status === "voided" ? "（已作废）" : ""}
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}
            <table className="w-full">
              <thead>
                <tr>
                  <th className="th">摘要</th>
                  <th className="th">科目</th>
                  <th className="th text-right">借方</th>
                  <th className="th text-right">贷方</th>
                  <th className="th text-right">数量</th>
                  <th className="th text-right">单价</th>
                </tr>
              </thead>
              <tbody>
                {view.entries.map((e) => (
                  <tr key={e.id}>
                    <td className="td">{e.summary}</td>
                    <td className="td">
                      <span className="font-mono text-xs text-slate-400 mr-2">{e.account_code}</span>
                      {e.account_name}
                    </td>
                    <td className="td-num">{e.debit ? <Amt v={e.debit} /> : ""}</td>
                    <td className="td-num">{e.credit ? <Amt v={e.credit} /> : ""}</td>
                    <td className="td-num text-xs">
                      {e.quantity ? fmtQty(e.quantity) : ""}{e.quantity && e.unit ? ` ${e.unit}` : ""}
                    </td>
                    <td className="td-num text-xs">
                      {e.quantity ? fmtPrice((e.debit || e.credit) / e.quantity) : ""}
                    </td>
                  </tr>
                ))}
                <tr className="bg-slate-50 font-semibold">
                  <td className="td" colSpan={2}>合计</td>
                  <td className="td-num"><Amt v={view.total_debit} /></td>
                  <td className="td-num"><Amt v={view.total_credit} /></td>
                  <td className="td"></td>
                  <td className="td"></td>
                </tr>
              </tbody>
            </table>
            <div className="flex items-center justify-between pt-1">
              <span className="text-xs text-slate-400">
                红字冲销会生成一张负数凭证冲减本凭证，本凭证保留原样
              </span>
              <div className="flex gap-2">
                <button className="btn-ghost" onClick={() => setView(null)}>关闭</button>
                <button
                  className="btn-primary"
                  disabled={view.status !== "posted" || view.is_reversed}
                  title={view.is_reversed ? "该凭证已被红字冲销" : ""}
                  onClick={() => reverseVoucher(view, true)}
                >
                  红字冲销
                </button>
              </div>
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
