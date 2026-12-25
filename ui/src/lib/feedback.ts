/**
 * What the "After a run" panel sends (ADR 0095): the form, and the body made of it.
 *
 * Every field may be left empty, so the one rule here is what counts as having said something.
 * Whether a time or a stretch can be true of the plan is the server's answer, shown as written.
 */
import type { FeedbackBody } from "../api";

export interface FeedbackForm {
  /** Topic key to the word picked for it. A topic nobody touched is absent. */
  picked: Record<string, string>;
  /** Only the stretch selected on the map, for every topic picked. */
  onlyStretch: boolean;
  took: string;
  ranOn: string;
  recording: { name: string; data: string } | null;
  words: string;
  note: string;
  noteKm: string;
}

export function emptyFeedback(ranOn: string | null): FeedbackForm {
  return {
    picked: {},
    onlyStretch: false,
    took: "",
    ranOn: ranOn ?? "",
    recording: null,
    words: "",
    note: "",
    noteKm: "",
  };
}

/** Press a word to say it, press it again to take it back, press the other to change it. */
export function pick(form: FeedbackForm, topic: string, way: string): FeedbackForm {
  const { [topic]: before, ...rest } = form.picked;
  return { ...form, picked: before === way ? rest : { ...rest, [topic]: way } };
}

/** A stretch as the server reads one: `3.0-5.2`, in km. */
export function kmOf(stretch: { startM: number; endM: number }): string {
  return `${(stretch.startM / 1000).toFixed(2)}-${(stretch.endM / 1000).toFixed(2)}`;
}

/** The request, or `null` while nothing has been said. */
export function feedbackBody(
  form: FeedbackForm,
  stretch: { startM: number; endM: number } | null,
): FeedbackBody | null {
  const km = form.onlyStretch && stretch ? kmOf(stretch) : null;
  const body: FeedbackBody = {
    said: Object.entries(form.picked).map(([topic, way]) => (km ? { topic, way, km } : { topic, way })),
  };
  // A recording says how long it took and on which day, so it is sent instead of both.
  if (form.recording) body.recording = form.recording;
  else if (form.took.trim()) body.took = form.took.trim();
  if (form.words.trim()) body.words = form.words.trim();
  if (form.note.trim()) {
    body.note = form.note.trim();
    if (form.noteKm.trim()) body.note_km = Number(form.noteKm);
  }
  const saidNothing = body.said.length === 0 && Object.keys(body).length === 1;
  if (saidNothing) return null;
  if (!form.recording && form.ranOn) body.ran_on = form.ranOn;
  return body;
}

/** Bytes as base64, in pieces: a FIT file is more arguments than one call may take. */
export function base64(bytes: Uint8Array): string {
  let text = "";
  for (let at = 0; at < bytes.length; at += 0x8000) {
    text += String.fromCharCode(...bytes.subarray(at, at + 0x8000));
  }
  return btoa(text);
}

/** What remarks after runs say about one entry of a profile, counted or only noted. */
export function inferredText(entry: { inferred_from?: { text: string }[] } | undefined): string[] {
  return (entry?.inferred_from ?? []).map((each) => each.text);
}
