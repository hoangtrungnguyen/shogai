import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, organizePerson } from "../api";
import { Icon } from "../components/Icon";
import { folderFiles, HEAD_CHARS, uploads, type FolderPlan, type PlannedPerson } from "../organize";
import { usePeople } from "../state";
import { subjectPath } from "../subjects";
import { fileKinds } from "../util";

interface Added {
  slug: string;
  name: string;
  added: number;
  duplicates: number;
  error?: string;
}

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e));
const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

function FileNames({ paths }: { paths: string[] }) {
  return (
    <ul className="organize-files">
      {paths.map((path) => (
        <li key={path}>{path}</li>
      ))}
    </ul>
  );
}

/** Consume ▸ Sort a folder: the AI model says whom each file is about, the user checks it, the server files them. */
export function OrganizePage() {
  const { refresh, health } = usePeople();
  const [files, setFiles] = useState(new Map<string, File>());
  const [plan, setPlan] = useState<FolderPlan>();
  const [skipped, setSkipped] = useState(new Set<PlannedPerson>());
  const [stage, setStage] = useState<string>();
  const [added, setAdded] = useState<Added[]>();
  const [error, setError] = useState<string>();
  const inputRef = useRef<HTMLInputElement>(null);

  // React knows no `webkitdirectory` attribute on every version of its types; browsers only know this one.
  useEffect(() => inputRef.current?.setAttribute("webkitdirectory", ""), []);

  const reader = health?.providers?.text === "local" ? "the local model" : "Gemini";
  const chosen = plan?.people.filter((person) => !skipped.has(person)) ?? [];
  const chosenFiles = chosen.reduce((n, person) => n + person.files.length, 0);

  async function sort(list: FileList | null) {
    const picked = folderFiles(Array.from(list ?? []));
    setPlan(undefined);
    setAdded(undefined);
    setSkipped(new Set());
    setError(undefined);
    setFiles(picked);
    if (!picked.size) {
      if (list?.length) setError("This folder has no files to sort.");
      return;
    }
    setStage(`Sorting ${count(picked.size, "file")} with ${reader}…`);
    try {
      const listing = await Promise.all(
        [...picked].map(async ([path, file]) => ({
          path,
          size: file.size,
          head: fileKinds(file)?.kind === "text" ? (await file.slice(0, HEAD_CHARS * 4).text()).slice(0, HEAD_CHARS) : "",
        })),
      );
      setPlan(await api.planFolder(listing));
    } catch (e) {
      setError(errMsg(e));
    } finally {
      setStage(undefined);
    }
  }

  async function create() {
    const results: Added[] = [];
    setError(undefined);
    for (const [i, person] of chosen.entries()) {
      setStage(`Adding ${person.name} (${i + 1} of ${chosen.length})…`);
      const result: Added = { slug: person.slug ?? "", name: person.name, added: 0, duplicates: 0 };
      results.push(result);
      try {
        for (const paths of uploads(person.files, (path) => files.get(path)?.size ?? 0)) {
          const part = await organizePerson({ ...person, slug: result.slug || null }, paths.map((path) => [path, files.get(path)!]));
          result.slug = part.slug;
          result.added += part.added;
          result.duplicates += part.duplicates;
        }
      } catch (e) {
        result.error = errMsg(e);
      }
    }
    await refresh();
    setStage(undefined);
    setPlan(undefined);
    setAdded(results);
  }

  function toggle(person: PlannedPerson) {
    setSkipped((cur) => {
      const next = new Set(cur);
      if (!next.delete(person)) next.add(person);
      return next;
    });
  }

  return (
    <div className="page organize">
      <header className="page-head">
        <div>
          <h1>Sort a folder</h1>
          <p className="sub">Pick a folder of loose files. Shōgai finds whom each one is about and makes one folder per person.</p>
        </div>
        <Link className="btn ghost" to="/consume">
          <Icon name="back" size={16} /> Consume
        </Link>
      </header>

      <section className="card step-card">
        <h2>
          <span className="step-no">1</span> Choose a folder
        </h2>
        <p className="muted small">
          To see whom a file is about, {reader} gets its path, the first lines of text files and the names of the people in
          your circle. Photos, recordings and PDFs are not opened. Your folder stays as it is: the files are copied.
        </p>
        <div>
          <button type="button" className="btn primary" disabled={!!stage} onClick={() => inputRef.current?.click()}>
            <Icon name="upload" size={16} /> {files.size ? "Choose another folder…" : "Choose a folder…"}
          </button>
          <input
            ref={inputRef}
            type="file"
            multiple
            hidden
            aria-label="Folder to sort"
            onChange={(e) => {
              void sort(e.target.files);
              e.target.value = "";
            }}
          />
        </div>
        {stage && (
          <p className="stage" role="status">
            <span className="spinner" /> {stage}
          </p>
        )}
        {error && <div className="banner error">{error}</div>}
      </section>

      {plan && (
        <section className="card step-card">
          <h2>
            <span className="step-no">2</span> Check who goes where
          </h2>
          {plan.people.length === 0 && <p>No file is clearly about one person, so there is nothing to add.</p>}
          {plan.people.map((person) => (
            <div key={person.name + person.slug} className="organize-row">
              <label className="organize-person">
                <input type="checkbox" checked={!skipped.has(person)} disabled={!!stage} onChange={() => toggle(person)} />
                <strong>{person.name}</strong>
                <span className="muted small">
                  {[person.slug ? "already in your circle" : "new", person.relationship, person.aliases.join(", ")]
                    .filter(Boolean)
                    .join(" · ")}
                </span>
              </label>
              <details>
                <summary>{count(person.files.length, "file")}</summary>
                <FileNames paths={person.files} />
              </details>
            </div>
          ))}
          {plan.skipped.map(({ path, reason }) => (
            <p key={path} className="muted small">
              Not read: {path}, {reason}. What is in it is sorted already.
            </p>
          ))}
          {plan.left_out.length > 0 && (
            <div className="organize-left">
              <h3>Left out: {count(plan.left_out.length, "file")}</h3>
              <p className="muted small">Not clearly about one person, so they are not added. You can still add them on the Consume page.</p>
              <ul className="organize-files scroll">
                {plan.left_out.map(({ path, reason }) => (
                  <li key={path}>
                    {path} <span className="muted">· {reason}</span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {plan.people.length > 0 && (
            <div className="submit-row">
              <span className="muted small">
                {count(chosen.length, "person", "people")}, {count(chosenFiles, "file")}
              </span>
              <button type="button" className="btn primary big" disabled={!chosen.length || !!stage} onClick={() => void create()}>
                Add to Shōgai
              </button>
            </div>
          )}
        </section>
      )}

      {added && (
        <section className="card step-card">
          <h2>
            <Icon name="check" size={18} className="ok" /> Sorted
          </h2>
          <ul className="organize-files">
            {added.map((person) => (
              <li key={person.name + person.slug}>
                {person.slug ? <Link to={subjectPath(person.slug)}>{person.name}</Link> : person.name}:{" "}
                {count(person.added, "file")} added
                {person.duplicates > 0 && `, ${person.duplicates} already there`}
                {person.error && <span className="error-text"> · {person.error}</span>}
              </li>
            ))}
          </ul>
          <p className="muted small">
            Notes are kept as sources, word for word. Nothing was read into the profiles yet: to do that, open a person
            and press Rebuild profile (the circular arrow).
          </p>
        </section>
      )}
    </div>
  );
}
