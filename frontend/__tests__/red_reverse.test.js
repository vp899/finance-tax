/**
 * 红字冲销前端交互测试（凭证列表每个条目后的【红字冲销】）
 */
import React from "react";
import { render, screen, fireEvent, waitFor, within } from "@testing-library/react";
import VouchersPage from "@/app/vouchers/page";

const okJson = (data) => ({ ok: true, status: 200, json: async () => data });

const ROWS = [
  {
    id: 7, voucher_no: "记-202601-001", date: "2026-01-05", period: "2026-01",
    status: "posted", source: "manual", first_summary: "采购办公用品",
    total_debit: 100, total_credit: 100, entry_count: 2,
    is_reversed: false, reversed_by_no: "", reverse_of_id: null,
  },
  {
    id: 8, voucher_no: "记-202601-002", date: "2026-01-06", period: "2026-01",
    status: "posted", source: "manual", first_summary: "支付房租",
    total_debit: 500, total_credit: 500, entry_count: 2,
    is_reversed: true, reversed_by_no: "记-202601-009", reverse_of_id: null,
  },
  {
    id: 9, voucher_no: "记-202601-009", date: "2026-01-06", period: "2026-01",
    status: "voided", source: "manual", first_summary: "冲销：支付房租",
    total_debit: -500, total_credit: -500, entry_count: 2,
    is_reversed: false, reversed_by_no: "", reverse_of_id: 8,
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

let confirmSpy;
beforeEach(() => {
  confirmSpy = jest.spyOn(window, "confirm").mockReturnValue(true);
});
afterEach(() => {
  jest.restoreAllMocks();
});

describe("凭证列表【红字冲销】", () => {
  test("每个凭证条目后都有红字冲销按钮", async () => {
    mockApi();
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    expect(screen.getAllByText("红字冲销")).toHaveLength(ROWS.length);
  });

  test("已红冲 / 已作废凭证的红字冲销按钮禁用，并标记已红冲", async () => {
    mockApi();
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    const btns = screen.getAllByText("红字冲销");
    expect(btns[0]).toBeEnabled();
    expect(btns[1]).toBeDisabled();
    expect(btns[2]).toBeDisabled();
    expect(screen.getByText("已红冲")).toBeInTheDocument();
    expect(screen.getByText("红冲凭证")).toBeInTheDocument();
  });

  test("点击后确认并调用红字冲销接口，成功给出提示", async () => {
    mockApi({
      "POST /api/vouchers/7/reverse": { id: 10, voucher_no: "记-202601-010" },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getAllByText("红字冲销")[0]);
    expect(confirmSpy).toHaveBeenCalled();
    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        expect.stringContaining("/api/vouchers/7/reverse"),
        expect.objectContaining({ method: "POST" })
      )
    );
    await waitFor(() =>
      expect(screen.getByText(/已生成红字冲销凭证 记-202601-010/)).toBeInTheDocument()
    );
  });

  test("取消确认不发起请求", async () => {
    confirmSpy.mockReturnValue(false);
    mockApi();
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getAllByText("红字冲销")[0]);
    expect(
      global.fetch.mock.calls.some(([u]) => String(u).includes("/reverse"))
    ).toBe(false);
  });

  test("后端拒绝重复冲销时展示错误信息", async () => {
    mockApi({
      "POST /api/vouchers/7/reverse": () => ({
        ok: false,
        status: 400,
        json: async () => ({ detail: "该凭证已由 记-202601-002 红字冲销，不能重复冲销" }),
      }),
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getAllByText("红字冲销")[0]);
    await waitFor(() =>
      expect(screen.getByText(/不能重复冲销/)).toBeInTheDocument()
    );
  });
});

describe("凭证详情中的红字冲销", () => {
  const DETAIL = {
    id: 7, voucher_no: "记-202601-001", date: "2026-01-05", vtype: "记",
    status: "posted", remark: "", total_debit: 100, total_credit: 100,
    is_reversed: true, reverse_of: null,
    reversed_by: [{ id: 10, voucher_no: "记-202601-010", date: "2026-01-05", status: "posted" }],
    entries: [
      { id: 1, account_id: 1, account_code: "560204", account_name: "办公费",
        summary: "采购办公用品", debit: 100, credit: 0, quantity: 0, unit: "" },
      { id: 2, account_id: 2, account_code: "1002", account_name: "银行存款",
        summary: "采购办公用品", debit: 0, credit: 100, quantity: 0, unit: "" },
    ],
  };

  test("详情展示冲销关系，已冲销时按钮禁用", async () => {
    mockApi({ "GET /api/vouchers/7": DETAIL });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getByText("记-202601-001"));
    await waitFor(() => expect(screen.getByText(/已被红字冲销/)).toBeInTheDocument());
    expect(screen.getByText("记-202601-010")).toBeInTheDocument();
    const modalBtn = screen.getAllByText("红字冲销").find((b) => b.className.includes("btn-primary"));
    expect(modalBtn).toBeDisabled();
  });

  test("红字冲销凭证详情展示其冲销的原凭证", async () => {
    mockApi({
      "GET /api/vouchers/7": {
        ...DETAIL,
        id: 7, voucher_no: "记-202601-010", is_reversed: false, reversed_by: [],
        reverse_of: { id: 6, voucher_no: "记-202601-001", date: "2026-01-05", status: "posted" },
        total_debit: -100, total_credit: -100,
        entries: DETAIL.entries.map((e) => ({ ...e, debit: -e.debit, credit: -e.credit })),
      },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getByText("记-202601-001"));
    await waitFor(() =>
      expect(screen.getByText(/本凭证为红字冲销凭证，冲销的是/)).toBeInTheDocument()
    );
    const modal = screen.getByText(/本凭证为红字冲销凭证/).closest("div");
    expect(within(modal).getByText("记-202601-001")).toBeInTheDocument();
  });
});

describe("凭证列表【识别冲销】（导入数据按摘要补冲销状态）", () => {
  test("按钮存在，点击后调用识别接口并提示识别数量", async () => {
    mockApi({
      "POST /api/vouchers/detect-reversals": {
        marked: 2,
        unmatched: [],
        warnings: [],
      },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别冲销"));
    await waitFor(() =>
      expect(global.fetch).toHaveBeenCalledWith(
        expect.stringContaining("/api/vouchers/detect-reversals"),
        expect.objectContaining({ method: "POST" })
      )
    );
    await waitFor(() =>
      expect(screen.getByText(/已识别 2 张冲销凭证/)).toBeInTheDocument()
    );
  });

  test("未识别到冲销关系时给出说明", async () => {
    mockApi({ "POST /api/vouchers/detect-reversals": { marked: 0, unmatched: [], warnings: [] } });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别冲销"));
    await waitFor(() =>
      expect(screen.getByText(/未识别到新的冲销凭证/)).toBeInTheDocument()
    );
  });

  test("引用对不上时提示未找到被冲销凭证，金额方向异常时提示核对", async () => {
    mockApi({
      "POST /api/vouchers/detect-reversals": {
        marked: 1,
        unmatched: [{ voucher_no: "记-202601-009", ref_no: "记-202601-999" }],
        warnings: [{ voucher_no: "记-202601-009", message: "金额为同方向正数，请核对金额方向" }],
      },
    });
    render(<VouchersPage />);
    await waitFor(() => expect(screen.getByText("记-202601-001")).toBeInTheDocument());
    fireEvent.click(screen.getByText("识别冲销"));
    await waitFor(() =>
      expect(screen.getByText(/1 张未找到被冲销凭证/)).toBeInTheDocument()
    );
    expect(screen.getByText(/同方向正数/)).toBeInTheDocument();
  });
});
