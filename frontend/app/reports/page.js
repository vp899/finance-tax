"use client";

import { useCallback, useEffect, useState } from "react";
import {
  apiGet, curPeriod, defaultRange, downloadUrl, fmtMoney, rangeFromTo,
} from "@/lib/api";
import { Alert, Badge, Empty, Money, PeriodRange, Tabs } from "@/components/ui";

const TABS = [
  { key: "bs", label: "资产负债表" },
  { key: "is", label: "利润表" },
  { key: "isq", label: "利润表季报" },
  { key: "cf", label: "现金流量表" },
  { key: "cfq", label: "现金流量表季报" },
];

export default function ReportsPage() {
  const [tab, setTab] = useState("bs");
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h1 className="text-2xl font-bold text-slate-900">财务报表</h1>
        <div className="text-xs text-slate-400">单位：元 · 小企业会计准则</div>
      </div>
      <Tabs tabs={TABS} active={tab} onChange={setTab} />
      {tab === "bs" && <BalanceSheet />}
      {tab === "is" && <Income mode="month" title="利润表" />}
      {tab === "isq" && <QuarterReport kind="income" title="利润表季报" />}
      {tab === "cf" && <Cashflow />}
      {tab === "cfq" && <QuarterReport kind="cashflow" title="现金流量表季报" />}
    </div>
  );
}

function Bar({ children }) {
  return <div className="card flex flex-wrap items-center gap-3 p-4 border-b border-slate-200">{children}</div>;
}

