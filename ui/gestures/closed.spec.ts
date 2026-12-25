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
