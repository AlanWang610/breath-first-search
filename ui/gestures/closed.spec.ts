/** Closed ground on the line comes before everything else the page says (ADR 0097). */
import { expect, test } from "./harness";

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

test("a failed check is a warning, and how the plan was made has a place of its own", async ({ app }) => {
  const failed = "Failed check 9, the time limits: takes 15 min longer than the time budget.";
  const asked = "Avoid 'Nowhere Lane' was not honoured: no street called Nowhere Lane was found near this route.";
  const note = "step 8 skipped: no model is available to look at imagery";
  await app.page.route(`**/api/plans/${app.planId}`, async (route) => {
    const response = await route.fetch();
    const plan = await response.json();
    plan.warnings = [failed, asked];
    plan.pacing_caveats = ["No run this long was given."];
    plan.manifest = { ...plan.manifest, degradation: [note, note] };
    await route.fulfill({ response, json: plan });
  });
  await app.open();
  const panel = (name: string) =>
    app.page.locator("section.panel").filter({ has: app.page.getByRole("heading", { name, exact: true }) });
  await expect(panel("Warnings").locator("li").filter({ hasText: /Failed check|Nowhere|No run this/ })).toHaveText([
    failed,
    "No run this long was given.",
    asked,
  ]);
  await expect(panel("How this plan was made").locator("li")).toHaveText([note]);
});

test("a run over its time budget is said once, after the failed checks", async ({ app }) => {
  const failed = "Failed check 9, the time limits: exceeds the time budget by 13 min.";
  const flag = { segment_id: "route", kind: 1, tier: 0, severity: 1 };
  const over = { ...flag, scorer: "time_constraints", reason_code: "over_budget", detail: "takes 13 min longer than the time budget" };
  const flood = { ...flag, scorer: "hazards", reason_code: "flood_warning", detail: "Flood warning until 18:00" };
  await app.page.route(`**/api/plans/${app.planId}`, async (route) => {
    const response = await route.fetch();
    const plan = await response.json();
    plan.warnings = [failed, "This run got longer: 12.0 km."];
    plan.pacing_caveats = [];
    plan.results = [
      { name: "time_constraints", measurements: [], flags: [over] },
      { name: "hazards", measurements: [], flags: [flood] },
    ];
    await route.fulfill({ response, json: plan });
  });
  await app.open();
  const panel = app.page.locator("section.panel").filter({ has: app.page.getByRole("heading", { name: "Warnings" }) });
  await expect(panel.locator("li")).toContainText([failed, "Flood warning until 18:00", "This run got longer"]);
  await expect(panel.locator("li")).toHaveCount(3);
});
