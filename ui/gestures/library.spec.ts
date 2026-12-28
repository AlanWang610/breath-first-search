/**
 * The chat pane, the preference panel, the plan list and the region panel (scope 10.3).
 *
 * As everywhere in this suite the witness is the server's state read back after the click.
 * For the chat pane that includes reading it *before* the click: a message that changed
 * something on its own would look right on the page and be the one thing ADR 0086 forbids.
 */
import { mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { PROFILE_PATH } from "./playwright.config";
import { expect, test } from "./harness";
import type { App } from "./harness";
import type { Locator } from "@playwright/test";

const chat = (app: App): Locator => app.page.locator("section.chat");

async function say(app: App, text: string): Promise<void> {
  const answered = app.page.waitForResponse((r) => r.url().endsWith("/messages"));
  await chat(app).getByLabel("Message").fill(text);
  await chat(app).getByRole("button", { name: "Send" }).click();
  await answered;
}

async function profile(app: App): Promise<Record<string, { value: unknown; provenance: string }>> {
  return (await app.page.request.get("/api/profile")).json();
}

test("with no key the pane says so, and explains a flag all the same", async ({ app }) => {
  await app.open();
  await expect(chat(app).locator(".chat-note")).toContainText("ANTHROPIC_API_KEY is not set");

  await app.selectSegment(9);
  await say(app, "why is this flagged?");
  const id = await app.segmentId(9);
  await expect(chat(app).getByRole("log")).toContainText(id);

  await say(app, "explain");
  const link = chat(app).locator(".chat-line.planner").last().getByRole("button").first();
  const named = (await link.textContent())!;
  await link.click();
  await expect(chat(app)).toContainText(`“this” is ${named}`);
});

for (const along of [true, false]) {
  const what = along ? "the repair follows it" : "nothing is repaired where the line is off it";
  test(`a street to avoid is kept on a line of the runner's own, and ${what}`, async ({ app }) => {
    const { page } = app;
    await app.open();
    // The repair needs a router and is the API tests'. What stands in for it is another job on the plan.
    let repairs = 0;
    await page.route(`**/api/plans/${app.planId}/repair`, async (route) => {
      repairs += 1;
      const response = await route.fetch({
        url: new URL(`/api/plans/${app.planId}/unlock`, page.url()).href,
        postData: JSON.stringify({ start_m: 0, end_m: 100 }),
      });
      await route.fulfill({ response });
    });
    // No named street of this fixture runs along the line. The server's own answer is in test_doors.py.
    let asked = 0;
    await page.route(`**/api/plans/${app.planId}`, async (route) => {
      const response = await route.fetch();
      const plan = await response.json();
      for (const check of plan.verify?.results ?? [])
        if (along && check.name === "off_avoided_ground") check.status = "failed";
      asked += 1;
      await route.fulfill({ response, json: plan });
    });
    await say(app, "avoid Hard Crossing Ave");
    await expect(chat(app).locator(".proposal")).toContainText("the next repair takes it off that ground");
    expect((await app.stored()).request.avoid_names).toEqual([]);

    const before = asked;
    await app.write(() => chat(app).getByRole("button", { name: "Avoid it" }).click());
    await expect.poll(async () => (await app.stored()).request.avoid_names).toEqual(["Hard Crossing Ave"]);
    if (along) await expect.poll(() => repairs).toBe(1);
    // Asked by the page for itself and by the edit, which then knows what follows.
    else await expect.poll(() => asked).toBeGreaterThanOrEqual(before + 2);
    await expect(chat(app).getByRole("textbox")).toBeEnabled();
    expect(repairs).toBe(along ? 1 : 0);
  });
}

test("a message changes nothing until its button is pressed", async ({ app }) => {
  await app.open();
  await say(app, "lock segment 9");

  await expect(chat(app).locator(".proposal")).toContainText("no reroute will move it");
  expect((await app.stored()).request.locked).toEqual([]);

  await app.write(() => chat(app).getByRole("button", { name: "Lock it" }).click());
  const [lock] = (await app.stored()).request.locked;
  expect(lock.source).toBe("user");
});

test("I don't mind sun when it's cool is saved only on Save, as stated", async ({ app }) => {
  await app.open();
  await say(app, "set sun.cool to 0.4");
  await expect(chat(app).locator(".proposal")).toContainText("cool 0 -> 0.4");
  expect((await profile(app)).sun.provenance).toBe("default");

  await chat(app).getByRole("button", { name: "Save to my profile" }).click();
  await expect(chat(app)).toContainText("saved to your profile");
  const saved = (await profile(app)).sun;
  expect(saved.provenance).toBe("stated");
  // The panel below shows what the chat saved.
  const row = app.page.getByRole("form", { name: "Sun" });
  await expect(row.locator(".prov")).toHaveText("stated");
  await expect(row.getByLabel("when it is cool")).toHaveValue("0.4");

  await say(app, "I don't mind sun when it's cool");
  await chat(app).getByRole("button", { name: "Save to my profile" }).click();
  await expect(row.getByLabel("when it is cool")).toHaveValue("0");
});

test("a preference is edited in place, and a floor refuses in the server's words", async ({
  app,
}) => {
  await app.open();
  const water = app.page.getByRole("form", { name: "Water", exact: true });
  const at = water.getByLabel("at most (min)");

  await at.fill("500");
  await water.getByRole("button", { name: "Save as stated" }).click();
  await expect(water.getByRole("alert")).toContainText("hard dry-gap floor");
  expect((await profile(app)).water_gap_max_min.provenance).not.toBe("stated");

  await at.fill("45");
  await water.getByRole("button", { name: "Save as stated" }).click();
  await expect(water.locator(".prov")).toHaveText("stated");
  expect(readFileSync(PROFILE_PATH, "utf-8")).toContain("water_gap_max_min");

  // The plan keeps the profile it was scored with until somebody asks otherwise.
  await expect(app.page.locator(".differs")).toContainText("Water");
  await app.write(() =>
    app.page.getByRole("button", { name: "Re-score with my preferences" }).click(),
  );
  const stored = (await app.stored()) as unknown as {
    profile: Record<string, { value: unknown }>;
  };
  expect(stored.profile.water_gap_max_min.value).toBe(45);
  await expect(app.page.locator(".differs")).toHaveCount(0);
});

test("a preference one of the runner's own floors is stricter than says what plans use", async ({
  app,
}) => {
  const floors = path.join(path.dirname(PROFILE_PATH), "floors.yaml");
  mkdirSync(path.dirname(PROFILE_PATH), { recursive: true });
  writeFileSync(floors, "dry_gap_hard_min: 40\n");
  try {
    await app.open();
    const water = app.page.getByRole("form", { name: "Water", exact: true });
    await water.getByLabel("at most (min)").fill("70");
    await water.getByRole("button", { name: "Save as stated" }).click();
    await expect(water.getByRole("status")).toContainText("plans use 40, not 70");
    await water.getByLabel("at most (min)").fill("35");
    await expect(water.getByRole("status")).toHaveCount(0);
  } finally {
    rmSync(floors);
  }
});

test("saving one preference leaves what is typed in another", async ({ app }) => {
  await app.open();
  const row = (name: string) => app.page.getByRole("form", { name, exact: true });
  await row("Sun").getByLabel("when it is hot").fill("-0.7");

  await row("Water").getByLabel("at most (min)").fill("50");
  await row("Water").getByRole("button", { name: "Save as stated" }).click();
  await expect(row("Water").locator(".prov")).toHaveText("stated");
  await expect(row("Water").getByRole("button", { name: "Save as stated" })).toHaveCount(0);

  await expect(row("Sun").getByLabel("when it is hot")).toHaveValue("-0.7");
  await expect(row("Sun").getByRole("button", { name: "Save as stated" })).toBeVisible();
});

test("how strongly a surface is wanted, and what else counts for more, are saved", async ({ app }) => {
  await app.open();
  const row = (name: string) => app.page.getByRole("form", { name, exact: true });
  const saved = async (key: string) =>
    ((await profile(app)) as unknown as Record<string, { value: unknown; weight: number }>)[key]!;
  const surface = row("Surface");
  const strength = surface.getByLabel("how strongly (-1 to 1)");

  await expect(strength).toHaveCount(0); // "mixed" has no view
  await surface.getByLabel("prefer").selectOption("dirt");
  await expect(strength).toHaveValue("0.5");
  await strength.fill("0.8");
  await surface.getByRole("button", { name: "Save as stated" }).click();
  await expect(surface.locator(".prov")).toHaveText("stated");
  expect(await saved("surface")).toMatchObject({ value: "dirt", weight: 0.8 });

  const stops = row("Stops");
  await expect(stops.getByLabel("counts")).toHaveCount(0);
  const panel = app.page.locator("section.preferences");
  await panel.getByLabel("Set how much each one counts").check();
  await expect(row("Sun").getByLabel("counts")).toHaveCount(0); // it takes none
  await stops.getByLabel("counts").fill("-1");
  await stops.getByRole("button", { name: "Save as stated" }).click();
  await expect(stops.locator(".prov")).toHaveText("stated");
  expect(await saved("stops_tolerance")).toMatchObject({ weight: -1 });

  await row("Water").getByLabel("counts").fill("-1");
  await row("Water").getByRole("button", { name: "Save as stated" }).click();
  await expect(row("Water").getByRole("alert")).toContainText("never for less");

  // Shut again, it still shows the one that is not the usual.
  await panel.getByLabel("Set how much each one counts").uncheck();
  await expect(stops.getByLabel("counts")).toHaveValue("-1");
  await expect(panel.getByText("1 counts double")).toBeVisible();
  await expect(row("Darkness").getByLabel("counts")).toHaveCount(0);
});

test("an edit leaves a version, and the two are compared on the page", async ({ app }) => {
  await app.open();
  const open = app.page.locator(".open-plan");
  await expect(open.getByText("no earlier version")).toBeVisible();

  await say(app, "lock segment 9");
  await app.write(() => chat(app).getByRole("button", { name: "Lock it" }).click());

  await open.getByText("1 earlier version").click();
  // With the hour it was replaced and the hour it starts, and in full under a box that cuts it.
  await expect(open.locator("details p").filter({ hasText: "until" })).toHaveText(
    /^1, until \d+ \w{3} \d\d:\d\d · run 2026-09-12 07:00 · 4\.0 km · \d+ hard, \d+ soft$/,
  );
  await open.getByRole("button", { name: "Compare" }).click();
  await expect(open.getByLabel("Comparison")).toContainText("The same line.");
});

test("a comparison is shown only while the box says what was compared", async ({ app }) => {
  await app.open();
  const open = app.page.locator(".open-plan");
  for (const segment of [9, 12]) {
    await say(app, `lock segment ${segment}`);
    await app.write(() => chat(app).getByRole("button", { name: "Lock it" }).last().click());
  }
  await open.getByText("2 earlier versions").click();
  const box = open.getByLabel("This plan with");
  const compare = open.getByRole("button", { name: "Compare" });
  const shown = open.getByLabel("Comparison");

  await compare.click();
  await expect(shown).toBeVisible();
  await box.selectOption("v1");
  await expect(shown).toHaveCount(0);

  // An answer that comes after the box was changed is not shown under the new choice.
  let answer = () => {};
  const held = new Promise<void>((resolve) => (answer = resolve));
  await app.page.route("**/diff?a=1", async (route) => {
    await held;
    await route.continue();
  });
  const came = app.page.waitForResponse((r) => r.url().endsWith("/diff?a=1"));
  await compare.click();
  await box.selectOption("v2");
  answer();
  await (await came).finished();
  await expect(shown).toHaveCount(0);
  await box.selectOption("v1");
  await expect(shown).toBeVisible();
});

test("every export button gives a file, or says why it cannot", async ({ app }) => {
  await app.open();
  const exports = app.page.locator(".exports");
  for (const format of ["HTML", "MD", "GPX", "TCX", "FIT"]) {
    const download = app.page.waitForEvent("download");
    await exports.getByRole("button", { name: format, exact: true }).click();
    expect((await download).suggestedFilename()).toMatch(new RegExp(`\\.${format}$`, "i"));
    await expect(exports.getByRole("status").first()).toContainText("saved");
  }
});

test("regions nobody built here are listed as that, and the plan's data is credited", async ({
  app,
}) => {
  await app.open();
  const regions = app.page.locator(".regions");
  await expect(regions).toContainText("kcmetro");
  await expect(app.page.locator(".attribution li").first()).toBeVisible();
});

test("how old a region is comes from today, and what nobody could ask is said", async ({ app }) => {
  // No database here, so the server's own answer is the reason; then one that was asked.
  const regions = (await (await app.page.request.get("/api/regions")).json()) as Record<string, unknown>[];
  expect(regions[0]).toMatchObject({ now: null, now_unknown: "no database is configured" });
  const kc = regions.find((each) => each.name === "kcmetro");
  const now = {
    asked_on: "2027-01-18",
    sources: [
      { source: "osm", state: "STALE", text: "osm: STALE, as of 2026-12-24 (25 day(s) old, refresh every 7)" },
      { source: "tiger", state: "current", text: "tiger: current, as of 2026-12-18" },
    ],
    graph: "current",
    graph_detail: "data/graphhopper/kcmetro",
    warnings: [],
    behind: true,
    renew: "uv run longrun build-region deploy/regions/kcmetro.yaml --refresh stale",
  };
  await app.page.route("**/api/regions", (route) =>
    route.fulfill({ json: [{ ...kc, built: false, now, now_unknown: null }] }),
  );
  await app.page.goto("/");
  const row = app.page.locator(".regions li").first();
  await expect(row).toContainText("1 source past its date");
  await row.locator("summary").first().click();
  await expect(row).toContainText("asked on 2027-01-18");
  await expect(row.locator("li.bad")).toHaveText(/osm: STALE.*25 day\(s\) old/);
  await expect(row.locator("code")).toContainText("--refresh stale");
});

test("the page fits a phone", async ({ app }) => {
  await app.open();
  await app.page.setViewportSize({ width: 390, height: 844 });
  await say(app, "explain");
  const overflow = await app.page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);
});
