import { useState, type FormEvent } from "react";
import { api } from "../api";
import type { Org, OrgProperties } from "../types";
import { Icon } from "./Icon";
import { ContactLinks } from "./PropertiesCard";

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));

const FIELDS: { key: Exclude<keyof OrgProperties, "related_webs">; label: string; placeholder: string; type?: string }[] = [
  { key: "website", label: "Website", placeholder: "https://…" },
  { key: "phone", label: "Phone", placeholder: "024 1234 5678", type: "tel" },
  { key: "email", label: "Email", placeholder: "hello@example.com", type: "email" },
  { key: "address", label: "Address", placeholder: "Street, city" },
  { key: "linkedin", label: "LinkedIn", placeholder: "https://www.linkedin.com/company/…" },
  { key: "facebook", label: "Facebook", placeholder: "https://www.facebook.com/…" },
  { key: "instagram", label: "Instagram", placeholder: "handle (without @)" },
  { key: "github", label: "GitHub", placeholder: "https://github.com/…" },
];

/** An organization's website, address and other contact details, and the form that changes them. */
export function OrgDetails({ org, onSaved }: { org: Org; onSaved: (org: Org) => void }) {
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const text = (key: string) => String(form.get(key) ?? "").trim();
    const props: Partial<OrgProperties> = { related_webs: text("related_webs").split(/[\s,]+/).filter(Boolean) };
    for (const { key } of FIELDS) props[key] = text(key) || null;
    setBusy(true);
    setError(undefined);
    try {
      onSaved(await api.updateOrgProperties(org.slug, props));
      setEditing(false);
    } catch (err) {
      setError(errMsg(err));
    } finally {
      setBusy(false);
    }
  }

  if (!editing) {
    return (
      <section className="card props-card">
        <div className="props-row">
          <ContactLinks of={org.properties} />
          <button type="button" className="icon-btn" title="Edit details" onClick={() => setEditing(true)}>
            <Icon name="edit" size={15} />
          </button>
        </div>
      </section>
    );
  }
  return (
    <form className="card props-card editing" onSubmit={submit}>
      <div className="props-grid">
        {FIELDS.map((f) => (
          <label key={f.key} className="field">
            <span>{f.label}</span>
            <input
              name={f.key}
              type={f.type ?? "text"}
              defaultValue={org.properties[f.key] ?? ""}
              placeholder={f.placeholder}
            />
          </label>
        ))}
        <label className="field wide">
          <span>Related webs (one URL per line)</span>
          <textarea
            name="related_webs"
            rows={3}
            defaultValue={org.properties.related_webs.join("\n")}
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
