import { useEffect, useState } from "react";
import { api } from "../api";
import type { GreenFlagReport, Person, SourceRecord } from "../types";
import { timeAgo } from "../util";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** The saved Markdown without its title and verdict line: the panel's header shows those. */
const reportBody = (md: string) =>
  md.replace(/^\s*# .*\n+/, "").replace(/^\*\*[^*\n]+\*\* · confidence \w+\s*\n+/, "");

/**
 * Green flags: one AI reading of everything the user knows about a person (profile, every source note, their
 * intention and follow-ups): a verdict with green flags and watch-outs, characteristics, likely behaviour and what
 * to do next. Saved as people/<slug>/green-flags.md; search and the profile merge never read it.
 */
export function GreenFlagsPanel({
  person,
  sources,
  onCite,
}: {
  person: Person;
  sources: Map<string, SourceRecord>;
  onCite: (id: string) => void;
}) {
  const [report, setReport] = useState<GreenFlagReport | null>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const first = person.name.split(/\s+/)[0];

  useEffect(() => {
    let live = true;
    setReport(undefined);
    api
      .greenFlags(person.slug)
      .then((r) => live && setReport(r.report))
      .catch((e) => live && setError(errMsg(e)));
    return () => {
      live = false;
    };
  }, [person.slug]);

  async function assess() {
    setBusy(true);
    setError(undefined);
    try {
      setReport((await api.assessGreenFlags(person.slug)).report);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  const errorBanner = error && (
    <div className="banner error" role="alert">
      <Icon name="alert" size={15} /> {error}
    </div>
  );

  if (busy)
    return (
      <div className="card flags empty" aria-live="polite">
        <span className="spinner" />
        <p className="muted">
          Reading {person.source_count} {person.source_count === 1 ? "note" : "notes"} about {first}… this takes
          about half a minute.
        </p>
      </div>
    );

  if (report === undefined) return errorBanner || <p className="muted center pad">Loading…</p>;

  if (report === null)
    return (
      <>
        {errorBanner}
        <div className="card flags empty">
          <div className="enso small" aria-hidden="true" />
          <h2>Does {first} show green flags?</h2>
          <p className="muted">
            Shōgai reads everything you have about {first} — the profile, every note, your intention and follow-ups —
            and tells you their characteristics, how they are likely to behave, and what you could do next. Every
            point cites the notes it comes from.
          </p>
          <button type="button" className="btn primary" onClick={assess} disabled={!person.source_count}>
            <Icon name="sparkle" size={15} /> Read {first}'s green flags
          </button>
          {!person.source_count && <p className="muted small">Consume a note about {first} first.</p>}
        </div>
      </>
    );

  return (
    <>
      {errorBanner}
      {report.stale && (
        <div className="banner info flags-stale">
          <Icon name="history" size={15} /> {first}'s notes changed since this reading ({report.source_count} then,{" "}
          {person.source_count} now).
          <button type="button" className="btn ghost small" onClick={assess}>
            Read again
          </button>
        </div>
      )}
      <article className="card flags">
        <header className="flags-head">
          <span className={`flags-verdict v-${report.verdict ?? "unknown"}`}>
            <Icon name="flag" size={15} /> {report.verdict_label}
          </span>
          {report.confidence && <span className="muted small">confidence {report.confidence}</span>}
          {!report.stale && (
            <button type="button" className="btn ghost small flags-again" onClick={assess}>
              <Icon name="refresh" size={14} /> Read again
            </button>
          )}
        </header>
        <Markdown text={reportBody(report.markdown)} slug={person.slug} sources={sources} onCite={onCite} />
        <footer className="profile-foot muted small">
          {report.assessed ? `Read ${timeAgo(report.assessed)}` : "Read"}
          {report.model ? ` by ${report.model}` : ""} from {report.source_count ?? "?"} sources · stored as{" "}
          <code>people/{person.slug}/green-flags.md</code> · a reading of your notes, not a judgement of {first}
        </footer>
      </article>
    </>
  );
}
