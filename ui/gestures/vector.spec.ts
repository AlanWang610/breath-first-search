/**
 * The plan form's vector choice, and the line that says which vector drew a plan (M25).
 *
 * **The submission is intercepted, not served.** A real `POST /api/plans` needs GraphHopper,
 * which this suite does not run (`ui/README.md`: the submit form is hand-driven). What the
 * page owns is the *body* — which of the server's two booleans it sends for the choice the
 * person made — so `page.route` captures that and answers with a refusal, and the server's
 * own handling of the flags is `test_api.py`'s, against a stub router.
 *
 * **A saved fit is a file the test writes and removes.** The server reads the profile per
 * request from `PROFILE_PATH`, the suite's own (M25.3), never `~/.longrun/profile.yaml`.
 */
import fs from "node:fs";
import path from "node:path";
import type { Page } from "@playwright/test";
import { expect, test } from "./harness";
import { PROFILE_PATH } from "./playwright.config";

const FITTED_PROFILE = `routing:
  value:
    params: {lts2: 1.0, lts3: 0.25, lts4: 1.0, unpaved: 1.0, path_bonus: 0.5, missing_sidewalk: 1.0}
    labeler: gesture-suite
    pairs: 50
  weight: 0.0
  provenance: INFERRED
  updated: "2026-10-23"
`;

interface Sent {
  neutral: boolean;
  avoid_high_stress: boolean;
  overrides?: Record<string, unknown>;
}

/** Click Plan and return the body the page sent, without letting it reach the server. */
async function submitted(page: Page): Promise<Sent> {
  let body: Sent | null = null;
  await page.route("**/api/plans", async (route) => {
    if (route.request().method() !== "POST") return route.fallback();
    body = route.request().postDataJSON() as Sent;
    await route.fulfill({
      status: 503,
      contentType: "application/json",
      body: JSON.stringify({ detail: "intercepted by the gesture suite" }),
    });
  });
  // The page names no place of its own, so a request needs both ends typed.
  await form(page).getByLabel("From", { exact: true }).fill("39.041,-94.587");
  await form(page).getByLabel("To", { exact: true }).fill("39.03,-94.588");
  // Scoped to the form: the header's Plan / Review tabs have a "Plan" button too.
  await form(page).getByRole("button", { name: "Plan", exact: true }).click();
  await expect(page.getByText("intercepted by the gesture suite")).toBeVisible();
  await page.unroute("**/api/plans");
  expect(body, "the page sent no POST /api/plans").not.toBeNull();
  return body as unknown as Sent;
}

function form(page: Page) {
  return page.locator("section.panel", {
    has: page.getByRole("heading", { name: "Plan a route" }),
  });
}

function drawWith(page: Page) {
  return form(page).getByRole("radiogroup", { name: "Draw with" });
}

test("with no saved fit, the form offers neutral and avoid-high-stress, neutral first", async ({
  page,
}) => {
  await page.goto("/");
  const group = drawWith(page);

  await expect(group.getByRole("radio")).toHaveCount(2);
  await expect(group.getByRole("radio", { name: /^neutral/ })).toBeChecked();
  await expect(group.getByRole("radio", { name: /saved fit/ })).toHaveCount(0);

  expect(await submitted(page)).toMatchObject({ neutral: true, avoid_high_stress: false });
});

test("a preference changed for one run goes with the request and is not saved", async ({ page }) => {
  await page.goto("/");
  expect(await submitted(page)).not.toHaveProperty("overrides");

  const saved = await (await page.request.get("/api/profile")).json();
  const run = form(page).locator(".run-preferences");
  await run.locator("summary").click();
  const water = run.getByRole("group", { name: /water/i }).first().getByRole("spinbutton").first();
  await water.fill("45");
  await expect(run.locator("summary")).toContainText("1 changed");
  expect((await submitted(page)).overrides).toEqual({ water_gap_max_min: 45 });
  expect(await (await page.request.get("/api/profile")).json()).toEqual(saved);

  await run.getByRole("button", { name: "Back to what is saved" }).click();
  expect(await submitted(page)).not.toHaveProperty("overrides");

  const surface = run.getByRole("group", { name: "Surface" });
  // Not the one `library` saves: the profile is the suite's, and that would be no change.
  await surface.getByLabel("prefer").selectOption("paved");
  await surface.getByLabel("how strongly (-1 to 1)").fill("0.3");
  await expect(run.locator("summary")).toContainText("1 changed");
  expect((await submitted(page)).overrides).toEqual({ surface: "paved", "surface.weight": 0.3 });
  expect(await (await page.request.get("/api/profile")).json()).toEqual(saved);
});

test.describe("with a saved fit", () => {
  test.beforeEach(() => {
    fs.mkdirSync(path.dirname(PROFILE_PATH), { recursive: true });
    fs.writeFileSync(PROFILE_PATH, FITTED_PROFILE, "utf-8");
  });

  test.afterEach(() => {
    fs.rmSync(PROFILE_PATH, { force: true });
  });

  test("the fit is offered first and chosen by default, and each choice sends its flags", async ({
    page,
  }) => {
    await page.goto("/");
    const group = drawWith(page);

    // The profile loads after the form renders; the default moves to the fit when it does.
    await expect(group.getByRole("radio", { name: "your saved fit" })).toBeChecked();
    expect(await submitted(page)).toMatchObject({ neutral: false, avoid_high_stress: false });

    await group.getByRole("radio", { name: /^neutral/ }).check();
    expect(await submitted(page)).toMatchObject({ neutral: true, avoid_high_stress: false });

    await group.getByRole("radio", { name: /avoid high-stress/ }).check();
    expect(await submitted(page)).toMatchObject({ neutral: false, avoid_high_stress: true });
  });
});

test("a plan with no recorded vector says so beside its metrics", async ({ app }) => {
  // Every seeded plan is `longrun repair` output: the runner's own line, which nobody routed,
  // so `manifest.drawn_with` is null. The page says it was not recorded rather than blank.
  await app.open();
  expect((await app.stored()).manifest.drawn_with).toBeNull();

  const row = app.page.locator(".drawn-with");
  await expect(row).toHaveText(/^not recorded/);
});
