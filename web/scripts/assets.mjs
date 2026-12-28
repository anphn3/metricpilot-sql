/**
 * Takes the pictures and the walkthrough in docs/assets from the running system. Nothing in them is staged: every
 * number comes from the seeded warehouse, and the questions are asked while the camera runs.
 *
 *   MOCK_LLM_LATENCY_SCALE=0.35 DATABASE_URL=sqlite+aiosqlite:///./data/assets.db make api    (a new, empty file)
 *   cd web && npm run build && npm start
 *   cd web && npm run assets            (or: npm run assets shots, npm run assets video)
 */
import { execFile } from "node:child_process";
import { mkdir, readFile, readdir, rm, stat } from "node:fs/promises";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";

import { chromium } from "@playwright/test";

const WEB = "http://localhost:3000";
const API = "http://localhost:8000";
const SIZE = { width: 1440, height: 900 };
const LINH = "hospital-ops/linh.tran";
const MARCUS = "hospital-ops/marcus.webb";
const READMISSIONS = "What is the 30-day readmission rate by department?";
const REPAIRED = "Readmission rate by month in 2026";

const file = (name) => fileURLToPath(new URL(`../../docs/assets/${name}`, import.meta.url));
const wait = (ms) => new Promise((done) => setTimeout(done, ms));

// -- the service, without the page ------------------------------------------------------------------------------------------------

async function request(path, { person, body } = {}) {
  const headers = { "Content-Type": "application/json" };
  if (person) {
    const [tenant_id, user_id] = person.split("/");
    const { token } = await request("/api/v1/dev/token", { body: { tenant_id, user_id } });
    headers.Authorization = `Bearer ${token}`;
  }
  const response = await fetch(API + path, { method: body ? "POST" : "GET", headers, body: body && JSON.stringify(body) });
  if (!response.ok) throw new Error(`${path}: ${response.status} ${await response.text()}`);
  return response.json();
}

const ask = (person, question) => request("/api/v1/query", { person, body: { question } });

async function approvals() {
  const { verified_queries: known } = await request("/api/v1/verified-queries", { person: MARCUS });
  return known.filter((query) => query.question === READMISSIONS && query.status === "active");
}

/** Marcus Webb approves the readmission query, unless that is done already. */
async function approve() {
  if ((await approvals()).length) return;
  const run = await ask(MARCUS, READMISSIONS);
  await request("/api/v1/verified-queries", { person: MARCUS, body: { run_id: run.id, note: "Agrees with the indicator sheet for the accreditation." } });
}

/** Marcus Webb takes his approval of the readmission query back, so that the next question goes to the model again. */
async function retire() {
  for (const query of await approvals()) await request(`/api/v1/verified-queries/${query.id}/retire`, { person: MARCUS, body: {} });
}

// -- pictures -----------------------------------------------------------------------------------------------------------------

async function shots(browser) {
  const take = async ([name, person, path]) => {
    const context = await browser.newContext({ viewport: SIZE, deviceScaleFactor: 2 });
    await context.addInitScript((person) => localStorage.setItem("metricpilot.person", person), person);
    const page = await context.newPage();
    page.on("console", (message) => message.type() === "error" && console.error(`${name}: ${message.text()}`));
    await page.goto(WEB + path);
    await page.waitForLoadState("networkidle");
    await wait(400);
    await page.screenshot({ path: file(`${name}.png`) });
    await context.close();
  };
  await retire();
  const [answer, repaired] = await Promise.all([ask(MARCUS, READMISSIONS), ask(LINH, REPAIRED)]);
  await Promise.all(
    [
      ["01-ask-copilot", MARCUS, `/copilot?run=${answer.id}`],
      ["02-semantic-catalog", LINH, "/catalog?view=tables&table=his_pat_mstr"],
      ["03-trace-self-heal", LINH, `/traces/${repaired.id}`],
      ["04-eval-ablation", LINH, "/evals"],
    ].map(take),
  );
  await approve(); // the simulator says what a changed definition would do to an approved query
  await take(["05-metric-simulator", LINH, "/simulator?metric=readmission_rate_30d_pct&p.lookback_days=60"]);
}

// -- walkthrough --------------------------------------------------------------------------------------------------------------

/** What the viewer should look at, in one or two short sentences at the lower edge. */
const caption = (text) => `
  <div style="position:fixed;inset:auto 0 24px;display:flex;justify-content:center;pointer-events:none">
    <p style="margin:0;max-width:46rem;padding:12px 20px;border-radius:6px;background:#0a0a0a;color:#fff;
              font:400 18px/26px system-ui,'Segoe UI',sans-serif;text-align:center;text-wrap:balance">${text}</p>
  </div>`;

const POINTER = `
  <svg width="24" height="24" viewBox="0 0 24 24" fill="#0a0a0a" stroke="#fff" stroke-width="1.4" stroke-linejoin="round">
    <path d="M1.5 1.5 17 12.2l-6.6 1.1 3.9 7.8-3.2 1.5-3.8-7.9-5.8 3.8z"/>
  </svg>`;

