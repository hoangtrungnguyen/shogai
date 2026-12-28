import { useEffect, useState, type FormEvent } from "react";
import { api } from "../api";
import { describeDue, KIND_LABEL, todayIso } from "../followUp";
import type { OrgProperties, Person, PersonProperties } from "../types";
import { DEFAULT_PRIORITY } from "../util";
import { FollowUpDialog } from "./FollowUpDialog";
import { Icon } from "./Icon";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

function host(url: string): string {
  try {
    const u = new URL(url);
    return (u.hostname.replace(/^www\./, "") + u.pathname.replace(/\/$/, "")).slice(0, 48);
  } catch {
    return url;
  }
}

/** The contact details of a person or an organization, each as a link. */
export function ContactLinks({ of: p }: { of: PersonProperties | OrgProperties }) {
  const links: { icon: string; label: string; href: string }[] = [];
  if ("website" in p && p.website) links.push({ icon: "globe", label: host(p.website), href: p.website });
  if (p.phone) links.push({ icon: "phone", label: p.phone, href: `tel:${p.phone.replace(/[^\d+]/g, "")}` });
  if (p.email) links.push({ icon: "mail", label: p.email, href: `mailto:${p.email}` });
  if ("address" in p && p.address) {
    const query = new URLSearchParams({ api: "1", query: p.address });
    links.push({ icon: "pin", label: p.address, href: `https://www.google.com/maps/search/?${query}` });
  }
  if (p.linkedin) links.push({ icon: "linkedin", label: host(p.linkedin), href: p.linkedin });
  if (p.facebook) links.push({ icon: "facebook", label: host(p.facebook), href: p.facebook });
  if (p.instagram)
    links.push({ icon: "instagram", label: `@${p.instagram}`, href: `https://www.instagram.com/${encodeURIComponent(p.instagram)}/` });
  if (p.github) links.push({ icon: "github", label: host(p.github), href: p.github });
  if ("blog" in p && p.blog) links.push({ icon: "text", label: host(p.blog), href: p.blog });
  p.related_webs.forEach((url) => links.push({ icon: "globe", label: host(url), href: url }));
  return (
    <div className="contact-links">
      {links.map((l, i) => (
        <a
          key={i}
          className="contact"
          href={l.href}
          title={l.icon === "pin" ? `${l.label} (opens Google Maps)` : undefined}
          {...(l.href.startsWith("http") ? { target: "_blank", rel: "noreferrer noopener" } : {})}
        >
          <Icon name={l.icon} size={14} /> <span className="truncate">{l.label}</span>
        </a>
      ))}
      {!links.length && <span className="muted small">No contact details yet</span>}
    </div>
  );
}

interface Draft {
  priority: string;
  follow_up: boolean;
  phone: string;
  email: string;
  linkedin: string;
  facebook: string;
  instagram: string;
  github: string;
  blog: string;
  related_webs: string;
}

const toDraft = (p: PersonProperties): Draft => ({
  priority: String(p.priority),
  follow_up: p.follow_up,
  phone: p.phone ?? "",
  email: p.email ?? "",
  linkedin: p.linkedin ?? "",
  facebook: p.facebook ?? "",
  instagram: p.instagram ?? "",
  github: p.github ?? "",
  blog: p.blog ?? "",
  related_webs: p.related_webs.join("\n"),
});

const TEXT_FIELDS: { key: keyof Draft; label: string; placeholder: string; type?: string }[] = [
  { key: "phone", label: "Phone", placeholder: "0912 345 678", type: "tel" },
  { key: "email", label: "Email", placeholder: "name@example.com", type: "email" },
  { key: "linkedin", label: "LinkedIn", placeholder: "https://www.linkedin.com/in/…" },
  { key: "facebook", label: "Facebook", placeholder: "https://www.facebook.com/…" },
  { key: "instagram", label: "Instagram", placeholder: "handle (without @)" },
  { key: "github", label: "GitHub", placeholder: "https://github.com/…" },
  { key: "blog", label: "Blog", placeholder: "https://…" },
];

