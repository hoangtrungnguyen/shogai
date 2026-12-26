import { useState, type FormEvent, type KeyboardEvent } from "react";
import { publicApi } from "../api";
import type { PublicAskInfo } from "../types";
import { questionLength } from "./question";

type State = "idle" | "waiting" | "answering";

/** Ask an AI that has read the notes on this page, and nothing else (SHOGAI_PUBLIC_ASK). */
export function AskBox({ who, limits }: { who: string; limits: PublicAskInfo }) {
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [state, setState] = useState<State>("idle");
  const [left, setLeft] = useState<number>();
  const [error, setError] = useState<string>();

  const length = questionLength(question);
  const tooLong = length > limits.max_chars;
  const canAsk = state === "idle" && length > 0 && !tooLong;

  async function ask(event: FormEvent) {
    event.preventDefault();
    if (!canAsk) return;
    setState("waiting");
    setAnswer("");
    setError(undefined);
    let text = "";
    try {
      setLeft(
        await publicApi.ask(question, (piece) => {
          text += piece;
          setAnswer(text);
          setState("answering");
        }),
      );
    } catch (e) {
      const reason = e instanceof Error ? e.message : String(e);
      setError(text ? "The connection broke, so this answer is not complete." : reason);
    } finally {
      setState("idle");
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    // Enter also confirms a word in Vietnamese and Japanese keyboards; that must not send the question.
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      event.currentTarget.form?.requestSubmit();
    }
  }

  return (
    <section className="card ask-card">
      <h2>Ask about {who}</h2>
      <form onSubmit={ask}>
        <label className="field">
          <span>Your question</span>
          <textarea rows={3} value={question} onChange={(e) => setQuestion(e.target.value)} onKeyDown={onKeyDown} />
        </label>
        <div className="ask-row">
          <button type="submit" className="btn primary" disabled={!canAsk}>
            {state === "idle" ? "Ask" : "Asking…"}
          </button>
          <span className={`small ${tooLong ? "error-text" : "muted"}`}>
            {length} of {limits.max_chars} characters
          </span>
        </div>
      </form>
      <div role="status">
        {state === "waiting" && <p className="muted small ask-state">Reading the notes…</p>}
        {error && <div className="banner error small">{error}</div>}
      </div>
      {answer && <p className="ask-answer">{answer}</p>}
      <p className="muted small ask-about">
        An AI answers from the notes on this page. It can be wrong, and {who} doesn’t see your question. Don’t enter
        anything private.{" "}
        {left === undefined
          ? `You can ask ${limits.per_visitor} questions a day.`
          : `${left} ${left === 1 ? "question" : "questions"} left today.`}
      </p>
    </section>
  );
}
