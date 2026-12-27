/**
 * Bending the line, moving the hour, and doing both without a mouse (scope 10.3).
 *
 * Dragging the route adds a via; dragging anything else pans. The seeded plan is a repaired
 * one, so what follows the via is a repair, and on a routed plan it is a re-route. Neither has a
 * router here: the test answers for it.
 */
import { expect, test } from "./harness";
import { seedArriveBy } from "./seed";

test("dragging the line adds a via where it was let go, and does not move the map", async ({ app }) => {
  await app.open();
  await app.withoutRepair();
  const at = await app.midOf(9);
  // `pixelOnRoute` leaves the pointer hovering, popup open, as a person's would be.
  const elsewhere = await app.cursorPixel(await app.midOf(14));
  const pixel = await app.pixelOnRoute(at);

  const jobs: string[] = [];
  app.page.on("request", (request) => {
    if (request.method() === "POST") jobs.push(new URL(request.url()).pathname);
  });
  await app.page.mouse.move(pixel.x, pixel.y);
  await app.page.mouse.down();
  await app.page.mouse.move(pixel.x + 10, pixel.y - 30, { steps: 4 });
  await expect(app.page.getByText("Let go where the route should pass through.")).toBeVisible();
  await app.write(() => app.page.mouse.up());

  const via = (await app.stored()).request.via;
  expect(via).toHaveLength(1);
  // About thirty pixels north of the point grabbed, so not the point on the line itself.
  const grabbed = (await app.stored()).route.points.reduce((best, point) =>
    Math.abs(point.cum_dist_m - at) < Math.abs(best.cum_dist_m - at) ? point : best,
  );
  expect(via[0].lat).toBeGreaterThan(grabbed.lat);
  expect(jobs).toEqual([`/api/plans/${app.planId}/via`]);

  const after = await app.cursorPixel(await app.midOf(14));
  expect(Math.abs(after.x - elsewhere.x)).toBeLessThan(2);
  expect(Math.abs(after.y - elsewhere.y)).toBeLessThan(2);
});

test("Escape puts a dragged line back", async ({ app }) => {
  await app.open();
  const pixel = await app.pixelOnRoute(app.midOf(9));
  await app.page.mouse.move(pixel.x, pixel.y);
  await app.page.mouse.down();
  await app.page.mouse.move(pixel.x, pixel.y - 40, { steps: 4 });
  await app.page.keyboard.press("Escape");
  await expect(app.page.getByText("Let go where the route should pass through.")).toHaveCount(0);
  await app.page.mouse.up();
  await app.page.waitForTimeout(500);
  expect((await app.stored()).request.via).toHaveLength(0);
});

test("on a routed plan the re-route follows the via, and the switch stops it", async ({ app }) => {
  // A start and an end are what make the plan routable; there is no router here, so the
  // re-route is answered by the test and only its being sent is asserted.
  const sent: string[] = [];
  await app.page.route(`**/api/plans/${app.planId}`, async (route) => {
    const response = await route.fetch();
    const plan = await response.json();
    const [first, last] = [plan.route.points[0], plan.route.points[plan.route.points.length - 1]];
    plan.request.start = { lat: first.lat, lon: first.lon };
    plan.request.end = { lat: last.lat, lon: last.lon };
    await route.fulfill({ response, json: plan });
  });
  await app.page.route(`**/api/plans/${app.planId}/reroute`, async (route) => {
    sent.push("reroute");
    await route.fulfill({ status: 503, json: { detail: "no router in this suite" } });
  });
  await app.open();

  const add = async () => {
    await app.page.getByRole("button", { name: "Add a via", exact: true }).click();
    const point = (await app.stored()).route.points[40];
    await app.page.getByLabel("Or type it, lat,lon").fill(`${point.lat},${point.lon}`);
    await app.page.getByRole("button", { name: "Use it" }).click();
  };
  await add();
  // The via is stored although the re-route after it was refused, and the refusal is shown.
  await expect(app.page.locator("div.error")).toContainText("no router in this suite");
  expect(sent).toEqual(["reroute"]);
  expect((await app.stored()).request.via).toHaveLength(1);

  await app.page.getByRole("checkbox", { name: /Re-route straight after/ }).uncheck();
  await app.write(add);
  expect((await app.stored()).request.via).toHaveLength(2);
  expect(sent).toEqual(["reroute"]);
});

