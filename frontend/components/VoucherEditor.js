"use client";

import { useEffect, useRef, useState } from "react";
import { apiGet, fmtMoney, limitDecimals } from "@/lib/api";
import { Amt } from "@/components/ui";

/* 科目智能补全：支持编码、名称、拼音首字母（如 yhck → 银行存款） */
export function AccountCombobox({ value, onSelect, placeholder }) {
  const [text, setText] = useState(value ? `${value.code} ${value.name}` : "");
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const [loading, setLoading] = useState(false);
  const boxRef = useRef(null);
  const timer = useRef(null);
  const blurTimer = useRef(null);

  useEffect(() => {
    if (value) setText(`${value.code} ${value.name}`);
  }, [value]);

  useEffect(() => {
    const h = (e) => {
      if (boxRef.current && !boxRef.current.contains(e.target)) setOpen(false);
    };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);

  const search = (q) => {
    setLoading(true);
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      try {
        const r = await apiGet(`/api/vouchers/suggest?q=${encodeURIComponent(q)}`);
        setItems(r.accounts || []);
        setOpen(true);
        setHi(0);
      } catch (_) {
        setItems([]);
      } finally {
        setLoading(false);
      }
    }, 120);
  };

  const pick = (a) => {
    setText(`${a.code} ${a.name}`);
    setOpen(false);
    onSelect?.(a);
  };

  return (
    <div className="relative" ref={boxRef}>
      <input
        className="input"
        value={text}
        placeholder={placeholder || "输入编码/名称/拼音首字母"}
        onFocus={(e) => {
          clearTimeout(blurTimer.current);
          search(e.target.value.split(" ")[0] || "");
          e.target.select();
        }}
        onBlur={() => {
          blurTimer.current = setTimeout(() => setOpen(false), 150);
        }}
        onChange={(e) => {
          setText(e.target.value);
          search(e.target.value);
        }}
        onKeyDown={(e) => {
          if (!open) return;
          if (e.key === "ArrowDown") {
            e.preventDefault();
            setHi((h) => Math.min(h + 1, items.length - 1));
          } else if (e.key === "ArrowUp") {
            e.preventDefault();
            setHi((h) => Math.max(h - 1, 0));
          } else if (e.key === "Enter" && items[hi]) {
            e.preventDefault();
            pick(items[hi]);
          } else if (e.key === "Escape") {
            setOpen(false);
          }
        }}
      />
      {open && items.length > 0 && (
        <div className="absolute z-40 mt-1 w-full max-h-64 overflow-auto bg-white border border-slate-200 rounded-lg shadow-lg">
          {items.map((a, i) => (
            <div
              key={a.id}
              onMouseDown={(e) => {
                e.preventDefault();
                pick(a);
              }}
              onMouseEnter={() => setHi(i)}
              className={`px-3 py-2 text-sm cursor-pointer flex items-center justify-between gap-2
                ${i === hi ? "bg-brand-50 text-brand-700" : "hover:bg-slate-50"}`}
            >
              <div>
                <span className="font-mono text-xs text-slate-400 mr-2">{a.code}</span>
                {a.name}
                {!a.is_leaf && (
                  <span className="ml-2 text-xs text-amber-600">（非末级）</span>
                )}
              </div>
              <div className="text-xs text-slate-400 tabular-nums">
                余额 <Amt v={a.balance} />
              </div>
            </div>
          ))}
        </div>
      )}
      {open && loading && (
        <div className="absolute z-40 mt-1 w-full bg-white border border-slate-200 rounded-lg shadow-lg px-3 py-2 text-xs text-slate-400">
          搜索中…
        </div>
      )}
    </div>
  );
}

