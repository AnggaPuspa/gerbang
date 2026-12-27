// Driven by tools/smoke_viewer.py. Needs `playwright` (resolved through NODE_PATH).
import { createRequire } from "node:module";
import { readFileSync } from "node:fs";
import { join } from "node:path";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");
const { urls, out } = JSON.parse(readFileSync(process.argv[2], "utf8"));

const results = [];
let failed = 0;
function check(name, ok, detail = "") {
  results.push(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : " :: " + detail}`);
  if (!ok) failed++;
}

const browser = await chromium.launch();

async function open(name, { dark = false, shot = true, settle = 400 } = {}) {
  const ctx = await browser.newContext({
    viewport: { width: 390, height: 844 }, deviceScaleFactor: 1, hasTouch: true, isMobile: true,
    colorScheme: dark ? "dark" : "light",
  });
  const page = await ctx.newPage();
  const logs = [];
  let dialog = false;
  page.on("console", (m) => logs.push(`${m.type()}: ${m.text()}`));
  page.on("pageerror", (e) => logs.push(`pageerror: ${e.message}`));
  page.on("dialog", async (d) => { dialog = true; await d.dismiss(); });
  const requests = [];
  page.on("request", (r) => requests.push(r.url()));
  await page.goto(urls[name], { waitUntil: "load" });
  await page.waitForTimeout(settle);
  return { page, ctx, logs, requests, dialog: () => dialog, name, shot };
}
async function done(s, file) {
  if (file) await s.page.screenshot({ path: join(out, file), type: "png" });
  const xss = await s.page.evaluate(() => window.__xss);
  check(`${s.name}: no script executed`, xss === undefined && !s.dialog(), `xss=${xss} dialog=${s.dialog()}`);
  const unexpected = s.logs.filter((l) => !/Content Security Policy|Refused to|blocked|Failed to load resource|ERR_BLOCKED|evil\.test|downloadable font/i.test(l));
  check(`${s.name}: no unexpected console errors`, !unexpected.some((l) => /^(error|pageerror)/.test(l)), unexpected.join(" | "));
  check(`${s.name}: no request to a foreign host`, s.requests.every((u) => /^(http:\/\/127\.0\.0\.1|data:|blob:|https:\/\/telegram\.org)/.test(u)), s.requests.filter((u) => !/127\.0\.0\.1|^data:|^blob:|telegram\.org/.test(u)).join(","));
  await s.ctx.close();
}
const text = (page, sel) => page.locator(sel).first().innerText({ timeout: 8000 }).catch(() => "");
const count = (page, sel) => page.locator(sel).count();

// expired token
{
  const s = await open("__expired__", { settle: 200 });
  const body = await s.page.innerText("body");
  check("expired: Indonesian message", body.includes("Link pratinjau sudah kedaluwarsa. Minta ulang di chat Telegram."), body);
  await done(s, "expired.png");
}
// PDF
{
  const s = await open("doc.pdf", { settle: 1500 });
  await s.page.waitForSelector(".pdf-page canvas", { timeout: 10000 }).catch(() => {});
  check("pdf: page canvas rendered", (await count(s.page, ".pdf-page canvas")) >= 1);
  check("pdf: lazy (not all 30 pages rendered)", (await count(s.page, ".pdf-page canvas")) < 30, String(await count(s.page, ".pdf-page canvas")));
  check("pdf: text layer has text", (await text(s.page, ".textLayer")).includes("Halaman 1"));
  const w0 = await s.page.locator(".pdf-page").first().evaluate((e) => e.getBoundingClientRect().width);
  await s.page.getByLabel("Perbesar").click();
  await s.page.waitForTimeout(300);
  const w1 = await s.page.locator(".pdf-page").first().evaluate((e) => e.getBoundingClientRect().width);
  check("pdf: zoom in widens page", w1 > w0, `${w0} -> ${w1}`);
  await s.page.getByLabel("Sesuaikan lebar").click();
  await s.page.getByLabel("Cari teks").fill("unik-17");
  await s.page.waitForTimeout(2500);
  const info = await s.page.locator(".tools .info").last().innerText();
  check("pdf: search finds a hit", /1 \/ 1/.test(info), info);
  const cur = await s.page.locator(".tools .info").first().innerText();
  check("pdf: search navigates to page 17", /^1[67] \/ 30$/.test(cur), cur);
  await done(s, "pdf.png");
}
// Markdown
{
  const s = await open("note.md", { settle: 4000 });
  const p = s.page;
  check("md: table rendered", (await count(p, ".md table th")) === 2);
  check("md: checklist rendered disabled", (await count(p, ".md input[type=checkbox][disabled]")) === 2);
  check("md: code highlighted", (await count(p, ".md pre .hljs-keyword")) >= 1);
  check("md: katex rendered", (await count(p, ".md .katex")) >= 2);
  check("md: mermaid svg rendered", (await count(p, ".md .mermaid-box svg")) === 1);
  check("md: no script/iframe/form/style element", (await count(p, ".md script, .md iframe, .md form, .md style, .md object, .md embed")) === 0);
  check("md: no javascript: link or handler attribute", (await p.evaluate(() => [...document.querySelectorAll(".md *")].some((n) => [...n.attributes].some((a) => /^on/i.test(a.name) || /javascript:/i.test(a.value))))) === false);
  check("md: remote image blocked with placeholder", (await count(p, ".md .blocked-img")) >= 1 && (await count(p, ".md img")) === 0);
  check("md: links are noopener _blank", await p.evaluate(() => [...document.querySelectorAll(".md a[href]")].every((a) => a.target === "_blank" && /noopener/.test(a.rel))));
  await done(s, "markdown.png");
  const d = await open("note.md", { dark: true, settle: 3000 });
  const bg = await d.page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  check("md: dark scheme applied", bg !== "rgb(255, 255, 255)", bg);
  await done(d, "markdown-dark.png");
}
// Images
{
  const s = await open("pic.png");
  check("png: image loaded", await s.page.locator(".stage img").evaluate((i) => i.naturalWidth > 0));
  const box = await s.page.locator(".stage").boundingBox();
  await s.page.mouse.move(box.x + 100, box.y + 100);
  await s.page.mouse.wheel(0, -300);
  await s.page.waitForTimeout(200);
  const tr = await s.page.locator(".stage img").evaluate((i) => i.style.transform);
  check("png: wheel zoom changes transform", /scale\((?!1\))/.test(tr), tr);
  await done(s, "image.png");
}
{
  const s = await open("evil.svg");
  check("svg: shown through <img> only", (await count(s.page, ".stage img")) === 1 && (await count(s.page, "svg, object, embed, iframe")) === 0);
  check("svg: image decoded", await s.page.locator(".stage img").evaluate((i) => i.complete && i.naturalWidth > 0));
  await done(s, "svg.png");
}
// Text, code, data
{
  const s = await open("code.py");
  check("py: highlighted", (await count(s.page, "pre .hljs-keyword")) >= 1);
  await done(s, "code.png");
}
{
  const s = await open("data.json");
  check("json: highlighted", (await count(s.page, "pre .hljs-attr")) >= 1);
  await done(s);
}
{
  const s = await open("notes.txt");
  const t = await text(s.page, "pre");
  check("txt: html shown as text", t.includes("<b>bukan html</b>") && (await count(s.page, "pre b")) === 0);
  await done(s);
}
// CSV
{
  const s = await open("data.csv");
  check("csv: rows rendered", (await count(s.page, "table.grid tbody tr")) === 3);
  check("csv: cells are text", (await count(s.page, "table.grid img")) === 0 && (await text(s.page, "table.grid")).includes("<img src=x"));
  await s.page.locator(".tools input").fill("mangga");
  await s.page.waitForTimeout(400);
  check("csv: search filters", (await s.page.locator("table.grid tbody tr:not([hidden])").count()) === 1);
  await done(s, "csv.png");
}
{
  const s = await open("big.csv", { settle: 1000 });
  check("big csv: capped at 5000 rows with notice", (await count(s.page, "table.grid tbody tr")) === 5000 && (await text(s.page, ".notice")).includes("5000"));
  await done(s);
}
// DOCX
{
  const s = await open("doc.docx", { settle: 1500 });
  const t = await text(s.page, ".docx-host");
  check("docx: content rendered", t.includes("Dokumen Uji DOCX") && t.includes("Kolom A"), t.slice(0, 100));
  check("docx: payload shown as text", t.includes("<script>") && (await count(s.page, ".docx-host script, .docx-host img[onerror]")) === 0);
  check("docx: no javascript: link", (await s.page.evaluate(() => [...document.querySelectorAll(".docx-host a")].some((a) => /^javascript:/i.test(a.getAttribute("href") || "")))) === false);
  await done(s, "docx.png");
}
// XLSX
{
  const s = await open("sheet.xlsx", { settle: 1000 });
  check("xlsx: table rendered", (await count(s.page, "table.grid tbody tr")) === 2);
  const t = await text(s.page, "table.grid");
  check("xlsx: html payload and formula text shown as text", t.includes("<img src=x") && (await count(s.page, "table.grid img")) === 0);
  await s.page.getByRole("tab", { name: "Lain" }).click();
  await s.page.waitForTimeout(200);
  check("xlsx: second sheet tab", (await text(s.page, "table.grid")).includes("Sheet kedua"));
  await done(s, "xlsx.png");
}

await browser.close();
console.log(results.join("\n"));
console.log(failed ? `\n${failed} FAILED` : "\nall smoke checks passed");
process.exit(failed ? 1 : 0);
