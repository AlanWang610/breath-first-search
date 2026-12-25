/**
 * The chat pane (scope 10.2, 10.3; ADR 0044, 0086).
 *
 * Beside the map, so "why is this flagged" has something to point at: a segment id in an
 * answer is a button that selects it, and what is selected is what "this" means.
 *
 * **Nothing typed here changes anything.** A message comes back as an answer and a list of
 * proposals, each with a sentence saying what it would do. Pressing one sends it to the
 * same endpoint shape as the Edit panel's buttons, and a preference goes to the profile
 * only through its own Save (scope 6.3). With no model configured the pane says so, once,
 * and the exact forms still work.
 */
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { ChatStatus, Plan, Profile, Proposal, Reply, Segment } from "../api";
import { actionLabel, replyText, withSegments } from "../lib/chat";
import type { Selection } from "./MapView";

interface Line {
  who: "runner" | "planner";
  text: string;
  proposals: Proposal[];
}

interface Props {
  planId: string;
  plan: Plan;
  selection: (Selection & { id: string }) | null;
  /** A job is running; its result will replace the plan these proposals were read against. */
  busy: boolean;
  onAct: (proposal: Proposal) => void;
  onProfile: (profile: Profile) => void;
  onSegment: (segment: Segment) => void;
}

const EXAMPLES = ["explain", "how is the water", "close calls"];

export function ChatPane({ planId, plan, selection, busy, onAct, onProfile, onSegment }: Props) {
  const [status, setStatus] = useState<ChatStatus | null>(null);
  const [lines, setLines] = useState<Line[]>([]);
  const [draft, setDraft] = useState("");
  const [waiting, setWaiting] = useState(false);
  // Which proposals were pressed, as "line.proposal", and what came of the saved ones.
  const [pressed, setPressed] = useState<Record<string, string>>({});
  const log = useRef<HTMLDivElement>(null);
  const open = useRef(planId);
  open.current = planId;

  useEffect(() => {
    api.chat
      .status()
      .then(setStatus)
      .catch(() => setStatus(null));
  }, []);

  // Another plan is another conversation: "it" and "that one" name nothing here.
  useEffect(() => {
    setLines([]);
    setPressed({});
  }, [planId]);

  useEffect(() => {
    log.current?.scrollTo({ top: log.current.scrollHeight });
  }, [lines, waiting]);

  async function say(text: string) {
    const said = text.trim();
    if (!said || waiting) return;
    const history = lines.slice(-6).map(({ who, text: was }) => ({ who, text: was.slice(0, 4000) }));
    setLines((now) => [...now, { who: "runner", text: said, proposals: [] }]);
    setDraft("");
    setWaiting(true);
    let reply: Reply;
    try {
      reply = await api.chat.say(planId, {
        text: said,
        selection: selection && { start_m: selection.startM, end_m: selection.endM },
        history,
      });
    } catch (e) {
      reply = { text: (e as Error).message, proposals: [], read_by: "none" };
    }
    setWaiting(false);
    // The runner opened another plan while this was being read, so it answers nothing here.
    if (open.current !== planId) return;
    setLines((now) => [
      ...now,
      { who: "planner", text: reply.text, proposals: reply.proposals },
    ]);
  }

  async function press(at: string, proposal: Proposal) {
    if (proposal.operation !== "preference") {
      setPressed((now) => ({ ...now, [at]: "sent; the Job panel has the rest" }));
      onAct(proposal);
      return;
    }
    try {
      onProfile((await api.state(proposal.key!, proposal.value, proposal.weight)).profile);
      setPressed((now) => ({ ...now, [at]: "saved to your profile" }));
    } catch (e) {
      setPressed((now) => ({ ...now, [at]: (e as Error).message }));
    }
  }

  return (
    <section className="panel chat">
      <h2>Ask or change</h2>
      {status && !status.model && <p className="muted small chat-note">{status.note}</p>}
      <div className="chat-log" role="log" aria-label="Conversation" ref={log}>
        {lines.map((line, index) => {
          const text = replyText(line.text, line.proposals);
          return (
            <div key={index} className={`chat-line ${line.who}`}>
              {text && (
                <p>
                  {withSegments(text, plan).map((piece, at) =>
                    typeof piece === "string" ? (
                      piece
                    ) : (
                      <button key={at} className="link" onClick={() => onSegment(piece.segment)}>
                        {piece.id}
                      </button>
                    ),
                  )}
                </p>
              )}
              {line.proposals.map((proposal, which) => {
                const at = `${index}.${which}`;
                return (
                  <div key={at} className="proposal">
                    <p>{proposal.summary}</p>
                    {pressed[at] ? (
                      <p className="muted small">{pressed[at]}</p>
                    ) : (
                      <button
                        disabled={busy && proposal.operation !== "preference"}
                        onClick={() => void press(at, proposal)}
                      >
                        {actionLabel(proposal)}
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          );
        })}
        {waiting && <p className="muted small">reading…</p>}
      </div>
      {lines.length === 0 && (
        <div className="row chat-examples">
          {EXAMPLES.map((example) => (
            <button key={example} onClick={() => void say(example)}>
              {example}
            </button>
          ))}
        </div>
      )}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          void say(draft);
        }}
      >
        <label>
          Message
          <input
            value={draft}
            maxLength={2000}
            placeholder={selection ? "why is this flagged?" : "avoid Foothill Expressway"}
            onChange={(event) => setDraft(event.target.value)}
          />
        </label>
        <div className="row">
          <button type="submit" disabled={waiting || !draft.trim()}>
            Send
          </button>
          {selection && <span className="muted small">“this” is {selection.id}</span>}
        </div>
      </form>
    </section>
  );
}
