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

test("what is said after a run counts once a second run agrees, and one press undoes it", async ({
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
    await expect(panel).toContainText("what you liked settles close calls");
    await expect(panel).toContainText("flags that read the clock can follow");
    await expect(panel.getByRole("button", { name: "Keep this" })).toBeDisabled();

    await panel.getByRole("button", { name: "fewer hills" }).click();
    await panel.getByRole("button", { name: "Keep this" }).click();
    await expect(panel.getByRole("status")).toContainText("noted from one run");
    await expect(row).toContainText("it counts once a second run says the same");

    // The stretch selected on the map goes with a remark only when its box is ticked.
    await panel.getByLabel("Run on").fill("2026-09-13");
    await panel.getByRole("button", { name: "fewer hills" }).click();
    await panel.getByLabel(/only the selected stretch/).check();
    await panel.getByRole("button", { name: "Keep this" }).click();
    await expect(panel.getByRole("list", { name: "Said about this plan" })).toContainText(
      "2026-09-13: fewer hills, km",
    );
    await expect(row).toContainText("inferred from 2 runs");

    // It leans, and the value a plan is scored and drawn with is the one it was.
    const leant = await grade();
    expect(leant.inferred_from[0].counts).toBe(true);
    expect([leant.value.hills, leant.provenance]).toEqual([0, "default"]);
    expect(readFileSync(REMARKS, "utf-8")).toContain("topic: hills");
    // Not a label, and not written where labels are.
    expect(existsSync(LABELS_DIR)).toBe(labelsBefore);

    await row.getByRole("button", { name: "Undo what was inferred" }).click();
    await expect(row).not.toContainText("inferred from");
    expect((await grade()).inferred_from).toBeUndefined();
  } finally {
    rmSync(REMARKS, { force: true });
  }
});
