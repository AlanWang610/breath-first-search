/**
 * The plan sheet's embedded map, opened from disk (scope 9, ADR 0082).
 *
 * `tests/unit/test_export_html.py` asserts that everything this project writes into the file
 * names no server. It cannot say that of the megabyte of MapLibre beside it, whose comments
 * and error messages are full of URLs, so what the library *does* is asserted here: the file
 * is opened over `file://` and the requests are counted.
 *
 * It needs none of the server the rest of this directory drives. It is here because this is
 * where the browser is.
 */
import { expect, test } from "@playwright/test";
import { execFileSync } from "node:child_process";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { WORK_DIR } from "./playwright.config";
import { REPO_ROOT, SEED_DIR } from "./seed";

const SHEET = path.join(WORK_DIR, "sheet.html");

test.beforeAll(() => {
  const plan = path.join(SEED_DIR, "synthetic-hazards", "plan.json");
  execFileSync("uv", ["run", "longrun", "export", plan, "--html", "--out", SHEET], {
    cwd: REPO_ROOT,
    stdio: "pipe",
    shell: process.platform === "win32",
  });
});

test("the map draws from the file alone, and replaces the drawing", async ({ page }) => {
  const asked: string[] = [];
  page.on("request", (request) => asked.push(request.url()));
  await page.goto(pathToFileURL(SHEET).href);

  await expect(page.locator("#map.ready canvas.maplibregl-canvas")).toBeVisible();
  await expect(page.locator("#route-svg")).toBeHidden();
  // A `blob:` is MapLibre's own worker, made from the text already in the page.
  expect(asked.filter((url) => !/^(file|blob):/.test(url))).toEqual([]);

  await page.emulateMedia({ media: "print" });
  await expect(page.locator("#route-svg")).toBeVisible();
});

test("without scripts the drawing is the map", async ({ browser }) => {
  const context = await browser.newContext({ javaScriptEnabled: false });
  const page = await context.newPage();
  await page.goto(pathToFileURL(SHEET).href);
  await expect(page.locator("#route-svg")).toBeVisible();
  await expect(page.locator("#map")).toBeHidden();
  await expect(page.locator("label.switch")).toBeHidden();
  await context.close();
});

test("without WebGL the drawing stays", async ({ page }) => {
  await page.addInitScript(() => {
    HTMLCanvasElement.prototype.getContext = () => null;
  });
  await page.goto(pathToFileURL(SHEET).href);
  await expect(page.locator("#route-svg")).toBeVisible();
  await expect(page.locator("#map")).toBeHidden();
});

test("a phone does not have to scroll sideways", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(pathToFileURL(SHEET).href);
  await expect(page.locator("#map.ready canvas.maplibregl-canvas")).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