/* 摘要补全 */
function SummaryInput({ value, onChange }) {
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(false);
  const timer = useRef(null);

  const search = (q) => {
    clearTimeout(timer.current);
    timer.current = setTimeout(async () => {
      try {
        const r = await apiGet(`/api/vouchers/suggest?q=${encodeURIComponent(q)}`);
        setItems(r.summaries || []);
        setOpen(true);
      } catch (_) {}
    }, 150);
  };

  return (
    <div className="relative">
      <input
        className="input"
        value={value}
        placeholder="摘要"
        onFocus={(e) => search(e.target.value)}
        onBlur={() => setTimeout(() => setOpen(false), 150)}
        onChange={(e) => {
          onChange(e.target.value);
          search(e.target.value);
        }}
      />
      {open && items.length > 0 && (
        <div className="absolute z-40 mt-1 w-full max-h-48 overflow-auto bg-white border border-slate-200 rounded-lg shadow-lg">
          {items.map((s, i) => (
            <div
              key={i}
              onMouseDown={(e) => {
                e.preventDefault();
                onChange(s);
                setOpen(false);
              }}
              className="px-3 py-1.5 text-sm cursor-pointer hover:bg-slate-50 truncate"
            >
              {s}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

const emptyLine = () => ({
  key: Math.random().toString(36).slice(2),
  summary: "",
  account: null,
  debit: "",
  credit: "",
  quantity: "",
  unit: "",
  autoDebit: false,   // 借方金额由上一行贷方自动带出
  autoCredit: false,  // 贷方金额由上一行借方自动带出
});

/** 金额输入过滤：只留数字、小数点和开头负号（红字） */
const cleanAmt = (raw) =>
  String(raw).replace(/[^\d.-]/g, "").replace(/(?!^)-/g, "");

/* 凭证编辑器（新增/编辑） */
export default function VoucherEditor({ voucher, onSaved, onCancel }) {
  const [date, setDate] = useState(voucher?.date || new Date().toISOString().slice(0, 10));
  const [vtype, setVtype] = useState(voucher?.vtype || "记");
  const [remark, setRemark] = useState(voucher?.remark || "");
  const [attach, setAttach] = useState(voucher?.attachment_count || 0);
  const [lines, setLines] = useState(
    voucher?.entries?.length
      ? voucher.entries.map((e) => ({
          key: Math.random().toString(36).slice(2),
          summary: e.summary,
          account: { id: e.account_id, code: e.account_code, name: e.account_name },
          debit: e.debit ? String(e.debit) : "",
          credit: e.credit ? String(e.credit) : "",
          quantity: e.quantity ? String(e.quantity) : "",
          unit: e.unit || "",
        }))
      : [emptyLine(), emptyLine()]
  );
  const [types, setTypes] = useState([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    apiGet("/api/settings/voucher-types").then(setTypes).catch(() => {});
  }, []);

  const setLine = (key, patch) =>
    setLines((ls) => ls.map((l) => (l.key === key ? { ...l, ...patch } : l)));

  /* 复制上一条摘要：两条两条的凭证摘要通常相同，一键同上即可 */
  const copyPrevSummary = (idx) =>
    setLines((ls) =>
      ls.map((l, i) => (i === idx ? { ...l, summary: ls[idx - 1]?.summary ?? "" } : l))
    );

  /* 新增分录：摘要默认沿用上一条（两条一组录入的常态，可直接改） */
  const addLine = () =>
    setLines((ls) => {
      const last = ls[ls.length - 1];
      return [...ls, { ...emptyLine(), summary: last?.summary ?? "" }];
    });

  /* 金额录入：同一行借贷互斥；并把同额预填到下一行的另一个方向
     （录借方 → 下一行贷方；录贷方 → 下一行借方），省掉重复输入 */
  const applyAmount = (key, side, raw) => {
    const value = cleanAmt(raw);
    setLines((ls) => {
      const idx = ls.findIndex((x) => x.key === key);
      if (idx < 0) return ls;
      const prevVal = ls[idx][side];
      const other = side === "debit" ? "credit" : "debit";
      const autoFlag = side === "debit" ? "autoCredit" : "autoDebit";
      const ownFlag = side === "debit" ? "autoDebit" : "autoCredit";
      return ls.map((x, i) => {
        if (i === idx) {
          const next = { ...x, [side]: value, [ownFlag]: false };
          if (value) next[other] = "";
          return next;
        }
        if (i !== idx + 1) return x;
        // 下一行为空（借贷都未填）时自动带出同额
        if (value && !x.debit && !x.credit) {
          return { ...x, [other]: value, [autoFlag]: true };
        }
        // 上一行金额被清空/改空时，撤销之前自动带出的金额
        if (!value && x[autoFlag] && x[other] === prevVal) {
          return { ...x, [other]: "", [autoFlag]: false };
        }
        return x;
      });
    });
  };

  const totalD = lines.reduce((s, l) => s + (Number(l.debit) || 0), 0);
  const totalC = lines.reduce((s, l) => s + (Number(l.credit) || 0), 0);
  // 借贷相等即平衡；红字（负数）凭证同样适用（合计不为 0 即视为已录入）
  const balanced =
    Math.abs(totalD - totalC) < 0.005 && (Math.abs(totalD) > 0.005 || Math.abs(totalC) > 0.005);

  const save = async () => {
    setError("");
    const entries = lines
      .filter((l) => l.account && (Number(l.debit) || Number(l.credit)))
      .map((l) => ({
        account_id: l.account.id,
        summary: l.summary,
        debit: Number(l.debit) || 0,
        credit: Number(l.credit) || 0,
        quantity: Number(l.quantity) || 0,
        unit: l.unit,
      }));
    if (!entries.length) {
      setError("请至少录入一行有效分录（选择科目并填写金额）");
      return;
    }
    setSaving(true);
    try {
      const { apiPost, apiPut } = await import("@/lib/api");
      const body = {
        date,
        vtype,
        remark,
        attachment_count: Number(attach) || 0,
        entries,
      };
      const r = voucher?.id
        ? await apiPut(`/api/vouchers/${voucher.id}`, body)
        : await apiPost("/api/vouchers", body);
      onSaved?.(r);
    } catch (e) {
      setError(e.message);
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <div>
          <label className="label">凭证日期</label>
          <input type="date" className="input" value={date} onChange={(e) => setDate(e.target.value)} />
        </div>
        <div>
          <label className="label">凭证类型</label>
          <select className="input" value={vtype} onChange={(e) => setVtype(e.target.value)}>
            {(types.length ? types : [{ prefix: "记", name: "记账凭证" }]).map((t) => (
              <option key={t.prefix} value={t.prefix}>
                {t.name}（{t.prefix}）
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="label">附件数</label>
          <input
            type="number"
            className="input"
            value={attach}
            min={0}
            onChange={(e) => setAttach(e.target.value)}
          />
        </div>
        <div>
          <label className="label">备注</label>
          <input className="input" value={remark} onChange={(e) => setRemark(e.target.value)} />
        </div>
      </div>

      <div className="overflow-x-auto rounded-lg border border-slate-200">
        <table className="w-full">
          <thead>
            <tr>
              <th className="th w-8"></th>
              <th className="th w-48">摘要</th>
              <th className="th">会计科目</th>
              <th className="th w-32 text-right">借方金额</th>
              <th className="th w-32 text-right">贷方金额</th>
              <th className="th w-20">数量</th>
              <th className="th w-20">单位</th>
              <th className="th w-10"></th>
            </tr>
          </thead>
          <tbody>
            {lines.map((l, i) => (
              <tr key={l.key} className="hover:bg-slate-50/60">
                <td className="td text-slate-400 text-xs">{i + 1}</td>
                <td className="td p-1">
                  <div className="flex items-center gap-1">
                    <div className="min-w-0 flex-1">
                      <SummaryInput
                        value={l.summary}
                        onChange={(v) => setLine(l.key, { summary: v })}
                      />
                    </div>
                    <button
                      type="button"
                      title={i === 0 ? "第一行没有上一条摘要" : "复制上一条摘要"}
                      disabled={i === 0}
                      onClick={() => copyPrevSummary(i)}
                      className="shrink-0 rounded border border-slate-200 px-1.5 py-1 text-xs text-slate-500
                        hover:border-brand-300 hover:text-brand-600
                        disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:border-slate-200
                        disabled:hover:text-slate-500"
                    >
                      同上
                    </button>
                  </div>
                </td>
                <td className="td p-1">
                  <AccountCombobox
                    value={l.account}
                    onSelect={(a) => setLine(l.key, { account: a })}
                  />
                </td>
                <td className="td p-1">
                  <input
                    className="input text-right tabular-nums"
                    value={l.debit}
                    placeholder="0.00"
                    onFocus={(e) => e.target.select()}
                    onChange={(e) => applyAmount(l.key, "debit", e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && i === lines.length - 1) addLine();
                    }}
                  />
                </td>
                <td className="td p-1">
                  <input
                    className="input text-right tabular-nums"
                    value={l.credit}
                    placeholder="0.00"
                    onFocus={(e) => e.target.select()}
                    onChange={(e) => applyAmount(l.key, "credit", e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" && i === lines.length - 1) addLine();
                    }}
                  />
                </td>
                <td className="td p-1">
                  <input
                    className="input text-right tabular-nums"
                    value={l.quantity}
                    onChange={(e) => setLine(l.key, { quantity: limitDecimals(e.target.value, 2) })}
                  />
                </td>
                <td className="td p-1">
                  <input
                    className="input"
                    value={l.unit}
                    onChange={(e) => setLine(l.key, { unit: e.target.value })}
                  />
                </td>
                <td className="td text-center">
                  <button
                    className="text-slate-300 hover:text-rose-500"
                    onClick={() => setLines((ls) => (ls.length > 1 ? ls.filter((x) => x.key !== l.key) : ls))}
                    title="删除本行"
                  >
                    ×
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
          <tfoot>
            <tr className="bg-slate-50">
              <td className="td" colSpan={3}>
                <button
                  className="btn-ghost btn-sm"
                  onClick={addLine}
                >
                  ＋ 添加分录
                </button>
                <span className="ml-3 text-xs text-slate-400">
                  录入借方金额后自动在下一行贷方预填同额（反之亦然）；摘要可点【同上】复制上一条
                </span>
              </td>
              <td className="td-num font-semibold"><Amt v={totalD} /></td>
              <td className="td-num font-semibold"><Amt v={totalC} /></td>
              <td className="td" colSpan={3}></td>
            </tr>
          </tfoot>
        </table>
      </div>

      <div className="flex items-center justify-between">
        <div className="text-sm">
          {totalD === 0 && totalC === 0 ? (
            <span className="text-slate-400">等待录入…</span>
          ) : balanced ? (
            <span className="text-emerald-600">✓ 借贷平衡</span>
          ) : (
            <span className="text-rose-600">
              借贷不平衡（差额 {fmtMoney(Math.abs(totalD - totalC))}）
            </span>
          )}
        </div>
        <div className="flex gap-2">
          <button className="btn-ghost" onClick={onCancel}>
            取消
          </button>
          <button className="btn-primary" onClick={save} disabled={saving || !balanced}>
            {saving ? "保存中…" : "保存凭证"}
          </button>
        </div>
      </div>
      {error && (
        <div className="border border-rose-200 bg-rose-50 text-rose-700 rounded-lg px-4 py-2.5 text-sm">
          {error}
        </div>
      )}
    </div>
  );
}
