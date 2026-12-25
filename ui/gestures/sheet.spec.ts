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
import { readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { WORK_DIR } from "./playwright.config";
import { REPO_ROOT, SEED_DIR } from "./seed";

const SHEET = path.join(WORK_DIR, "sheet.html");

function exportSheet(plan: string, sheet: string): void {
  execFileSync("uv", ["run", "longrun", "export", plan, "--html", "--out", sheet], {
    cwd: REPO_ROOT,
    stdio: "pipe",
    shell: process.platform === "win32",
  });
}

test.beforeAll(() => {
  exportSheet(path.join(SEED_DIR, "synthetic-hazards", "plan.json"), SHEET);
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

test("a stretch nobody could verify is dashed on the live map, and says so", async ({ page }) => {
  // Neither flagged nor clear (ADR 0096), so nothing that draws the flags would show it.
  const plan = JSON.parse(
    readFileSync(path.join(SEED_DIR, "synthetic-hazards", "plan.json"), "utf-8"),
  );
  const flagged = new Set(
    plan.residual_flags.map((f: { segment_id: string }) => f.segment_id),
  );
  const legality = plan.results.find((r: { name: string }) => r.name === "legality");
  const doubted = legality.measurements.find(
    (m: { segment_id: string }) => m.segment_id.startsWith("s0") && !flagged.has(m.segment_id),
  );
  doubted.values.unverified = "foot_prohibited";
  const stored = path.join(WORK_DIR, "doubted.json");
  const sheet = path.join(WORK_DIR, "doubted.html");
  writeFileSync(stored, JSON.stringify(plan));
  exportSheet(stored, sheet);

  // The page keeps its map to itself, so the class that makes it is watched instead.
  await page.addInitScript(() => {
    let held: any;
    Object.defineProperty(window, "maplibregl", {
      get: () => held,
      set: (library) => {
        held = {
          ...library,
          Map: class extends library.Map {
            constructor(options: any) {
              super(options);
              (window as any).drawn = this;
            }
          },
        };
      },
    });
  });
  await page.goto(pathToFileURL(sheet).href);
  await expect(page.locator("#map.ready canvas.maplibregl-canvas")).toBeVisible();
  const found = await page.waitForFunction(() => {
    const map = (window as any).drawn;
    const features = map.getLayer("unverified")
      ? map.queryRenderedFeatures({ layers: ["unverified"] })
      : [];
    return features.length
      ? {
          text: features[0].properties.text,
          dashes: map.getPaintProperty("unverified", "line-dasharray"),
        }
      : null;
  });
  const { text, dashes } = (await found.jsonValue())!;
  expect(text).toContain(`${doubted.segment_id}: legality, unverified`);
  expect(dashes).toHaveLength(2);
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

test("closed ground is said above the map, and before the other warnings", async ({ app }) => {
  const said = "DO NOT RUN THIS LINE AS IT IS. Part of it is closed to people on foot: km 1.0 to 2.0. Why: motorway.";
  await app.page.route(`**/api/plans/${app.planId}`, async (route) => {
    const response = await route.fetch();
    const plan = await response.json();
    plan.warnings = ["This run got longer: 12.0 km.", said];
    plan.pacing_caveats = ["No run this long was given."];
    await route.fulfill({ response, json: plan });
  });
  await app.open();
  const banner = app.page.getByRole("alert").filter({ hasText: "DO NOT RUN" });
  await expect(banner).toHaveText(said);
  const [top, map] = [await banner.boundingBox(), await app.page.locator("canvas.maplibregl-canvas").boundingBox()];
  expect(top!.y + top!.height).toBeLessThanOrEqual(map!.y);
  const panel = app.page.locator("section.panel").filter({ has: app.page.getByRole("heading", { name: "Warnings" }) });
  await expect(panel.locator("li").filter({ hasText: /DO NOT RUN|got longer|No run this long/ })).toHaveText([
    said,
    "No run this long was given.",
    "This run got longer: 12.0 km.",
  ]);
});