export function PropertiesCard({ person, onSaved }: { person: Person; onSaved: (p: Person) => void }) {
  const p = person.properties;
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<Draft>(() => toDraft(p));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [following, setFollowing] = useState(false); // the follow-up dialog is open

  useEffect(() => {
    if (!editing) setDraft(toDraft(person.properties));
  }, [person.properties, editing]);

  async function save(update: Partial<PersonProperties>) {
    setBusy(true);
    setError(undefined);
    try {
      onSaved(await api.updateProperties(person.slug, update));
      setEditing(false);
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setBusy(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const priority = draft.priority.trim() ? Number(draft.priority) : DEFAULT_PRIORITY; // blank = the default
    if (!Number.isInteger(priority) || priority < 1) {
      setError("Priority must be a whole number from 1 (the highest).");
      return;
    }
    const text = (v: string) => v.trim() || null;
    void save({
      priority,
      follow_up: draft.follow_up,
      phone: text(draft.phone),
      email: text(draft.email),
      linkedin: text(draft.linkedin),
      facebook: text(draft.facebook),
      instagram: text(draft.instagram),
      github: text(draft.github),
      blog: text(draft.blog),
      related_webs: draft.related_webs
        .split(/[\n,]+/)
        .map((s) => s.trim())
        .filter(Boolean),
    });
  }

  if (editing) {
    return (
      <form className="card props-card editing" onSubmit={submit}>
        <div className="props-grid">
          <label className="field">
            <span>Priority (1 = highest)</span>
            <input
              type="number"
              min={1}
              step={1}
              value={draft.priority}
              onChange={(e) => setDraft({ ...draft, priority: e.target.value })}
              placeholder={`${DEFAULT_PRIORITY} (default)`}
            />
          </label>
          <label className="field check">
            <input
              type="checkbox"
              checked={draft.follow_up}
              onChange={(e) => setDraft({ ...draft, follow_up: e.target.checked })}
            />
            <span>Follow up</span>
          </label>
          {TEXT_FIELDS.map((f) => (
            <label key={f.key} className="field">
              <span>{f.label}</span>
              <input
                type={f.type ?? "text"}
                value={draft[f.key] as string}
                onChange={(e) => setDraft({ ...draft, [f.key]: e.target.value })}
                placeholder={f.placeholder}
              />
            </label>
          ))}
          <label className="field wide">
            <span>Related webs (one URL per line)</span>
            <textarea
              rows={3}
              value={draft.related_webs}
              onChange={(e) => setDraft({ ...draft, related_webs: e.target.value })}
              placeholder="https://…"
            />
          </label>
        </div>
        {error && <p className="error-text">{error}</p>}
        <div className="actions">
          <button type="button" className="btn ghost" onClick={() => setEditing(false)} disabled={busy}>
            Cancel
          </button>
          <button className="btn primary" disabled={busy}>
            {busy ? "Saving…" : "Save details"}
          </button>
        </div>
      </form>
    );
  }

  return (
    <section className="card props-card">
      <div className="props-row">
        <span className={`prio${p.priority >= DEFAULT_PRIORITY ? " low" : ""}`} title="Priority: 1 is the highest">
          Priority {p.priority}
        </span>
        <FollowUpButton person={person} onClick={() => setFollowing(true)} />
        <ContactLinks of={p} />
        <button type="button" className="icon-btn" title="Edit details" onClick={() => setEditing(true)}>
          <Icon name="edit" size={15} />
        </button>
      </div>
      {error && <p className="error-text">{error}</p>}
      {following && <FollowUpDialog person={person} onClose={() => setFollowing(false)} onSaved={onSaved} />}
    </section>
  );
}

/** Opens the follow-up dialog; shows the soonest open follow-up, or whether they're marked for one. */
function FollowUpButton({ person, onClick }: { person: Person; onClick: () => void }) {
  const next = person.next_follow_up;
  if (!next) {
    const on = person.properties.follow_up;
    return (
      <button
        type="button"
        className={`follow ${on ? "on" : ""}`}
        onClick={onClick}
        title={on ? "Marked for follow-up, nothing scheduled — schedule a check-in or a promise" : "Schedule a check-in or remind a promise"}
        aria-haspopup="dialog"
      >
        <Icon name="flag" size={14} /> Follow up
      </button>
    );
  }
  const due = describeDue(next, todayIso());
  const more = person.open_follow_ups - 1;
  const when = [due.date, due.time, due.relative].filter(Boolean).join(" · ");
  return (
    <button
      type="button"
      className={`follow on next${due.overdue ? " overdue" : ""}`}
      onClick={onClick}
      title={`Next: ${KIND_LABEL[next.kind]} “${next.title}”, ${when}${more > 0 ? ` (+${more} more open)` : ""}`}
      aria-haspopup="dialog"
    >
      <Icon name={next.kind === "promise" ? "bell" : "flag"} size={14} /> {due.short}
      <span className="follow-title">{next.title}</span>
      {more > 0 && <span>+{more}</span>}
    </button>
  );
}
