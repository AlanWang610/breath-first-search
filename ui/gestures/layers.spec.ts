/**
 * What the map draws besides the route, and the strip under it (scope 10.3).
 *
 * The two overlays, the places and the dashed alternatives are canvas pixels, so nothing in
 * the DOM says they were drawn. The hover is what says it: `queryRenderedFeatures` reads the
 * rendered frame, so a popup that names a fountain is a fountain on the screen.
 */
import type { Page } from "@playwright/test";
import { seedAlternatives, seedAttempt, seedElevationGap, seedNight } from "./seed";
import { expect, test, type App } from "./harness";

/** The map as drawn, to tell one frame from another. */
async function mapPixels(page: Page): Promise<string> {
  return (await page.locator("canvas.maplibregl-canvas").screenshot()).toString("base64");
}

test("an overlay is off until asked for, and its key comes with it", async ({ app }) => {
  await app.open();
  const box = app.page.getByRole("checkbox", { name: "Traffic hostility" });
  // Scoped to the switches: the hover says "LTS 1" too, of the segment under it.
  const key = app.page.locator(".layers").getByText("LTS 1");
  await expect(box).not.toBeChecked();
  await expect(key).toHaveCount(0);

  await app.page.mouse.move(5, 5);
  const before = await mapPixels(app.page);
  await box.check();
  await expect(key).toBeVisible();
  await app.page.mouse.move(5, 5);
  // The band is on the canvas and not only its key in the panel.
  await expect.poll(async () => (await mapPixels(app.page)) === before).toBe(false);

  await app.page.getByRole("checkbox", { name: "Sun exposure" }).check();
  await expect(app.page.getByText("full sun")).toBeVisible();

  await box.uncheck();
  await expect(key).toHaveCount(0);
});

test("the hover gives every reason with its tier's colour, and the measurements", async ({ app }) => {
  await app.open();
  const plan = await app.stored();
  const counts = new Map<string, number>();
  for (const flag of plan.results.flatMap((result) => result.flags)) {
    counts.set(flag.segment_id, (counts.get(flag.segment_id) ?? 0) + 1);
  }
  const index = plan.segments.findIndex((segment, at) => at > 0 && (counts.get(segment.id) ?? 0) > 1);
  expect(index, "a seeded segment should carry two flags").toBeGreaterThan(0);

  await app.hoverReason(await app.pixelOnRoute(app.midOf(index)));
  const popup = app.page.locator(".maplibregl-popup-content");
  await expect(popup.locator(".reason-tier")).toHaveCount(counts.get(plan.segments[index].id)!);
  const tiers = ["rgb(209, 73, 91)", "rgb(232, 163, 61)", "rgb(74, 143, 194)"];
  const colour = await popup
    .locator(".reason-tier")
    .first()
    .evaluate((each) => getComputedStyle(each).backgroundColor);
  expect(tiers).toContain(colour);
});

test("a place is drawn where the plan says it is, and its switch takes it away", async ({ app }) => {
  await app.open();
  const place = (await app.stored()).waypoints.find((each) => each.kind === "water");
  expect(place, "the seeded plan should carry water").toBeDefined();

  const near = await app.cursorPixel(place!.cum_dist_m);
  const found = await app.probe(near, /Water/, 60);
  expect(found, "no water marker under the pointer").not.toBeNull();
  expect(found!.text).toMatch(/Water.* at \d+\.\d km/);

  await app.page.getByRole("checkbox", { name: /Water/ }).uncheck();
  // Polled, because MapLibre re-places icons in a worker in its own time, and from off the
  // map each time, because a pointer that has not moved asks nothing.
  await expect
    .poll(async () => {
      await app.page.mouse.move(5, 5);
      return (await app.hoverReason(found!.pixel)) ?? "";
    })
    .not.toMatch(/Water/);
});

