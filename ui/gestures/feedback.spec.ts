/**
 * "After a run", driven end to end (ADR 0095).
 *
 * The witness is the profile the server would plan with, read back after each click. The
 * suite's profile directory is its own (`PROFILE_PATH`), and the remarks file is removed after
 * the test: every seeded copy of a route carries one plan id, which is what remarks are kept by.
 */
import { existsSync, readFileSync, rmSync } from "node:fs";
import path from "node:path";
import { LABELS_DIR, PROFILE_PATH } from "./playwright.config";
import { expect, test } from "./harness";

const REMARKS = path.join(path.dirname(PROFILE_PATH), "remarks.yaml");

test("what is said after a run moves an entry a little, and one press undoes it", async ({
  app,
}) => {
  const labelsBefore = existsSync(LABELS_DIR);
  const grade = async () => (await (await app.page.request.get("/api/profile")).json()).grade;
  try {
    await app.open();
    await app.selectSegment(9);
    const panel = app.page.locator("section.feedback");
    const row = app.page.getByRole("form", { name: "Hills", exact: true });
    // Closed until it is opened: nothing here asks.
    await expect(panel.getByRole("button", { name: "Keep this" })).toBeHidden();
    await panel.getByText("Say how it went").click();
    await expect(panel.getByRole("button", { name: "Keep this" })).toBeDisabled();

    await panel.getByRole("button", { name: "fewer hills" }).click();
    await panel.getByLabel(/only the selected stretch/).check();
    await panel.getByRole("button", { name: "Keep this" }).click();

    await expect(panel.getByRole("status")).toContainText("inferred from 1 run: fewer hills, km");
    const moved = await grade();
    expect(moved.provenance).toBe("inferred");
    expect(moved.value.hills).toBeCloseTo(-0.08);
    await expect(row.locator(".prov")).toHaveText("inferred");
    await expect(row).toContainText("inferred from 1 run");
    expect(readFileSync(REMARKS, "utf-8")).toContain("topic: hills");
    // Not a label, and not written where labels are.
    expect(existsSync(LABELS_DIR)).toBe(labelsBefore);

    await row.getByRole("button", { name: "Undo what was inferred" }).click();
    await expect(row.locator(".prov")).toHaveText("default");
    expect((await grade()).value.hills).toBe(0);
  } finally {
    rmSync(REMARKS, { force: true });
  }
});
