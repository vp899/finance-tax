/**
 * 报表表样栏次（V27）：屏幕表格与导出口径一致的栏次测试
 * - 现金流量表：项目 | 行次 | 本月金额 | 本年累计金额（4 栏）
 * - 利润表季报 / 现金流量表季报：项目 | 行次 | 本年累计 | 第一季度..第四季度（7 栏）
 *   当前季度之后的季度列留空（显示“—”）
 */
import React from "react";
import { render, screen, fireEvent, waitFor } from "@testing-library/react";
import ReportsPage from "@/app/reports/page";

const okJson = (data) => ({ ok: true, status: 200, json: async () => data });

function mockRoutes(routes) {
  global.fetch = jest.fn((url) => {
    const u = String(url);
    for (const [key, data] of Object.entries(routes)) {
      if (u.includes(key)) return Promise.resolve(okJson(data));
    }
    return Promise.resolve(okJson({ rows: [] }));
  });
}

afterEach(() => jest.restoreAllMocks());

const Q_COLS = ["项目", "行次", "本年累计", "第一季度", "第二季度", "第三季度", "第四季度"];

const INCOME_QUARTER = {
  title: "利润表",
  period: "2071-06",
  current_quarter: 2,
  columns: Q_COLS,
  rows: [
    { name: "一、营业收入", line_no: 1, cells: [210000, 60000, 150000, null, null], type: "line", bold: true },
    { name: '四、净利润（净亏损以"－"号填列）', line_no: 32, cells: [204000, 57000, 147000, null, null], type: "calc", bold: true },
  ],
};

const CASHFLOW_QUARTER = {
  title: "现金流量表",
  period: "2071-06",
  current_quarter: 2,
  columns: Q_COLS,
  rows: [
    { name: "一、经营活动产生的现金流量：", line_no: 1, cells: [null, null, null, null, null], type: "head", bold: true },
    { name: " 销售产成品、商品、提供劳务收到的现金", line_no: 2, cells: [210000, 60000, 150000, null, null], type: "line", bold: false },
  ],
};

const CASHFLOW_MONTH = {
  title: "现金流量表",
  from_period: "2071-06",
  to_period: "2071-06",
  columns: ["项目", "行次", "本月金额", "本年累计金额"],
  balanced: true,
  difference: 0,
  book_ending_cash: 510000,
  rows: [
    { name: "一、经营活动产生的现金流量：", line_no: 1, cells: [null, null], type: "head", bold: true },
    { name: " 销售产成品、商品、提供劳务收到的现金", line_no: 2, cells: [60000, 210000], type: "line", bold: false },
  ],
};

const BS = {
  balanced: true,
  rows: [{ name: "货币资金", ending: 100, beginning: 50, type: "line", group: "asset_cur" }],
};

function routes() {
  return {
    "/api/reports/income-quarter": INCOME_QUARTER,
    "/api/reports/cashflow-quarter": CASHFLOW_QUARTER,
    "/api/reports/cashflow-table": CASHFLOW_MONTH,
    "/api/reports/balance-sheet": BS,
  };
}

describe("利润表季报（7 栏）", () => {
  test("表头为 项目/行次/本年累计/四个季度", async () => {
    mockRoutes(routes());
    render(<ReportsPage />);
    fireEvent.click(await screen.findByText("利润表季报"));
    await waitFor(() => expect(screen.getByText("一、营业收入")).toBeInTheDocument());
    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual(Q_COLS);
    expect(screen.getByText("210,000.00")).toBeInTheDocument();
    expect(screen.getByText("60,000.00")).toBeInTheDocument();
    expect(screen.getByText("150,000.00")).toBeInTheDocument();
  });

  test("行次逐行显示", async () => {
    mockRoutes(routes());
    render(<ReportsPage />);
    fireEvent.click(await screen.findByText("利润表季报"));
    await waitFor(() => expect(screen.getByText("一、营业收入")).toBeInTheDocument());
    expect(screen.getByText("32")).toBeInTheDocument(); // 净利润行次
  });

  test("当前季度之后的季度列留空", async () => {
    mockRoutes(routes());
    render(<ReportsPage />);
    fireEvent.click(await screen.findByText("利润表季报"));
    await waitFor(() => expect(screen.getByText("一、营业收入")).toBeInTheDocument());
    // 2 行 × 2 个空季度 = 4 个空值占位
    expect(screen.getAllByText("—").length).toBe(4);
    expect(screen.getByText(/当前第 2 季度，第 3 季度起留空/)).toBeInTheDocument();
  });
});

describe("现金流量表（4 栏）", () => {
  test("表头为 项目/行次/本月金额/本年累计金额", async () => {
    mockRoutes(routes());
    render(<ReportsPage />);
    fireEvent.click(await screen.findByText("现金流量表"));
    await waitFor(() =>
      expect(screen.getByText(/销售产成品、商品、提供劳务收到的现金/)).toBeInTheDocument());
    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual(["项目", "行次", "本月金额", "本年累计金额"]);
    expect(screen.getByText("60,000.00")).toBeInTheDocument();
    expect(screen.getByText("210,000.00")).toBeInTheDocument();
    expect(screen.getByText("✓ 与账面现金一致")).toBeInTheDocument();
  });
});

describe("现金流量表季报（7 栏）", () => {
  test("表头与空季度", async () => {
    mockRoutes(routes());
    render(<ReportsPage />);
    fireEvent.click(await screen.findByText("现金流量表季报"));
    await waitFor(() =>
      expect(screen.getByText(/销售产成品、商品、提供劳务收到的现金/)).toBeInTheDocument());
    const headers = screen.getAllByRole("columnheader").map((th) => th.textContent);
    expect(headers).toEqual(Q_COLS);
    expect(screen.getByText("150,000.00")).toBeInTheDocument();
    expect(screen.getAllByText("—").length).toBe(2); // 只有明细行的两个空季度
  });
});