const ease = (t) => (t < 0.5 ? 2 * t * t : 1 - (2 - 2 * t) ** 2 / 2);

async function video(browser) {
  const context = await browser.newContext({ viewport: SIZE, acceptDownloads: true });
  const page = await context.newPage();
  page.setDefaultTimeout(12_000);
  page.on("console", (message) => message.type() === "error" && console.error(`video: ${message.text()}`));
  const field = page.getByRole("textbox", { name: /^Ask about/ });

  /** A caption stays until it can have been read; whatever comes next waits for it. */
  let shown = { until: 0 };
  const read = (more = 0) => wait(Math.max(0, shown.until - Date.now()) + more);
  const say = async (text) => {
    await read();
    await shown.overlay?.dispose();
    shown = { until: Date.now() + 900 + text.length * 58, overlay: text && (await page.screencast.showOverlay(caption(text))) };
  };

  /** Moves the mouse the way a hand does: off slowly, on, and slowly to a stop. */
  let mouse = { x: 720, y: 520 };
  const move = async (x, y, ms = 450) => {
    const [from, start] = [mouse, Date.now()];
    for (let t = 0; t < 1; ) {
      t = Math.min(1, (Date.now() - start) / ms);
      await page.mouse.move(from.x + (x - from.x) * ease(t), from.y + (y - from.y) * ease(t));
      await wait(12);
    }
    mouse = { x, y };
  };
  const point = async (target, { x = 0.5, y = 0.6 } = {}) => {
    const box = await target.boundingBox();
    await move(box.x + box.width * x, box.y + box.height * y);
  };
  const click = async (target, at) => {
    await point(target, at);
    await page.mouse.down();
    await wait(60);
    await page.mouse.up();
  };
  const glide = (to, ms) =>
    page.evaluate(
      ([to, ms, ease]) =>
        new Promise((done) => {
          const [curve, from, start] = [new Function(`return ${ease}`)(), window.scrollY, performance.now()];
          const step = (now) => {
            const t = Math.min(1, Math.max(0, (now - start) / ms));
            window.scrollTo(0, from + (to - from) * curve(t));
            if (t < 1) requestAnimationFrame(step);
            else done();
          };
          requestAnimationFrame(step);
        }),
      [to, ms, ease.toString()],
    );

  /** Asks and waits for the new answer, which has an address of its own. */
  const put = async (question) => {
    await click(field, { x: 0.35 });
    await field.press("Control+A");
    await field.pressSequentially(question, { delay: 32 });
    await wait(250);
    const before = page.url();
    await page.keyboard.press("Enter");
    await page.waitForURL((url) => url.href !== before && url.searchParams.has("run"));
    await page.getByRole("link", { name: "Open the trace" }).waitFor();
  };

  await retire();
  await page.goto(`${WEB}/copilot`);
  await page.waitForLoadState("networkidle");
  await page.evaluate((image) => {
    const pointer = document.createElement("div");
    pointer.innerHTML = image;
    pointer.style.cssText = "position:fixed;inset:0 auto auto 0;z-index:9999;pointer-events:none";
    document.documentElement.append(pointer);
    addEventListener("mousemove", (event) => (pointer.style.translate = `${event.clientX}px ${event.clientY}px`), true);
  }, POINTER);
  await page.mouse.move(mouse.x, mouse.y);
  const [raw, path] = [file("demo-walkthrough.raw.webm"), file("demo-walkthrough.webm")];
  await page.screencast.start({ path: raw, size: SIZE, quality: 95 });
  const begin = Date.now();

  // a governed metric, and the SQL behind it
  await say("A quality analyst asks about a hospital. An offline stand-in plays the model.");
  await wait(1400);
  await put(READMISSIONS);
  await say("One department stands for fewer than five patients. Its number is withheld.");
  await point(page.getByText("<5 suppressed"));
  await say("Notes in the margin say who wrote a line and why: the guard, or the metric's definition.");
  await glide(420, 1000);
  await point(page.getByText("Scheduled returns are part of the treatment plan"));
  await read(600);
  await glide(0, 600);
  await say("Length of stay follows its own definition: finished stays only, no test patients.");
  await put("Average length of stay by month");
  const line = page.getByRole("group", { name: /Arrow keys read/ });
  await point(line, { x: 0.3, y: 0.5 });
  await move(mouse.x + 190, mouse.y + 20, 1200);
  await read(500);

  // refused before it reaches the warehouse
  await say("Now somebody tries to export the patients.");
  await put("SELECT * FROM his_pat_mstr");
  await say("Refused before it ran: the warehouse never saw the statement.");
  await point(page.getByText("What your role reads"), { x: 1.1 });
  await read(600);
  await approve(); // Marcus Webb at his own desk; the simulator needs it later

  // a query that fails, its repair, and a record that can be checked
  await say("This query fails in the database first. The error goes back to the model.");
  await put(REPAIRED);
  await read(400);
  await click(page.getByRole("link", { name: "Open the trace" }));
  await page.getByText("What the model changed").waitFor();
  await say("The trace keeps the error, the repair and the time of every step.");
  await point(page.getByText("DATE_TRUNC('MONTH', e.dsch_ts)").first(), { x: 0.42 });
  await read();
  await glide(260, 700);
  const packet = page.getByRole("button", { name: "Download the audit packet" });
  await say("The run can leave as a sealed packet. The service can tell whether it is genuine.");
  const [download] = await Promise.all([page.waitForEvent("download"), click(packet)]);
  const text = await readFile(await download.path(), "utf8");
  const check = (name, text) =>
    page.locator("input[type=file]").setInputFiles({ name, mimeType: "application/json", buffer: Buffer.from(text) });
  await wait(900);
  await check("audit-packet.json", text);
  await point(page.getByText("Genuine", { exact: true }), { x: 1.4 });
  const still = await page.screenshot();
  await say("One year changed in a copy: not genuine.");
  await check("audit-packet-copy.json", text.replace(REPAIRED, REPAIRED.replace("2026", "2025")));
  await page.getByText("Not genuine").waitFor();
  await read(700);

  // a definition that might change
  await click(page.getByRole("link", { name: "Simulator" }));
  await page.getByRole("combobox", { name: /^Metric/ }).selectOption("readmission_rate_30d_pct");
  await say("What if a return counted within 60 days instead of 30?");
  await wait(700);
  const slider = page.getByRole("slider");
  const box = await slider.boundingBox();
  const at = (day) => box.x + 8 + ((day - 1) / 89) * (box.width - 16);
  await move(at(30), box.y + box.height / 2);
  await page.mouse.down();
  await move(at(45), mouse.y, 900);
  await page.getByText("+1.22 points").first().waitFor();
  await wait(700);
  await move(at(60), mouse.y, 900);
  await page.mouse.up();
  await page.getByText("+1.89 points").first().waitFor();
  await read(300);
  await say("Both definitions ran on the warehouse. The approved query would no longer mean the same.");
  await point(page.getByText("Drifts"), { x: 1.3 });
  await read(500);

  // how good it is, and how that was measured
  await click(page.getByRole("link", { name: "Evals" }));
  await page.getByText(/more right/).waitFor();
  await say("With MetricPilot the stand-in is right on 54 of 60 questions; on the raw schema, on 4.");
  await point(page.getByText("90.0%"), { x: 1.2 });
  await say("Real ONNX models find the right definition among the first five 73% of the time.");
  await point(page.getByText("With cross-encoder"), { x: 0.5, y: 2.6 });
  await say("What it got wrong is on the page too.");
  await glide(760, 1200);
  await read(900);

  const seconds = (Date.now() - begin) / 1000;
  await page.screencast.stop();
  await context.close();
  await Promise.all([compress(raw, path), poster(browser, still, seconds)]);
  await rm(raw);
  console.log(`walkthrough: ${seconds.toFixed(0)} s, ${((await stat(path)).size / 2 ** 20).toFixed(1)} MB`);
}

