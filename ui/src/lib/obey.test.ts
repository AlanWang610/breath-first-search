/** Which step makes a line obey a via or an area, and what it is sent (ADR 0144). */
import { afterEach, expect, it, vi } from "vitest";
import type { Plan } from "../api";
import { obey } from "../components/EditPanel";

afterEach(() => vi.unstubAllGlobals());

async function sent(plan: Plan | null, minutes?: string): Promise<[string, unknown]> {
  const fetched = vi.fn(async (_url: string, _init: RequestInit) => new Response("{}", { status: 202 }));
  vi.stubGlobal("fetch", fetched);
  await obey(plan, minutes)("mine");
  const [url, init] = fetched.mock.calls[0];
  return [url, JSON.parse(String(init.body))];
}

const drawn = { request: { start: { lat: 1, lon: 2 }, end: { lat: 1, lon: 3 } } } as Plan;
const brought = { request: { start: null, end: null } } as Plan;

it("draws a routed line again, and repairs one the runner brought", async () => {
  expect(await sent(drawn, "6")).toEqual(["/api/plans/mine/reroute", {}]);
  expect(await sent(brought)).toEqual(["/api/plans/mine/repair", {}]);
});

it("sends how long to search as it was typed, for the server to refuse", async () => {
  expect(await sent(brought, " 6 ")).toEqual(["/api/plans/mine/repair", { minutes: 6 }]);
  expect(await sent(brought, "six")).toEqual(["/api/plans/mine/repair", { minutes: "six" }]);
});