test("on a repaired plan a point is dragged, Repair is pressed, and the line runs by it", async ({ app }) => {
  const { page } = app;
  await app.open();
  await app.withoutRepair();
  const sent: unknown[] = [];
  // The repair needs a router and is the API tests' (`test_repair_in_place.py`). What stands in
  // for it here is a real job on the same plan, which puts the way by the point in.
  await page.route(`**/api/plans/${app.planId}/repair`, async (route) => {
    sent.push(route.request().postDataJSON());
    const plan = await app.stored();
    const [via] = plan.request.via;
    const [from, to] = [plan.segments[8], plan.segments[11]];
    const at = (metres: number) => plan.route.points.find((point) => point.cum_dist_m >= metres)!;
    const [leaves, joins] = [at(from.cum_start_m), at(to.cum_start_m)];
    const response = await route.fetch({
      url: new URL(`/api/plans/${app.planId}/choose`, page.url()).href,
      postData: JSON.stringify({
        start_m: leaves.cum_dist_m,
        end_m: joins.cum_dist_m,
        alternative: [leaves, via, joins].map((point) => `${point.lat},${point.lon}`),
      }),
    });
    await route.fulfill({ response });
  });

  const pixel = await app.pixelOnRoute(app.midOf(9));
  const point = { x: pixel.x + 10, y: pixel.y - 30 };
  await page.mouse.move(pixel.x, pixel.y);
  await page.mouse.down();
  await page.mouse.move(point.x, point.y, { steps: 4 });
  await app.write(() => page.mouse.up());
  expect(sent).toEqual([]);
  expect(await app.probe(point, /^s\d{5}:/, 0), "the line is not there yet").toBeNull();

  await page.getByLabel("Minutes for the repair").fill("6");
  await app.write(() => page.getByRole("button", { name: "Repair", exact: true }).click());
  expect(sent).toEqual([{ minutes: 6 }]);
  expect(await app.probe(point, /^s\d{5}:/, 6), "the line drawn on the map runs by the point").not.toBeNull();

  // With the switch on, the repair follows a point by itself.
  await page.getByRole("checkbox", { name: "Repair straight after a via or an area" }).check();
  await page.getByRole("button", { name: "Add a via", exact: true }).click();
  const typed = (await app.stored()).route.points[60];
  await page.getByLabel("Or type it, lat,lon").fill(`${typed.lat},${typed.lon}`);
  // Answered, and not only sent: a test that ends inside the stand-in fails the next one.
  const answered = page.waitForResponse((response) => response.url().endsWith("/repair"));
  await page.getByRole("button", { name: "Use it" }).click();
  await answered;
  expect(sent).toHaveLength(2);
});

test("the slider says which hours would break a limit, before one is used", async ({ app }) => {
  seedArriveBy(app.planId, "09:00");
  await app.open();
  const said = app.page.locator(".start-slider > p.bad");
  await expect(said).toHaveCount(0);
  const slider = app.page.getByRole("slider", { name: "Start time" });
  await slider.focus();
  await slider.press("End");
  await expect(said).toHaveText("Finishes 88 min after 09:00, when you have to be done.");
  await expect(slider).toHaveAttribute("aria-valuetext", /10:00\. Finishes 88 min after/);
});