test("other ways past a stretch are dashed lines with their deltas, and one can be used", async ({ app }) => {
  seedAlternatives(app.planId);
  await app.open();

  const label = app.page.getByRole("button", { name: /^B \+?.*km · safety −1 hard/ });
  await expect(label).toBeVisible();
  await label.click();
  const card = app.page.locator(".options li.active");
  await expect(card).toContainText("Scores better than the line it replaces.");
  // Picking it selects the stretch it replaces.
  await expect(app.page.locator("section.edit-panel p.small").first()).toContainText("km");

  const before = await app.stored();
  await app.write(() => app.page.getByRole("button", { name: "Use B and lock it" }).click());
  const after = await app.stored();
  const length = (plan: typeof after) => plan.route.points.slice(-1)[0].cum_dist_m;
  expect(length(after)).toBeGreaterThan(length(before) + 10);
  expect(after.request.locked).toHaveLength(1);
  // They were for a line that is gone, so they are gone too, and the panel says so.
  await expect(app.page.getByText("the line has changed since these were found")).toBeVisible();
  await expect(app.page.locator(".option-label")).toHaveCount(0);
});

test("a line the planner passed over is on the map, and can be switched off", async ({ app }) => {
  seedAttempt(app.planId);
  await app.open();
  const row = app.page.locator(".options > li");
  await expect(row).toHaveCount(1);
  await expect(row).toContainText("passed over");
  // By its try and its letter, as the sheet names it: a bare C is a line somebody asked for.
  await expect(row.getByRole("button").first()).toHaveText(/^1C ·/);
  // Its length is what the splice will add, from where it leaves the line to where it rejoins.
  await expect(row).toContainText(/\+0\.\d\d km · safety \+1 hard, \+0\.90/);

  // One at a time gets a label: every round's lines at once would bury the route.
  await expect(app.page.locator(".option-label")).toHaveCount(0);
  await row.getByRole("button").first().click();
  await expect(app.page.locator(".option-label")).toHaveCount(1);

  await app.page.getByRole("checkbox", { name: /Lines passed over/ }).uncheck();
  await expect(row).toHaveCount(0);
});

test("using a passed-over line gives the length its card says", async ({ app }) => {
  seedAttempt(app.planId);
  await app.open();
  const row = app.page.locator(".options > li");
  const said = Number(/([+−]\d+\.\d+) km ·/.exec((await row.textContent())!)![1].replace("−", "-"));
  await row.getByRole("button").first().click();

  const length = async () => (await app.stored()).route.points.slice(-1)[0].cum_dist_m;
  const before = await length();
  await app.write(() => app.page.getByRole("button", { name: "Use 1C anyway and lock it" }).click());
  expect(Math.abs((await length()) - before - said * 1000)).toBeLessThan(10);
});

test("a plan opened while map tiles are still coming is drawn all the same", async ({ app }) => {
  // Tiles that never arrive: the slowest server there is.
  let asked = 0;
  await app.page.route("**/slow-tiles/**", () => void (asked += 1));
  await app.page.route("**/api/basemap", (route) =>
    route.fulfill({
      json: { provider: "slow", tiles: ["http://127.0.0.1/slow-tiles/{z}/{x}/{y}.png"], tile_size: 256, attribution: "" },
    }),
  );
  await app.page.goto("/");
  await expect.poll(() => asked).toBeGreaterThan(0);
  await app.switchTo();
  // Which reads the rendered frame, so it only answers for a route that is on it.
  await app.pixelOnRoute(await app.midOf(9));
});

