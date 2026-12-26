/**
 * A run of 55 km seen whole, at a desk and on a phone (acceptance #160).
 *
 * The first real long plan opened as a string of icons with no route and no flag to be seen
 * under them, on a map framed for a taller box than it was shown in. Every seeded plan before
 * this one was 4 km long, where neither happens. What is on the canvas is read from its pixels,
 * because a hover would find the line under an icon that hides it.
 */
import type { Page } from "@playwright/test";
import { seedLong, SHORT_CROSSING } from "./seed";
import { expect, test } from "./harness";

const SIZES = [
  { width: 1280, height: 900 },
  { width: 390, height: 844 },
];

interface Seen {
  height: number;
  /** Pixels of the line in any of its colours, by row from the top. */
  rows: number[];
  /** The rows that hold a safety flag's red. */
  red: number[];
}

/** The line as drawn. The seeded run goes due north, so a row of pixels is a distance along it. */
async function seen(page: Page): Promise<Seen> {
  const shot = await page.locator("canvas.maplibregl-canvas").screenshot();
  return page.evaluate(async (png) => {
    const image = new Image();
    image.src = `data:image/png;base64,${png}`;
    await image.decode();
    const canvas = document.createElement("canvas");
    [canvas.width, canvas.height] = [image.width, image.height];
    const pen = canvas.getContext("2d")!;
    pen.drawImage(image, 0, 0);
    // The middle of the box: the buttons in its corners are not the map.
    const left = Math.round(image.width / 2) - 20;
    const { data } = pen.getImageData(left, 0, 40, image.height);
    const colours = { safety: [209, 73, 91], heat: [232, 163, 61], comfort: [74, 143, 194], clear: [195, 206, 216] };
    const out = { height: image.height, rows: [] as number[], red: [] as number[] };
    for (let y = 0; y < image.height; y += 1) {
      let [any, red] = [0, 0];
      for (let x = 0; x < 40; x += 1) {
        const at = (y * 40 + x) * 4;
        const is = (colour: number[]) => colour.every((value, i) => Math.abs(value - data[at + i]) < 14);
        if (Object.values(colours).some(is)) any += 1;
        if (is(colours.safety)) red += 1;
      }
      out.rows.push(any);
      if (red > 0) out.red.push(y);
    }
    return out;
  }, shot.toString("base64"));
}

const total = (rows: number[]) => rows.reduce((sum, each) => sum + each, 0);

for (const size of SIZES) {
  test(`a long run seen whole shows its line, its flags and all of itself at ${size.width} px`, async ({ app }) => {
    seedLong(app.planId);
    const { page } = app;
    await page.setViewportSize(size);
    await page.goto("/");
    await app.switchTo();
    await expect.poll(async () => total((await seen(page)).rows)).toBeGreaterThan(200);

    // All of it is on the map, with nothing pressed and nothing opened before it.
    const drawn = await seen(page);
    const lined = drawn.rows.flatMap((count, y) => (count > 0 ? [y] : []));
    const [top, bottom] = [lined[0], lined[lined.length - 1]];
    expect(top, "the finish is off the top, or framed for another box").toBeGreaterThan(35);
    expect(top).toBeLessThan(60);
    expect(drawn.height - bottom, "the start is off the bottom").toBeGreaterThan(35);
    // And it is one line, with no hole where a segment was too short to draw. A row where one
    // colour meets the next is neither of them.
    expect(Math.max(...lined.slice(1).map((row, index) => row - lined[index]))).toBeLessThanOrEqual(3);

    // A dangerous crossing of a few metres, between two stretches with nothing wrong.
    const plan = await app.stored();
    const crossing = plan.route.points[(plan.segments[SHORT_CROSSING] as unknown as { start_idx: number }).start_idx];
    const [south, north] = [plan.route.points[0].lat, plan.route.points[plan.route.points.length - 1].lat];
    const y = bottom - ((crossing.lat - south) / (north - south)) * (bottom - top);
    expect(drawn.red.some((row) => Math.abs(row - y) <= 4), `no red near row ${Math.round(y)}`).toBe(true);

    // Four hundred places take none of it away.
    for (const box of await page.locator(".layers .layer-row").last().getByRole("checkbox").all()) {
      await box.uncheck();
    }
    await expect.poll(async () => total((await seen(page)).rows)).toBeGreaterThan(200);
    await page.waitForTimeout(500);
    const bare = await seen(page);
    expect(total(drawn.rows)).toBeGreaterThan(0.97 * total(bare.rows));
  });
}

test("a map nobody has moved is fitted again when its box changes, and a moved one is left", async ({ app }) => {
  seedLong(app.planId);
  const { page } = app;
  await page.goto("/");
  await app.switchTo();
  const extent = async () => {
    const { rows, height } = await seen(page);
    const lined = rows.flatMap((count, y) => (count > 0 ? [y] : []));
    return { top: lined[0] ?? -1, bottom: height - (lined[lined.length - 1] ?? height) };
  };
  // The map is taller before a plan opens than after, and it was framed for the taller one.
  await expect.poll(async () => (await extent()).top, "framed for another box").toBeGreaterThan(35);
  await expect.poll(async () => (await extent()).bottom, "framed for another box").toBeGreaterThan(35);

  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(async () => (await extent()).top).toBeGreaterThan(35);
  await expect.poll(async () => (await extent()).top).toBeLessThan(60);

  await page.getByRole("button", { name: "Zoom in" }).click();
  await expect.poll(async () => (await extent()).top).toBeLessThan(5);
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.waitForTimeout(700);
  expect((await extent()).top, "the zoom was thrown away").toBeLessThan(5);

  // A wheel's zoom too: MapLibre starts a slow notch from a timer, with no event of a person's.
  await page.getByRole("button", { name: "Fit to route" }).click();
  await expect.poll(async () => (await extent()).top).toBeGreaterThan(35);
  await page.locator("canvas.maplibregl-canvas").hover();
  for (let notch = 0; notch < 5; notch += 1) {
    await page.mouse.wheel(0, -100);
    await page.waitForTimeout(600);
  }
  await expect.poll(async () => (await extent()).top).toBeLessThan(5);
  await page.waitForTimeout(500);
  await page.setViewportSize({ width: 1270, height: 900 });
  await page.waitForTimeout(700);
  expect((await extent()).top, "the wheel's zoom was thrown away").toBeLessThan(5);
});
