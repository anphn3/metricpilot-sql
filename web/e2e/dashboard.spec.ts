import { readFile } from "node:fs/promises";

import { expect, test as base, type Page } from "@playwright/test";

/** Every test fails on an error that only the console tells about. */
const test = base.extend<{ page: Page }>({
  page: async ({ page }, use) => {
    const said: string[] = [];
    page.on("console", (message) => message.type() === "error" && said.push(message.text()));
    page.on("pageerror", (error) => said.push(String(error)));
    await use(page);
    expect(said).toEqual([]);
  },
});

const PAGES = [
  ["/copilot", "Ask about Riverside International Hospital"],
  ["/catalog", "Catalog of Riverside International Hospital"],
  ["/catalog?view=tables&table=his_pat_mstr", "Catalog of Riverside International Hospital"],
  ["/simulator?metric=readmission_rate_30d_pct&p.lookback_days=60", "What if"],
  ["/traces", "Questions asked by Linh Tran"],
  ["/evals", "Evaluation"],
] as const;

const signIn = (page: Page, person: string) =>
  page.addInitScript((person) => localStorage.setItem("metricpilot.person", person), person);

async function ask(page: Page, question: string) {
  await page.goto("/copilot");
  await page.getByRole("textbox", { name: /^Ask about/ }).fill(question);
  await page.keyboard.press("Enter");
  await page.waitForURL(/run=run_/);
}

async function open(page: Page, path: string, title: string, width: number) {
  await page.setViewportSize({ width, height: 900 });
  await page.goto(path);
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(title);
  await page.waitForLoadState("networkidle");
  await expect(page.getByRole("status")).toHaveCount(0); // nothing is still loading
  await expect(page.getByRole("alert").filter({ hasText: /\S/ })).toHaveCount(0);
}

const beyondTheEdge = (page: Page) =>
  page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

for (const [path, title] of PAGES) {
  for (const width of [320, 768, 1440, 1920]) {
    test(`${path} fits a window of ${width} px`, async ({ page }) => {
      await open(page, path, title, width);
      expect(await beyondTheEdge(page)).toBeLessThanOrEqual(0);
    });
  }

  // The system font of Linux is wider than that of Windows. These are the distances of WCAG 1.4.12, on every platform.
  test(`${path} fits a window of 320 px with wider text`, async ({ page }) => {
    await open(page, path, title, 320);
    await page.addStyleTag({
      content: "* { letter-spacing: 0.12em !important; word-spacing: 0.16em !important; line-height: 1.5 !important }",
    });
    expect(await beyondTheEdge(page)).toBeLessThanOrEqual(0);
  });
}

test("an answer comes with its withheld cell, its rules and the guard's own lines", async ({ page }) => {
  await ask(page, "What is the 30-day readmission rate by department?");
  await expect(page.getByRole("heading", { level: 2, name: /highest for Oncology at 18\.6%/ })).toBeVisible();
  await expect(page.getByText("<5 suppressed")).toBeVisible();
  await expect(page.getByText("tenant_id = 'hospital-ops'").first()).toBeVisible();
  await expect(page.getByText("A cancelled return is not a readmission.")).toBeVisible();
  await page.getByText("Table", { exact: true }).click();
  await expect(page.getByRole("row", { name: /Obstetrics 2\.2%/ })).toBeVisible();
});

test("a condition that looks for small groups gets the guard's own, and a note that says so", async ({ page }) => {
  await ask(page, "SELECT dept_id, COUNT(*) FROM his_enc_hdr GROUP BY dept_id HAVING COUNT(*) = 3");
  await expect(page.getByText("No rows match this question.")).toBeVisible();
  await expect(page.getByText(/on: only groups of at least 5 patients/)).toBeVisible();
  // the service writes code between backticks; the page shows it as code
  const main = page.getByRole("main");
  await expect(main.getByText("enc_sts NOT IN ('CNCL', 'NOSH')")).toBeVisible();
  await expect(main).not.toContainText("`");

  await page.getByRole("link", { name: "Open the trace" }).click();
  await expect(main.getByText("The earlier one ran as it was: 0 rows")).toBeVisible();
  await expect(main).not.toContainText("`");
  await page.getByText("Check SQL").click();
  await expect(main.getByText(/on: only groups of at least 5 patients/)).toBeVisible();
  await expect(main).not.toContainText("`");
});

test("a star over patients is refused, and the page says what may be read instead", async ({ page }) => {
  await ask(page, "SELECT * FROM his_pat_mstr");
  await expect(page.getByText("Blocked")).toBeVisible();
  await expect(page.getByText("The warehouse never saw this statement.")).toBeVisible();
  await expect(page.getByText("Age group")).toBeVisible();
  await expect(page.locator("main")).not.toContainText("national_id_ssn");
});