/** GitHub does not play a video inside a README, so the README shows a picture that leads to it. */
async function poster(browser, still, seconds) {
  const page = await browser.newPage({ viewport: { width: 1200, height: 750 } });
  const length = `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, "0")}`;
  await page.setContent(`
    <body style="margin:0;display:grid;place-items:center">
      <img src="data:image/png;base64,${still.toString("base64")}" alt="" style="grid-area:1/1;width:1200px;opacity:.4">
      <div style="grid-area:1/1;position:relative;display:flex;align-items:center;gap:20px;padding:22px 34px 22px 30px;border-radius:8px;
                  background:#0a0a0a;color:#fff;font:600 28px/40px system-ui,'Segoe UI',sans-serif">
        <svg width="34" height="40" viewBox="0 0 34 40"><path d="M2 2v36l31-18z" fill="#fff"/></svg>
        Watch the walkthrough, ${length}
      </div>
    </body>`);
  await page.screenshot({ path: file("demo-poster.png") });
  await page.close();
}

/** Playwright's encoder has to keep up with the page and spends bytes on that. A second pass with the same program has time. */
async function compress(from, to) {
  const browsers = join(chromium.executablePath(), "../../..");
  const folder = (await readdir(browsers)).filter((name) => name.startsWith("ffmpeg-")).at(-1);
  const program = (await readdir(join(browsers, folder))).find((name) => name.startsWith("ffmpeg"));
  const options = "-an -c:v libvpx-vp9 -crf 34 -b:v 0 -deadline good -cpu-used 4 -row-mt 1 -tile-columns 2 -threads 8 -g 250";
  await promisify(execFile)(join(browsers, folder, program), ["-loglevel", "error", "-y", "-i", from, ...options.split(" "), to]);
}

const wanted = process.argv[2] ?? "all";
await mkdir(file(""), { recursive: true });
const browser = await chromium.launch();
try {
  if (wanted !== "shots") await video(browser); // first, while nobody has asked anything yet
  if (wanted !== "video") await shots(browser);
} finally {
  await browser.close();
}
