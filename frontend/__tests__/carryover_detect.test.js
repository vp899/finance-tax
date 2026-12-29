/**
 * 凭证列表【识别结转】前端交互测试
 *
 * 对应 V25：以前年度损益调整（摘要“结转…不计入本年损益”）曾被当成结转本期损益
 * 从利润表剔除，导致本期费用被以前年度红字冲销冲成大额负数。
 * 【识别结转】可对已导入的历史数据重跑识别并纠正误标。
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import VouchersPage from "@/app/vouchers/page";

const okJson = (data) => ({ ok: true, status: 200, json: async () => data });

const ROWS = [
  {
    id: 21, voucher_no: "记-202609-216", date: "2026-09-30", period: "2026-09",
    status: "posted", source: "import", first_summary:
      "结转 9 月冲销 2022–2024 年费用凭证形成的贷方，不计入 2026 年度损益",
    total_debit: 86958.77, total_credit: 86958.77, entry_count: 2,
    is_reversed: false, reversed_by_no: "", reverse_of_id: null,
  },
];

function mockApi(extra = {}) {
  const routes = {
    "GET /api/vouchers?": { total: ROWS.length, page: 1, size: 20, rows: ROWS },
    ...extra,
  };
  global.fetch = jest.fn((url, opts = {}) => {
    const u = String(url);
    const method = (opts.method || "GET").toUpperCase();
    for (const [key, data] of Object.entries(routes)) {
      const [m, p] = key.split(" ");
      if (m === method && u.includes(p)) {
        return Promise.resolve(typeof data === "function" ? data(u, opts) : okJson(data));
      }
    }
    return Promise.resolve(okJson({}));
  });
}

afterEach(() => {
  jest.restoreAllMocks();
});

describe("凭证列表【识别结转】", () => {
  test("按钮存在，点击后调用识别接口并提示纠正数量", async () => {
    mockApi({
      "POST /api/vouchers/detect-carryover": { marked: 0, records: 0, corrected: 1, kinds: {} },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202609-216")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别结转"));
    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        expect.stringContaining("/api/vouchers/detect-carryover"),
        expect.objectContaining({ method: "POST" })
      )
    );
    await waitFor(() =>
      expect(screen.getByText(/纠正 1 张被误标为“结转本期损益”的以前年度损益调整凭证/))
        .toBeInTheDocument()
    );
  });

  test("新识别结转凭证与新纠正在一起提示", async () => {
    mockApi({
      "POST /api/vouchers/detect-carryover": {
        marked: 2, records: 2, corrected: 1, kinds: { profit: 2 },
      },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202609-216")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别结转"));
    await waitFor(() =>
      expect(screen.getByText(/新识别结转凭证 2 张/)).toBeInTheDocument()
    );
  });

  test("没有需要处理的数据时给出说明", async () => {
    mockApi({
      "POST /api/vouchers/detect-carryover": { marked: 0, records: 0, corrected: 0, kinds: {} },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202609-216")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别结转"));
    await waitFor(() =>
      expect(screen.getByText(/未识别到新的结转凭证/)).toBeInTheDocument()
    );
  });
});