test("the slider shows what an hour would mean, and using it moves the plan's start", async ({ app }) => {
  await app.open();
  const before = await app.stored();
  const rows = before.results.find((result) => result.name === "start_time_optimizer")!.measurements;
  const hours = rows.map((row) => row.segment_id).filter((id) => id.startsWith("start@"));
  expect(hours.length, "the seeded plan should carry a sweep").toBeGreaterThan(2);

  const slider = app.page.getByRole("slider", { name: "Start time" });
  await slider.focus();
  await slider.press("End");
  const last = hours[hours.length - 1].slice("start@".length);
  await expect(app.page.locator(".slide .hour")).toHaveText(last);
  const peak = rows.find((row) => row.segment_id === `start@${last}`)!.values.peak_wbgt_c as number;
  await expect(app.page.locator(".start-slider .readout")).toContainText(`${peak.toFixed(1)} °C`);

  await app.write(() => app.page.getByRole("button", { name: `Start at ${last}` }).click());
  const after = await app.stored();
  expect(after.etas[0].slice(11, 16)).toBe(last);
  // Only what reads the clock was asked again; the line and its roads are as they were.
  await expect(app.page.locator("ol.events")).toContainText(/carried [1-9]/);
  expect(after.route.points).toEqual(before.route.points);
  await expect(app.page.getByText(`planned for ${last}`)).toBeVisible();
});

test("a stretch can be chosen and locked with the keyboard alone", async ({ app }) => {
  await app.open();
  await app.page.mouse.move(2, 2);
  const strip = app.page.getByRole("slider", { name: "Distance along the route" });
  await strip.focus();
  await strip.press("Home");
  await expect(app.page.locator("section.timeline header")).toContainText("cursor at 0.00 km");
  await strip.press("PageUp");
  await strip.press("Shift+PageUp");
  await strip.press("Shift+ArrowRight");
  await expect(strip).toHaveAttribute("aria-valuetext", /km\. ETA \d\d:\d\d, Elevation/);
  await expect(app.page.locator("section.edit-panel p.small").first()).toContainText(/s\d{5} to s\d{5} · 0\.20–0\.42 km/);

  const lock = app.page.getByRole("button", { name: "Lock", exact: true });
  await lock.focus();
  await app.write(() => lock.press("Enter"));
  expect((await app.stored()).request.locked).toHaveLength(1);
  await expect(app.page.getByText("Locked: 0.20–0.42 km")).toBeVisible();
});

test("the form sends a window, a loop and the rest as the request spells them", async ({ app }) => {
  await app.open();
  let body: Record<string, unknown> = {};
  await app.page.route("**/api/plans", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    body = route.request().postDataJSON();
    await route.fulfill({
      status: 422,
      json: { detail: [{ loc: ["body", "start_window"], msg: "Value error, the window ends before it begins" }] },
    });
  });
  const page = app.page;
  await page.getByLabel("From", { exact: true }).fill("37.7955,-122.3937");
  await page.getByLabel("Loop back to the start").check();
  await expect(page.getByLabel("To", { exact: true })).toHaveCount(0);
  await page.getByLabel("any time between").check();
  await page.getByLabel("Window from").fill("05:30");
  await page.getByLabel("Window to").fill("09:15");
  await page.getByText("More: distance, places, times").click();
  await page.getByLabel("Distance, km").fill("28-32");
  await page.getByLabel("Pass through, one a line").fill("37.78,-122.41\nstop:Embarcadero");
  await page.getByLabel("Stay off these streets").fill("Geary Blvd");
  await page.getByLabel("Arrive by").fill("11:00");
  await page.getByLabel("Not before").fill("05:00");
  const search = page.getByLabel("Minutes to search");
  await expect(search).toHaveAccessibleDescription(/1 to 10\. A run of 80 km or more often needs 6/);
  await search.fill("6");
  await page.getByRole("button", { name: "Plan", exact: true }).last().click();

  // The sentence inside the validation error, not "422 Unprocessable Entity".
  await expect(page.locator("div.error")).toHaveText("start_window: the window ends before it begins");
  expect(body).toMatchObject({
    loop: true,
    start_window: { earliest: "05:30", latest: "09:15" },
    target_km: "28-32",
    via: ["37.78,-122.41", "stop:Embarcadero"],
    avoid_names: ["Geary Blvd"],
    arrive_by: "11:00",
    earliest_start: "05:00",
    minutes: 6,
  });
  expect(body).not.toHaveProperty("start_time");
  expect(body).not.toHaveProperty("end");
});