test("a repaired run shows the error, the repair and a packet that can be checked", async ({ page }) => {
  await ask(page, "Readmission rate by month in 2026");
  await page.getByRole("link", { name: "Open the trace" }).click();
  await expect(page.getByText(/must appear in the GROUP BY clause/)).toBeVisible();
  await expect(page.locator("[data-op=added]")).toHaveCount(2);
  await expect(page.getByText("Every seal is intact")).toBeVisible();

  const [download] = await Promise.all([
    page.waitForEvent("download"),
    page.getByRole("button", { name: "Download the audit packet" }).click(),
  ]);
  const packet = await readFile(await download.path(), "utf8");
  const file = (text: string) => ({ name: "packet.json", mimeType: "application/json", buffer: Buffer.from(text) });
  await page.locator("input[type=file]").setInputFiles(file(packet));
  await expect(page.getByText("Genuine", { exact: true })).toBeVisible();
  await page.locator("input[type=file]").setInputFiles(file(packet.replace("Readmission rate by month in 2026", "Readmission rate by month in 2025")));
  await expect(page.getByText("Not genuine")).toBeVisible();
});

test("a longer window moves the metric, and the address keeps the change", async ({ page }) => {
  await page.goto("/simulator?metric=readmission_rate_30d_pct");
  await page.getByRole("spinbutton").fill("60");
  await expect(page).toHaveURL(/p\.lookback_days=60/);
  await expect(page.getByText("+1.89 points")).toBeVisible();
  await page.reload();
  await expect(page.getByText("+1.89 points")).toBeVisible();
});

test("the numbers of one metric never stand under another", async ({ page }) => {
  await page.goto("/simulator?metric=readmission_rate_30d_pct&p.lookback_days=60");
  await expect(page.getByText("+1.89 points")).toBeVisible();
  let answer = () => {};
  const held = new Promise<void>((done) => (answer = done));
  await page.route("**/simulator/metric-impact", async (route) => {
    await held;
    await route.continue();
  });
  await page.getByRole("combobox", { name: /^Metric/ }).selectOption("average_length_of_stay_days");
  await page.getByRole("checkbox", { name: /made-up patients/ }).uncheck();
  await expect(page.getByText("are running on the warehouse")).toBeVisible();
  await expect(page.getByText("+1.89 points")).toHaveCount(0);
  answer();
  await expect(page.getByText("As defined now", { exact: true })).toBeVisible();
});

test("an approved query answers for the model until it is retired", async ({ page }) => {
  await signIn(page, "hospital-ops/marcus.webb");
  await ask(page, "Bed occupancy by month");
  await page.getByRole("button", { name: "Approve for reuse" }).click();
  await page.getByLabel("Why it is right").fill("Same numbers as the bed report.");
  await page.getByRole("button", { name: "Approve the query" }).click();
  await expect(page.getByRole("dialog")).toBeHidden();
  await ask(page, "Bed occupancy by month");
  await expect(page.getByText(/No model was asked/)).toBeVisible();

  await page.goto("/catalog?view=queries");
  await page.locator("summary", { hasText: "Answers this question" }).filter({ hasText: "Bed occupancy" }).click();
  await page.getByRole("button", { name: "Retire this query" }).click();
  await page.getByRole("button", { name: "Retire it" }).click();
  await expect(page.locator("summary", { hasText: "Answers this question" }).filter({ hasText: "Bed occupancy" })).toHaveCount(0);
  await expect(page.locator("summary", { hasText: "Retired by Marcus Webb" }).first()).toBeVisible();
});

test("another person sees other data", async ({ page }) => {
  await signIn(page, "saas-analytics/devon.price");
  await page.goto("/catalog?view=tables");
  await expect(page.getByRole("heading", { level: 1 })).toHaveText("Catalog of Lumen Cloud");
  await expect(page.locator("main")).not.toContainText("tbl_emp_hr_comp");
  await page.goto("/simulator");
  await expect(page.getByText(/may not do that/)).toBeVisible();
});

base("an answer that breaks off halfway is not called a question that was never asked", async ({ page }) => {
  const step = { seq: 1, state: "SCHEMA_LINK", attempt: 1, status: "ok", title: "3 tables", offset_ms: 0, latency_ms: 4 };
  await page.route("**/api/v1/query/stream", (route) => route.fulfill({ body: `${JSON.stringify({ step })}\n`, headers: { "access-control-allow-origin": "*" } }));
  await page.goto("/copilot");
  await page.getByRole("textbox", { name: /^Ask about/ }).fill("Bed occupancy by month");
  await page.keyboard.press("Enter");
  const alert = page.getByRole("alert").filter({ hasText: /\S/ });
  await expect(alert).toContainText("The answer did not arrive");
  await expect(alert.getByRole("link", { name: "your runs" })).toBeVisible();
  await expect(page.getByRole("textbox", { name: /^Ask about/ })).toHaveValue("Bed occupancy by month");

  await page.route("**/api/v1/query/stream", (route) => route.abort());
  await page.getByRole("button", { name: /^Ask/ }).click();
  await expect(alert).toContainText("The question was not asked");
});

test("the keyboard is enough", async ({ page }) => {
  await page.goto("/copilot");
  await page.getByRole("heading", { level: 1 }).waitFor();
  await page.keyboard.press("Tab");
  await expect(page.getByRole("link", { name: /^Skip/ })).toBeFocused();
  await page.keyboard.press("/");
  await expect(page.getByRole("textbox", { name: /^Ask about/ })).toBeFocused();
  await page.getByRole("button", { name: /Linh Tran/ }).focus();
  await page.keyboard.press("Enter");
  await expect(page.getByRole("button", { name: /Marcus Webb/ })).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.getByRole("button", { name: /Marcus Webb/ })).toBeHidden();
});
