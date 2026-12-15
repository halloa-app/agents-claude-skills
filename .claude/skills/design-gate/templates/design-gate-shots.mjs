#!/usr/bin/env node
// Screenshots for the design gate (Iris, CLAUDE.md step 13b): every route the PR touches, at the
// widths and directions that matter, so Iris can put each one next to its canvas board.
//
//   node scripts/design-gate-shots.mjs --base http://localhost:3200 --routes /org,/org/sign-in \
//        [--locales en,he] [--widths 390,1440] [--flags new_business_platform] [--out design-gate-shots] \
//        [--board-html design/boards/V131.html]
//
// --base     a running app: local `PORTAL_E2E_MOCKS=1 pnpm dev` for the PR head, or a staging host
//            (portal-staging needs a Vercel share link: the Vercel MCP get_access_to_vercel_url gives
//            one; pass it with --share <token>).
// --flags    e2e flag cookie for local mock runs (cookie `halloa_e2e_flags`, PORTAL_E2E_MOCKS only).
// --mock-sign-in  sign in first through the mock BFF's OTP route (PORTAL_E2E_MOCKS only, code
//            123456, a throwaway e2e.halloa.invalid address), for pages behind sign-in.
// --board-html  also render exported board files (design/boards/*.html) into the same folder, so
//            the build and the board sit side by side as <route>__<locale>__<width>.png and
//            board__<V>.png.
// Locale prefix: en has none, the others are /<locale>/<route>. he and ar are RTL.
// Writes PNGs plus shots.json (route, locale, width, file, final URL, HTTP status, console errors).
import { mkdirSync, writeFileSync, existsSync } from "node:fs";
import { createRequire } from "node:module";
import { join, resolve, basename } from "node:path";

const require = createRequire(join(process.cwd(), "apps/portal/package.json"));
let chromium;
try { ({ chromium } = require("@playwright/test")); } catch { ({ chromium } = require("playwright")); }

const arg = (name, dflt) => {
  const i = process.argv.indexOf(`--${name}`);
  return i > -1 ? process.argv[i + 1] : dflt;
};
const base = arg("base");
const routes = (arg("routes", "") || "").split(",").filter(Boolean);
const boardFiles = (arg("board-html", "") || "").split(",").filter(Boolean);
if (!base && !boardFiles.length) {
  console.error("usage: --base <url> --routes /a,/b  (or --board-html file1,file2)");
  process.exit(2);
}
const locales = arg("locales", "en,he").split(",");
const widths = arg("widths", "390,1440").split(",").map(Number);
const flags = arg("flags", "");
const share = arg("share", "");
const out = resolve(arg("out", "design-gate-shots"));
const mockSignIn = process.argv.includes("--mock-sign-in");
mkdirSync(out, { recursive: true });

// PW_CHROMIUM: a preinstalled Chromium when the pinned Playwright has no browser of its own.
const browser = await chromium.launch(process.env.PW_CHROMIUM ? { executablePath: process.env.PW_CHROMIUM } : {});
const results = [];
const safe = (s) => s.replace(/[^a-z0-9]+/gi, "-").replace(/^-|-$/g, "") || "root";

// One fresh context per width x locale: the locale cookie of one run must not redirect the next.
for (const width of widths) for (const locale of locales) {
  const ctx = await browser.newContext({ viewport: { width, height: width < 768 ? 844 : 1000 }, deviceScaleFactor: 1, reducedMotion: "reduce" });
  if (base && flags) {
    const u = new URL(base);
    await ctx.addCookies([{ name: "halloa_e2e_flags", value: flags, domain: u.hostname, path: "/" }]);
  }
  if (base && mockSignIn) {
    const p = await ctx.newPage();
    await p.goto(new URL("/sign-in", base).toString());
    const status = await p.evaluate(async (email) => {
      const csrf = document.cookie.match(/(?:^|;\s*)halloa_csrf=([^;]+)/)?.[1];
      const res = await fetch("/api/auth/otp/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...(csrf ? { "X-Halloa-Csrf": decodeURIComponent(csrf) } : {}) },
        body: JSON.stringify({ email, code: "123456" }),
        credentials: "same-origin",
      });
      return res.status;
    }, `design-gate-${Date.now()}@e2e.halloa.invalid`);
    if (status !== 200) console.error(`mock sign-in failed: HTTP ${status}`);
    await p.close();
  }
  {
    for (const route of routes) {
      const page = await ctx.newPage();
      const errors = [];
      page.on("console", (m) => m.type() === "error" && !/eval\(\) is not supported/.test(m.text()) && errors.push(m.text().slice(0, 300)));
      const path = locale === "en" ? route : `/${locale}${route === "/" ? "" : route}`;
      const url = new URL(path, base);
      if (share) url.searchParams.set("_vercel_share", share);
      const resp = await page.goto(url.toString(), { waitUntil: "networkidle" }).catch((e) => ({ status: () => `error ${e.message}` }));
      await page.evaluate(() => document.fonts && document.fonts.ready).catch(() => {});
      const file = `${safe(route)}__${locale}__${width}.png`;
      await page.screenshot({ path: join(out, file), fullPage: true, animations: "disabled" });
      const finalUrl = page.url().replace(/_vercel_share=[^&]+/, "_vercel_share=REDACTED");
      results.push({ route, locale, width, file, url: finalUrl, status: resp?.status?.(), redirected: new URL(page.url()).pathname !== url.pathname, consoleErrors: errors });
      await page.close();
    }
  }
  await ctx.close();
}

for (const f of boardFiles) {
  const abs = resolve(f);
  if (!existsSync(abs)) { console.error(`missing board file ${f}`); continue; }
  const page = await browser.newPage({ viewport: { width: 1600, height: 1200 } });
  await page.goto(`file://${abs}`, { waitUntil: "load" });
  const file = `board__${basename(f).replace(/\.html?$/, "")}.png`;
  await page.screenshot({ path: join(out, file), fullPage: true });
  results.push({ board: f, file });
  await page.close();
}

await browser.close();
writeFileSync(join(out, "shots.json"), JSON.stringify(results, null, 2));
const redirected = results.filter((r) => r.redirected);
console.log(`${results.length} screenshots in ${out}${redirected.length ? `; ${redirected.length} redirected away from the route (flag off or signed out?)` : ""}`);