test("a search longer than the server allows is refused in the server's own words", async ({ app }) => {
  await app.open();
  const page = app.page;
  await page.getByLabel("From", { exact: true }).fill("37.7955,-122.3937");
  await page.getByLabel("To", { exact: true }).fill("37.7715,-122.4686");
  await page.getByText("More: distance, places, times").click();
  await page.getByLabel("Minutes to search").fill("20");
  await page.getByRole("button", { name: "Plan", exact: true }).last().click();
  await expect(page.locator("div.error")).toHaveText("a plan may search for 1 to 10 minutes, not 20");
});

test.describe("on a phone", () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true });

  test("the map comes first, nothing runs off the side, and a tap selects and says why", async ({ app }) => {
    const { page } = app;
    await page.goto("/");
    await page.getByRole("button", { name: app.planId, exact: true }).tap();
    await expect(page.getByRole("heading", { name: "Edit this plan" })).toBeVisible();
    await page.waitForTimeout(800);

    const widths = await page.evaluate(() => [document.documentElement.scrollWidth, window.innerWidth]);
    expect(widths[0]).toBeLessThanOrEqual(widths[1]);
    const top = async (selector: string) => (await page.locator(selector).first().boundingBox())!.y;
    expect(await top(".map")).toBeLessThan(await top("section.timeline"));
    expect(await top("section.timeline")).toBeLessThan(await top(".edit-panel"));
    expect(await top(".edit-panel")).toBeLessThan(await top(".plan-form"));

    // A finger on the strip leaves its cursor there, which is how the map is asked where.
    const strip = (await page.locator("section.timeline svg").boundingBox())!;
    await page.locator("section.timeline svg").tap({ position: { x: strip.width / 2, y: 30 } });
    const marker = page.locator(".maplibregl-marker");
    await expect(marker).toHaveCount(1);
    await marker.scrollIntoViewIfNeeded();
    const pin = (await marker.boundingBox())!;
    await page.touchscreen.tap(pin.x + pin.width / 2, pin.y + pin.height + 1);
    await expect(page.locator("section.edit-panel p.small").first()).toContainText(/s\d{5} · /);
  });

  test("holding the line bends it, and moving at once pans instead", async ({ app }) => {
    const { page } = app;
    await page.goto("/");
    await page.getByRole("button", { name: app.planId, exact: true }).tap();
    await expect(page.locator("canvas.maplibregl-canvas")).toBeVisible();
    await page.waitForTimeout(800);

    // Playwright's touchscreen taps and nothing else, so the fingers go in through CDP.
    const cdp = await page.context().newCDPSession(page);
    const touch = (type: "touchStart" | "touchMove" | "touchEnd", at?: { x: number; y: number }) =>
      cdp.send("Input.dispatchTouchEvent", { type, touchPoints: at ? [at] : [] });
    const onLine = async () => {
      const strip = (await page.locator("section.timeline svg").boundingBox())!;
      await page.locator("section.timeline svg").tap({ position: { x: strip.width / 2, y: 30 } });
      const marker = page.locator(".maplibregl-marker");
      await marker.scrollIntoViewIfNeeded();
      const pin = (await marker.boundingBox())!;
      return { x: pin.x + pin.width / 2, y: pin.y + pin.height + 1 };
    };
    const hint = page.getByText("Let go where the route should pass through.");

    const first = await onLine();
    await touch("touchStart", first);
    await touch("touchMove", { x: first.x, y: first.y - 30 });
    await page.waitForTimeout(500);
    await expect(hint).toHaveCount(0);
    await touch("touchEnd");
    await page.waitForTimeout(500);
    expect((await app.stored()).request.via).toHaveLength(0);

    await app.withoutRepair();
    const second = await onLine();
    await touch("touchStart", second);
    await expect(hint).toBeVisible();
    await touch("touchMove", { x: second.x, y: second.y - 20 });
    await touch("touchMove", { x: second.x, y: second.y - 40 });
    await app.write(() => touch("touchEnd").then(() => undefined));
    expect((await app.stored()).request.via).toHaveLength(1);
  });
});
