/**
 * What the chat pane needs that is not drawing: segment ids in a sentence, and a button's
 * words. The reading itself is the server's (`agent/chat.py`), so a sentence typed here and
 * one typed at `longrun chat` cannot be understood two ways.
 */
import type { Plan, Proposal, Segment } from "../api";

/** Text cut at the segment ids the open plan has, so each can be a link to the map. */
export function withSegments(
  text: string,
  plan: Plan | null,
): (string | { id: string; segment: Segment })[] {
  const byId = new Map((plan?.segments ?? []).map((segment) => [segment.id, segment]));
  return text
    .split(/(\bs\d{5}\b)/)
    .filter((piece) => piece !== "")
    .map((piece) => {
      const segment = byId.get(piece);
      return segment ? { id: piece, segment } : piece;
    });
}

const VERBS: Record<Proposal["operation"], string> = {
  lock: "Lock it",
  unlock: "Unlock it",
  choose: "Use this line",
  avoid: "Avoid it",
  via: "Go this way",
  reroute: "Re-route",
  refresh: "Re-score",
  preference: "Save to my profile",
};

export function actionLabel(proposal: Proposal): string {
  return VERBS[proposal.operation];
}

/** The reply without lines that only repeat a proposal, which is printed beside its button. */
export function replyText(text: string, proposals: Proposal[]): string {
  const shown = new Set(proposals.map((proposal) => proposal.summary));
  return text
    .split("\n")
    .filter((line) => !shown.has(line))
    .join("\n")
    .trim();
}
