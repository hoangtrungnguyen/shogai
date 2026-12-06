import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, mediaUrl, streamReview } from "../api";
import { Icon } from "../components/Icon";
import { Markdown } from "../components/Markdown";
import { useJobs, usePeople } from "../state";
import type { ChatMessage, Correction, Person, SourceDetail } from "../types";
import { forModel, latestBatch, trimDiff } from "../review";
import { KIND_META } from "../util";

const STORE_PREFIX = "shogai.review.";
const NOT_ABOUT_RE = /does not appear to concern/i;

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));
const stripFrontmatter = (md: string) => md.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n/, "");

function load(key: string): ChatMessage[] {
  try {
    return JSON.parse(localStorage.getItem(key) || "[]");
  } catch {
    return [];
  }
}

function save(key: string, messages: ChatMessage[]) {
  try {
    if (messages.length) localStorage.setItem(key, JSON.stringify(messages));
    else localStorage.removeItem(key);
  } catch {
    /* storage full or blocked: the chat still works, it just isn't kept */
  }
}

function ChangeCard({ change, onUndo }: { change: Correction; onUndo: (c: Correction) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const showDiff = change.kind === "profile" || change.kind === "source";
  const diff = useMemo(() => (showDiff ? trimDiff(change.old, change.new) : null), [showDiff, change.old, change.new]);
  return (
    <div className={`change-card ${change.undone ? "undone" : ""}`}>
      <div className="change-head">
        <Icon name={change.kind === "remove" ? "trash" : change.kind === "note" ? "text" : "edit"} size={14} />
        <span className="grow strong">{change.label}</span>
        {change.undone ? (
          <span className="muted small">undone</span>
        ) : (
          <button
            type="button"
            className="btn ghost small"
            disabled={busy}
            onClick={async () => {
              setBusy(true);
              setError(undefined);
              try {
                await onUndo(change);
              } catch (e) {
                setError(errMsg(e));
              } finally {
                setBusy(false);
              }
            }}
          >
            <Icon name="back" size={13} /> {busy ? "Undoing…" : "Undo"}
          </button>
        )}
      </div>
      {showDiff && diff && (
        <div className="diff">
          {diff.before > 0 && <span className="muted">… {diff.before} unchanged line{diff.before === 1 ? "" : "s"}</span>}
          {diff.old && <del>{diff.old}</del>}
          {diff.new && <ins>{diff.new}</ins>}
          {diff.after > 0 && <span className="muted">… {diff.after} unchanged line{diff.after === 1 ? "" : "s"}</span>}
        </div>
      )}
      {change.kind === "note" && change.new && <div className="diff"><ins>{change.new}</ins></div>}
      {change.kind === "remove" && change.old && <div className="diff"><del>{change.old}</del></div>}
      {error && <p className="warn small">{error}</p>}
    </div>
  );
}

function SourceCard({ slug, source }: { slug: string; source: SourceDetail }) {
  const [open, setOpen] = useState(false);
  const flagged = NOT_ABOUT_RE.test(source.markdown);
  const image = source.kind === "image" && source.media && !/\.hei[cf]$/i.test(source.media);
  return (
    <li className={`review-source ${flagged ? "flagged" : ""}`}>
      <button type="button" className="review-source-head" onClick={() => setOpen((o) => !o)} aria-expanded={open}>
        {image ? (
          <img className="thumb" src={mediaUrl(slug, source.media!)} alt="" loading="lazy" />
        ) : (
          <span className={`kind-badge k-${source.kind}`}>
            <Icon name={source.kind} size={16} />
          </span>
        )}
        <span className="min0 grow">
          <span className="block truncate strong">
            <span className="cite static">{source.id}</span> {source.title}
          </span>
          <span className="block muted small">{KIND_META[source.kind]?.label ?? source.kind}</span>
          {flagged && <span className="block warn small">AI thinks this is not about them</span>}
        </span>
        <span className={`chev ${open ? "up" : ""}`}>⌄</span>
      </button>
      {open && (
        <div className="review-source-body">
          <Markdown text={stripFrontmatter(source.markdown)} slug={slug} />
        </div>
      )}
    </li>
  );
}

export function ReviewPage() {
  const { slug = "" } = useParams();
  const [params] = useSearchParams();
  const navigate = useNavigate();
  const { refresh: refreshPeople } = usePeople();
  const { jobs, track } = useJobs();
  const jobId = params.get("job");
  const job = jobs.find((j) => j.id === jobId);

  // The sources under review: from the link ("all", or ids), else the consume job's result, else the
  // latest consume's sources.
  const reviewAll = params.get("sources") === "all";
  const sourceIds = useMemo(() => {
    if (params.get("sources") === "all") return [];
    const fromParam = (params.get("sources") ?? "").split(",").map((s) => s.trim()).filter(Boolean);
    if (fromParam.length) return fromParam;
    return job?.result?.sources.map((s) => s.id) ?? [];
  }, [params, job]);

  const storeKey = `${STORE_PREFIX}${slug}.${jobId ?? (reviewAll ? "all" : sourceIds.join(",") || "latest")}`;
  const [person, setPerson] = useState<Person>();
  const [sources, setSources] = useState<SourceDetail[]>([]);
  const [total, setTotal] = useState(0);
  const [loadError, setLoadError] = useState<string>();
  const [messages, setMessages] = useState<ChatMessage[]>(() => load(storeKey));
  const [input, setInput] = useState("");
  const [streaming, setStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  const chatRef = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  // Each review (person + consume) keeps its own chat; switching reviews loads the other one first.
  const keyRef = useRef(storeKey);
  useEffect(() => {
    if (keyRef.current !== storeKey) {
      keyRef.current = storeKey;
      setMessages(load(storeKey));
      return;
    }
    save(storeKey, messages);
  }, [storeKey, messages]);
  useEffect(() => () => abortRef.current?.abort(), []);

  useEffect(() => {
    if (jobId && !job) api.job(jobId).then(track).catch(() => undefined);
  }, [jobId, job, track]);

  const reload = useCallback(async () => {
    try {
      const [p, records] = await Promise.all([api.person(slug), api.sources(slug)]);
      const latest = latestBatch(records);
      const wanted = reviewAll
        ? records
        : sourceIds.length
          ? records.filter((r) => sourceIds.includes(r.id))
          : records.filter((r) => latest.includes(r.id));
      const details = await Promise.all(wanted.map((r) => api.source(slug, r.id)));
      setPerson(p);
      setSources(details);
      setTotal(records.length);
      setLoadError(undefined);
    } catch (e) {
      setLoadError(errMsg(e));
    }
  }, [slug, sourceIds, reviewAll]);

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    const el = chatRef.current;
    if (el && messages.length && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [messages]);

  const shortName = person?.name.split(/\s+/).slice(-1)[0] ?? "them";
  const flagged = sources.filter((s) => NOT_ABOUT_RE.test(s.markdown));
  const suggestions = useMemo(() => {
    const out = flagged.slice(0, 2).map((s) => `${s.id} is about ${shortName} too — fix it.`);
    out.push(
      "Which facts from these sources are you least sure about?",
      `What did you add to ${shortName}'s profile from these sources?`,
      "Something is wrong: …",
    );
    return out;
  }, [flagged, shortName]);

  const allChanges = messages.flatMap((m) => m.changes ?? []);
  const activeChanges = allChanges.filter((c) => !c.undone);

  const send = useCallback(
    async (text: string) => {
      const content = text.trim();
      if (!content || streaming) return;
      const history: ChatMessage[] = [...messages, { role: "user", content }];
      stickRef.current = true;
      setMessages([...history, { role: "assistant", content: "", tools: [], changes: [] }]);
      setInput("");
      setStreaming(true);
      const ctrl = new AbortController();
      abortRef.current = ctrl;
      let changed = false;
      const patchLast = (fn: (m: ChatMessage) => ChatMessage) =>
        setMessages((cur) => {
          if (!cur.length) return cur;
          const copy = cur.slice();
          copy[copy.length - 1] = fn(copy[copy.length - 1]);
          return copy;
        });
      try {
        const payload = history
          .filter((m) => m.content.trim() || m.changes?.length)
          .map((m) => ({ role: m.role, content: forModel(m) }));
        for await (const ev of streamReview(slug, { messages: payload, sources: sources.map((s) => s.id) }, ctrl.signal)) {
          if (ev.type === "text") patchLast((m) => ({ ...m, content: m.content + ev.delta }));
          else if (ev.type === "tool") patchLast((m) => ({ ...m, tools: [...(m.tools ?? []), ev.label] }));
          else if (ev.type === "change") {
            changed = true;
            patchLast((m) => ({ ...m, changes: [...(m.changes ?? []), ev.change] }));
          } else if (ev.type === "error") patchLast((m) => ({ ...m, error: ev.message }));
        }
      } catch (e) {
        if ((e as Error).name === "AbortError") patchLast((m) => ({ ...m, content: m.content + "\n\n_(stopped)_" }));
        else patchLast((m) => ({ ...m, error: errMsg(e) }));
      } finally {
        setStreaming(false);
        abortRef.current = null;
        if (changed) {
          void reload();
          void refreshPeople();
        }
      }
    },
    [messages, streaming, slug, sources, reload, refreshPeople],
  );

  const undo = useCallback(
    async (change: Correction) => {
      const done = await api.undoCorrection(change.id);
      setMessages((cur) =>
        cur.map((m) =>
          m.changes?.some((c) => c.id === change.id)
            ? { ...m, changes: m.changes.map((c) => (c.id === change.id ? { ...c, undone: done.undone } : c)) }
            : m,
        ),
      );
      void reload();
      void refreshPeople();
    },
    [reload, refreshPeople],
  );

  function onSubmit(e?: FormEvent) {
    e?.preventDefault();
    void send(input);
  }

  function clearChat() {
    abortRef.current?.abort();
    setMessages([]);
    inputRef.current?.focus();
  }

  const onCite = useCallback(
    (id: string) => navigate(`/people/${encodeURIComponent(slug)}?tab=sources&source=${id}`),
    [navigate, slug],
  );

  const name = person?.name ?? job?.personName ?? slug;
  const backTo = jobId ? `/consume?person=${encodeURIComponent(slug)}&job=${jobId}` : `/people/${encodeURIComponent(slug)}`;

  return (
    <div className="page review">
      <header className="advisor-head">
        <div className="min0">
          <Link to={backTo} className="back-link muted small">
            <Icon name="back" size={14} /> {jobId ? "Back to the consume" : `Back to ${name}`}
          </Link>
          <h1>Review · {name}</h1>
          <p className="sub">
            Tell the AI what its analysis got wrong. It fixes {name}’s profile and the source notes, and you can undo
            each edit.
          </p>
        </div>
        <div className="head-actions">
          <Link className="btn ghost" to={`/people/${encodeURIComponent(slug)}`}>
            <Icon name="user" size={16} /> Open profile
          </Link>
          <button type="button" className="btn" onClick={clearChat} disabled={!messages.length}>
            <Icon name="plus" size={16} /> New chat
          </button>
        </div>
      </header>

      {loadError && <div className="banner error">{loadError}</div>}

      <div className="review-grid">
        <section className="review-chat">
          <div
            className="chat"
            ref={chatRef}
            onScroll={(e) => {
              const el = e.currentTarget;
              stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
            }}
          >
            {!messages.length && (
              <div className="chat-empty">
                <div className="enso small" aria-hidden="true" />
                <h2>Anything the AI got wrong?</h2>
                <p className="muted">
                  {sources.length
                    ? `I've read the ${sources.length} source${sources.length === 1 ? "" : "s"} under review and ${name}'s profile. Point at a mismatch — e.g. “s5 is her, not a stranger” or “she studies architecture, not interior design” — and I'll correct the data.`
                    : `Point at a mismatch in ${name}'s profile and I'll correct the data.`}
                </p>
                <div className="suggestions">
                  {suggestions.map((s) => (
                    <button
                      key={s}
                      type="button"
                      className="suggestion"
                      onClick={() => {
                        if (s.endsWith("…")) {
                          setInput(s.slice(0, -1));
                          inputRef.current?.focus();
                        } else void send(s);
                      }}
                    >
                      {s}
                    </button>
                  ))}
                </div>
              </div>
            )}
            {messages.map((m, i) => {
              const isLast = i === messages.length - 1;
              return (
                <div key={i} className={`msg ${m.role}`}>
                  {m.role === "assistant" && (m.tools?.length ?? 0) > 0 && (
                    <div className="tool-trail">
                      {m.tools!.map((t, j) => (
                        <span key={j} className="tool">
                          <Icon name="search" size={12} /> {t}
                        </span>
                      ))}
                    </div>
                  )}
                  {m.role === "user" ? (
                    <div className="bubble">{m.content}</div>
                  ) : (
                    <div className="answer">
                      {m.content ? (
                        <Markdown text={m.content} slug={slug} onCite={onCite} />
                      ) : (
                        streaming && isLast && !m.error && !m.changes?.length && <p className="thinking">Thinking…</p>
                      )}
                      {streaming && isLast && m.content && <span className="caret" />}
                      {(m.changes?.length ?? 0) > 0 && (
                        <div className="change-list">
                          {m.changes!.map((c) => (
                            <ChangeCard key={c.id} change={c} onUndo={undo} />
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                  {m.error && <div className="banner error small">{m.error}</div>}
                </div>
              );
            })}
          </div>

          <form className="composer" onSubmit={onSubmit}>
            <textarea
              ref={inputRef}
              rows={1}
              value={input}
              onChange={(e) => {
                setInput(e.target.value);
                e.target.style.height = "auto";
                e.target.style.height = Math.min(e.target.scrollHeight, 220) + "px";
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                  e.preventDefault();
                  onSubmit();
                }
              }}
              placeholder={`What's wrong in the analysis of ${name}?`}
            />
            {streaming ? (
              <button type="button" className="btn icon-only stop" title="Stop" onClick={() => abortRef.current?.abort()}>
                <Icon name="stop" size={18} />
              </button>
            ) : (
              <button type="submit" className="btn primary icon-only" title="Send" disabled={!input.trim()}>
                <Icon name="send" size={18} />
              </button>
            )}
          </form>
        </section>

        <aside className="review-side">
          <div className="review-side-head">
            <h4 className="muted small">
              {reviewAll ? "All sources" : "Sources under review"} ({sources.length})
            </h4>
            {reviewAll ? (
              <Link className="small" to={`/people/${encodeURIComponent(slug)}/review`}>
                Latest consume only
              </Link>
            ) : (
              total > sources.length && (
                <Link className="small" to={`/people/${encodeURIComponent(slug)}/review?sources=all`}>
                  Review all {total}
                </Link>
              )
            )}
          </div>
          {sources.length ? (
            <ul className="review-sources">
              {sources.map((s) => (
                <SourceCard key={s.id} slug={slug} source={s} />
              ))}
            </ul>
          ) : (
            !loadError && <p className="muted small">{person ? "No sources found." : "Loading…"}</p>
          )}
          {allChanges.length > 0 && (
            <p className="muted small">
              {activeChanges.length} edit{activeChanges.length === 1 ? "" : "s"} applied in this chat
              {allChanges.length > activeChanges.length ? ` · ${allChanges.length - activeChanges.length} undone` : ""}.
            </p>
          )}
        </aside>
      </div>
    </div>
  );
}
