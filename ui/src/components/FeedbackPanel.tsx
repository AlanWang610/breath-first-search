/**
 * What a runner says after a run of the open plan (scope 6.3, ADR 0095).
 *
 * Closed until somebody opens it, because the planner never asks (ADR 0067). What is kept
 * counts once two runs agree, and then only settles draws between lines and start hours; the
 * server's own lines say which. Words are read into a *proposal*, which has a Save of its own like the chat
 * pane's. This is not a verdict on the plan: that is the Judge panel, and the two share nothing.
 */
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { FeedbackAnswer, FeedbackView, Profile } from "../api";
import { base64, emptyFeedback, feedbackBody, kmOf, pick, type FeedbackForm } from "../lib/feedback";
import type { Selection } from "./MapView";

interface Props {
  planId: string;
  selection: Selection | null;
  onProfile: (profile: Profile) => void;
}

export function FeedbackPanel({ planId, selection, onProfile }: Props) {
  const [view, setView] = useState<FeedbackView | null>(null);
  const [form, setForm] = useState<FeedbackForm>(() => emptyFeedback(null));
  const [answer, setAnswer] = useState<FeedbackAnswer | null>(null);
  const [said, setSaid] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [savedWords, setSavedWords] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const open = useRef(planId);
  open.current = planId;

  useEffect(() => {
    let current = true;
    setView(null);
    setAnswer(null);
    setSaid(null);
    api.feedback
      .read(planId)
      .then((found) => {
        if (!current) return;
        setView(found);
        setForm(emptyFeedback(found.ran_on));
      })
      .catch(() => undefined);
    return () => {
      current = false;
    };
  }, [planId]);

  if (!view) return null;
  const update = (part: Partial<FeedbackForm>) => setForm((now) => ({ ...now, ...part }));
  const body = feedbackBody(form, selection);

  async function send() {
    if (!body) return;
    setSending(true);
    setSaid(null);
    setSavedWords(null);
    try {
      const told = await api.feedback.give(planId, body);
      onProfile(told.profile);
      // The runner opened another plan meanwhile; what they said is kept, and shown there.
      if (open.current !== planId) return;
      setAnswer(told);
      setView((now) => now && { ...now, said: told.said });
      setForm(emptyFeedback(view!.ran_on));
      if (file.current) file.current.value = "";
    } catch (e) {
      setSaid((e as Error).message);
    } finally {
      setSending(false);
    }
  }

  async function forget() {
    try {
      onProfile((await api.feedback.forget(planId)).profile);
      setAnswer(null);
      setView((now) => now && { ...now, said: [] });
    } catch (e) {
      setSaid((e as Error).message);
    }
  }

  async function saveWords() {
    const proposal = answer!.proposal!;
    try {
      onProfile((await api.state(proposal.key, proposal.value, proposal.weight)).profile);
      setSavedWords("saved to your profile");
    } catch (e) {
      setSavedWords((e as Error).message);
    }
  }

  return (
    <section className="panel feedback">
      <h2>After a run</h2>
      <details>
        <summary>Say how it went</summary>
        <form
          aria-label="After a run"
          onSubmit={(event) => {
            event.preventDefault();
            void send();
          }}
        >
          <p className="muted small">
            All of it is optional. Once two runs agree, what you liked settles close calls in later
            plans, and never flags anything. Two finish times that agree move your pace, and flags
            that read the clock can follow from that.
          </p>
          {view.topics.map((topic) => (
            <div key={topic.key} className="topic" role="group" aria-label={topic.label}>
              <span>{topic.label}</span>
              {topic.ways.map(({ way, text }) => (
                <button
                  key={way}
                  type="button"
                  aria-pressed={form.picked[topic.key] === way}
                  className={form.picked[topic.key] === way ? "active" : undefined}
                  onClick={() => setForm((now) => pick(now, topic.key, way))}
                >
                  {text}
                </button>
              ))}
            </div>
          ))}
          {selection && (
            <label className="toggle">
              <input
                type="checkbox"
                checked={form.onlyStretch}
                onChange={(event) => update({ onlyStretch: event.target.checked })}
              />
              only the selected stretch, km {kmOf(selection)}
            </label>
          )}
          <div className="axis-parts">
            <label>
              Time taken (h:mm)
              <input
                value={form.took}
                disabled={form.recording !== null}
                placeholder="3:45"
                onChange={(event) => update({ took: event.target.value })}
              />
            </label>
            <label>
              Run on
              <input
                type="date"
                value={form.ranOn}
                disabled={form.recording !== null}
                onChange={(event) => update({ ranOn: event.target.value })}
              />
            </label>
          </div>
          <label>
            Or a recording (FIT, GPX, TCX); only its times are kept
            <input
              ref={file}
              type="file"
              accept=".fit,.gpx,.tcx,.gz"
              onChange={(event) => {
                const picked = event.target.files?.[0];
                if (!picked) return update({ recording: null });
                void picked.arrayBuffer().then((data) =>
                  update({ recording: { name: picked.name, data: base64(new Uint8Array(data)) } }),
                );
              }}
            />
          </label>
          <label>
            In your own words
            <textarea
              rows={2}
              maxLength={2000}
              value={form.words}
              onChange={(event) => update({ words: event.target.value })}
            />
          </label>
          <div className="axis-parts">
            <label>
              A note about a place
              <input value={form.note} onChange={(event) => update({ note: event.target.value })} />
            </label>
            <label>
              at km
              <input
                type="number"
                step="any"
                value={form.noteKm}
                onChange={(event) => update({ noteKm: event.target.value })}
              />
            </label>
          </div>
          <div className="row">
            <button type="submit" disabled={sending || !body}>
              Keep this
            </button>
          </div>
        </form>
      </details>
      {view.unread.map((line) => (
        <p key={line} className="bad small">
          {line}
        </p>
      ))}
      {said && (
        <p className="bad small" role="alert">
          {said}
        </p>
      )}
      {answer && (
        <div className="small" role="status">
          <p>Kept.</p>
          <ul>
            {answer.changes.map((line) => (
              <li key={line}>{line}</li>
            ))}
            {answer.unmoved.map((line) => (
              <li key={line} className="muted">
                not counted: {line}
              </li>
            ))}
            {answer.words && (
              <li className="muted">your words are kept and change nothing: {answer.words}</li>
            )}
          </ul>
          {answer.proposal && (
            <div className="proposal">
              <p>
                From “{answer.proposal.because}”: {answer.proposal.key.replaceAll("_", " ")}{" "}
                {answer.proposal.was} becomes {answer.proposal.now}
              </p>
              {savedWords ? (
                <p className="muted">{savedWords}</p>
              ) : (
                <button onClick={() => void saveWords()}>Save to my profile</button>
              )}
            </div>
          )}
        </div>
      )}
      {view.said.length > 0 && (
        <div className="small">
          <p className="muted">You said about this plan:</p>
          <ul aria-label="Said about this plan">
            {view.said.map((line, index) => (
              <li key={index}>{line}</li>
            ))}
          </ul>
          <button onClick={() => void forget()}>Delete what I said</button>
        </div>
      )}
    </section>
  );
}