function BalanceSheet() {
  const [range, setRange] = useState(defaultRange());
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const { fp, tp } = rangeFromTo(range);
  const load = useCallback(() => {
    setError("");
    const q = range.mode === "year" ? `year=${range.year}` : `period=${tp}`;
    apiGet(`/api/reports/balance-sheet?${q}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [range]);
  useEffect(load, [load]);

  return (
    <div className="card">
      <Bar>
        <PeriodRange value={range} onChange={setRange} />
        <button className="btn-ghost" onClick={load}>生成报表</button>
        {data && (
          <Badge color={data.balanced ? "green" : "red"}>
            {data.balanced ? "✓ 表内平衡" : "不平衡：资产 ≠ 负债+权益"}
          </Badge>
        )}
        <div className="flex-1" />
        <a className="btn-ghost" href={downloadUrl(`/api/reports/export/balance-sheet?period=${tp}`)}>
          导出 Excel
        </a>
      </Bar>
      {error && <div className="p-4"><Alert onClose={() => setError("")}>{error}</Alert></div>}
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th className="th">资产</th>
              <th className="th text-right">期末余额</th>
              <th className="th text-right">年初余额</th>
              <th className="th">负债和所有者权益</th>
              <th className="th text-right">期末余额</th>
              <th className="th text-right">年初余额</th>
            </tr>
          </thead>
          <tbody>
            <BSRows data={data} />
          </tbody>
        </table>
      </div>
    </div>
  );
}

function BSRows({ data }) {
  if (!data) return null;
  const left = data.rows.filter((r) => r.group?.startsWith("asset"));
  const right = data.rows.filter((r) => !r.group?.startsWith("asset"));
  const n = Math.max(left.length, right.length);
  const cell = (r, side) => {
    if (!r) return [<td key={side + "a"} className="td"></td>, <td key={side + "b"} className="td"></td>, <td key={side + "c"} className="td"></td>];
    const bold = r.type !== "line";
    return [
      <td key={side + "a"} className={`td ${bold ? "font-semibold bg-slate-50" : ""}`}>{r.name}</td>,
      <td key={side + "b"} className={`td-num ${bold ? "font-semibold bg-slate-50" : ""}`}>
        <Money v={r.ending} dim={!bold} />
      </td>,
      <td key={side + "c"} className={`td-num ${bold ? "font-semibold bg-slate-50" : ""}`}>
        <Money v={r.beginning} dim={!bold} />
      </td>,
    ];
  };
  const rows = [];
  for (let i = 0; i < n; i++) {
    rows.push(
      <tr key={i} className="hover:bg-brand-50/30">
        {cell(left[i], "l")}
        {cell(right[i], "r")}
      </tr>
    );
  }
  return rows;
}

function Income({ mode, title }) {
  const [range, setRange] = useState(defaultRange());
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const { fp, tp } = rangeFromTo(range);
  const effMode = range.mode === "month" ? mode : "range";
  const load = useCallback(() => {
    setError("");
    const q = range.mode === "month"
      ? `period=${range.month}&mode=${mode}`
      : range.mode === "year"
        ? `year=${range.year}`
        : `from_period=${range.from}&to_period=${range.to}`;
    apiGet(`/api/reports/income?${q}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [range, mode]);
  useEffect(load, [load]);

  return (
    <div className="card">
      <Bar>
        <PeriodRange value={range} onChange={setRange} />
        <button className="btn-ghost" onClick={load}>生成报表</button>
        <div className="flex-1" />
        <a className="btn-ghost" href={downloadUrl(`/api/reports/export/income?period=${tp}&mode=${effMode}`)}>
          导出 Excel
        </a>
      </Bar>
      {error && <div className="p-4"><Alert onClose={() => setError("")}>{error}</Alert></div>}
      <div className="overflow-x-auto">
        <table className="w-full">
          <thead>
            <tr>
              <th className="th">项目</th>
              <th className="th text-right">
                {effMode === "range" ? "区间金额" : mode === "quarter" ? "本季金额" : "本月金额"}
              </th>
              <th className="th text-right">本年累计金额</th>
            </tr>
          </thead>
          <tbody>
            {data?.rows?.map((r) => (
              <tr key={r.name} className={r.type === "calc" ? "bg-slate-50 font-semibold" : "hover:bg-slate-50"}>
                <td className="td whitespace-pre">{r.name}</td>
                <td className="td-num"><Money v={r.current} dim={r.type !== "calc"} /></td>
                <td className="td-num"><Money v={r.ytd} dim={r.type !== "calc"} /></td>
              </tr>
            ))}
          </tbody>
        </table>
        {!data?.rows?.length && <Empty />}
      </div>
    </div>
  );
}

/* 标准表样表格：项目 | 行次 | 金额栏（空季度显示“—”） */
function StdTable({ data }) {
  if (!data) return null;
  if (!data.rows?.length) return <Empty />;
  return (
    <div className="overflow-x-auto">
      <table className="w-full">
        <thead>
          <tr>
            <th className="th">项目</th>
            <th className="th w-16 text-center">行次</th>
            {data.columns.slice(2).map((h) => (
              <th key={h} className="th text-right">{h}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {data.rows.map((r) => (
            <tr
              key={`${r.line_no}-${r.name}`}
              className={`${r.type === "head" || r.type === "calc" ? "bg-slate-50" : ""} hover:bg-slate-50`}
            >
              <td className={`td whitespace-pre ${r.bold ? "font-semibold" : ""}`}>{r.name}</td>
              <td className="td text-center text-slate-500">{r.line_no}</td>
              {r.cells.map((v, i) => (
                <td key={i} className={`td-num ${r.bold ? "font-semibold" : ""}`}>
                  {r.type === "head" ? "" : <Money v={v} dim={!r.bold} />}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/* 现金流量表：项目 | 行次 | 本月金额 | 本年累计金额 */
function Cashflow() {
  const [range, setRange] = useState(defaultRange());
  const [data, setData] = useState(null);
  const [error, setError] = useState("");

  const qs = useCallback(() => {
    if (range.mode === "year") return `year=${range.year}`;
    if (range.mode === "range") return `from_period=${range.from}&to_period=${range.to}`;
    return `period=${range.month}`;
  }, [range]);

  const load = useCallback(() => {
    setError("");
    apiGet(`/api/reports/cashflow-table?${qs()}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [qs]);
  useEffect(load, [load]);

  return (
    <div className="card">
      <Bar>
        <PeriodRange value={range} onChange={setRange} />
        <button className="btn-ghost" onClick={load}>生成报表</button>
        <span className="text-xs text-slate-400">
          {data ? `区间 ${data.from_period} 至 ${data.to_period}` : ""}
        </span>
        {data && (
          <Badge color={data.balanced ? "green" : "red"}>
            {data.balanced ? "✓ 与账面现金一致" : `期末差异 ${fmtMoney(data.difference ?? 0)}`}
          </Badge>
        )}
        <div className="flex-1" />
        <a className="btn-ghost" href={downloadUrl(`/api/reports/export/cashflow?${qs()}`)}>
          导出 Excel
        </a>
      </Bar>
      {error && <div className="p-4"><Alert onClose={() => setError("")}>{error}</Alert></div>}
      <StdTable data={data} />
    </div>
  );
}

/* 季报（利润表季报 / 现金流量表季报）：项目 | 行次 | 本年累计 | 第一季度..第四季度 */
function QuarterReport({ kind, title }) {
  const [range, setRange] = useState(defaultRange());
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const { tp } = rangeFromTo(range);
  // 本年累计到所选期间；季度列按该期间所在季度，n+1 季度起留空
  const period = range.mode === "month" ? range.month : tp;
  const base = kind === "income" ? "/api/reports/income-quarter" : "/api/reports/cashflow-quarter";

  const load = useCallback(() => {
    setError("");
    apiGet(`${base}?period=${period}`)
      .then(setData)
      .catch((e) => setError(e.message));
  }, [base, period]);
  useEffect(load, [load]);

  return (
    <div className="card">
      <Bar>
        <PeriodRange value={range} onChange={setRange} />
        <button className="btn-ghost" onClick={load}>生成报表</button>
        <span className="text-xs text-slate-400">
          {title} · 期间 {period}
          {data ? ` · 当前第 ${data.current_quarter} 季度，第 ${data.current_quarter + 1} 季度起留空` : ""}
        </span>
        <div className="flex-1" />
        <a className="btn-ghost" href={downloadUrl(`/api/reports/export/${base.split("/").pop()}?period=${period}`)}>
          导出 Excel
        </a>
      </Bar>
      {error && <div className="p-4"><Alert onClose={() => setError("")}>{error}</Alert></div>}
      <StdTable data={data} />
    </div>
  );
}