for (const width of [1280, 390]) {
  test(`every key and tick beside the strip can be read at ${width} px`, async ({ app }) => {
    seedNight(app.planId);
    await app.page.setViewportSize({ width, height: 844 });
    await app.page.goto("/");
    await app.switchTo();
    const strip = app.page.locator("section.timeline .strip");
    await expect(strip.getByText("dark, unknown")).toBeVisible();

    const cut = await strip.locator(".lane-labels > div").evaluateAll((lanes) =>
      lanes.flatMap((lane) =>
        lane.scrollHeight > lane.clientHeight || lane.scrollWidth > lane.clientWidth ? [lane.textContent] : [],
      ),
    );
    expect(cut, "labels that run out of their lane").toEqual([]);

    const axes = await strip.locator(".axis").evaluateAll((all) =>
      all.map((axis) =>
        [...axis.querySelectorAll("span")].map((tick) => {
          const { left, right } = tick.getBoundingClientRect();
          return { text: tick.textContent, left, right };
        }),
      ),
    );
    expect(axes).toHaveLength(2);
    for (const ticks of axes) {
      expect(ticks.length).toBeGreaterThan(1);
      for (let index = 1; index < ticks.length; index += 1) {
        const [before, after] = [ticks[index - 1], ticks[index]];
        expect(after.left, `${before.text} runs into ${after.text}`).toBeGreaterThan(before.right + 2);
      }
    }
  });
}

/** The strip's readout as a map from label to value. */
async function readout(app: App): Promise<Record<string, string>> {
  return app.page.locator("section.timeline .readout").evaluate((list) =>
    Object.fromEntries(
      [...list.querySelectorAll("div")].map((row) => [
        row.querySelector("dt")!.textContent!,
        row.querySelector("dd")!.textContent!,
      ]),
    ),
  );
}

test("the strip reads out every series at the cursor", async ({ app }) => {
  await app.open();
  const plan = await app.stored();
  const index = 9;
  const at = await app.midOf(index);
  await app.cursorPixel(at);

  const values = (name: string) =>
    plan.results
      .find((result) => result.name === name)!
      .measurements.find((row) => row.segment_id === plan.segments[index].id)!.values;
  const said = await readout(app);
  expect(said["WBGT"]).toBe(`${(values("heat_stress").wbgt_c as number).toFixed(1)} °C`);
  expect(said["Shade"]).toBe(`${Math.round((values("sun_exposure").shaded_fraction as number) * 100)}%`);
  expect(said["ETA"]).toMatch(/^07:\d\d$/);
  expect(said["Next water"]).toMatch(/^(\d+ min on|none ahead)$/);
  expect(said["Light"]).toMatch(/day|twilight|dark/);
  for (const lane of ["Elevation", "Heat", "Shade", "Next stop", "Light"]) {
    await expect(app.page.locator(".lane-labels strong", { hasText: lane })).toBeVisible();
  }
});

test("dragging along the strip selects that stretch", async ({ app }) => {
  await app.open();
  const strip = (await app.page.locator("section.timeline svg").boundingBox())!;
  const y = strip.y + 40;
  await app.page.mouse.move(strip.x + strip.width * 0.25, y);
  await app.page.mouse.down();
  await app.page.mouse.move(strip.x + strip.width * 0.4, y, { steps: 4 });
  await app.page.mouse.move(strip.x + strip.width * 0.5, y, { steps: 4 });
  await app.page.mouse.up();

  const total = (await app.stored()).route.points.slice(-1)[0].cum_dist_m;
  const km = (share: number) => ((total * share) / 1000).toFixed(2);
  await expect(app.page.locator("section.edit-panel p.small").first()).toContainText(`${km(0.25)}–${km(0.5)} km`);
});

test("a stretch with no heights is a break in the profile, and is named in both places", async ({ app }) => {
  seedElevationGap(app.planId);
  await app.open();
  // One polyline per run of measured points. Filtering the nulls out and drawing through the
  // rest puts a straight line across the gap, and on this chart that reads as flat ground.
  await expect(app.page.locator("section.timeline svg polyline")).toHaveCount(2);
  await expect(app.page.locator("section.timeline")).toContainText(/km of this line has no elevation reading/);
  // Counted in points on the map and in kilometres under the chart: different questions.
  await expect(app.page.getByText(/point\(s\) on this line have no elevation reading/)).toBeVisible();
  await app.cursorPixel(await app.midOf(10));
  expect((await readout(app))["Elevation"]).toBe("not measured");
});
