import { Link, NavLink, useNavigate } from "react-router-dom";
import { useInbox, useJobs, usePeople, type TrackedJob } from "../state";
import { publicProfile } from "../features";
import type { Health } from "../types";
import { updateButton } from "../updates";
import { useUpdate } from "../updateState";
import { Icon } from "./Icon";
import { QuickSearch } from "./QuickSearch";

const JOB_LABEL: Record<TrackedJob["kind"], string> = { ingest: "Consume", rebuild: "Rebuild", library: "Library scan" };

/** Commit and build time of a Docker build (absent when run from source). */
function buildStamp(health: Health): string {
  const parts = [health.commit && `commit ${health.commit}`, health.built_at && `built ${health.built_at}`];
  return parts.filter(Boolean).join(" · ") || "Running from source";
}

function JobRow({ job, onDismiss }: { job: TrackedJob; onDismiss: () => void }) {
  const navigate = useNavigate();
  const target = job.kind === "library" ? "/resources?tab=mentioned" : `/consume?job=${job.id}`;
  const total = job.items.length || 1;
  const finished = job.items.filter((i) => i.status === "done" || i.status === "error").length;
  const pct = job.status === "running" ? Math.max(6, Math.round((finished / total) * 85)) : 100;
  return (
    <div className={`job-row ${job.status}`}>
      <button type="button" className="job-main" onClick={() => navigate(target)}>
        <span className="job-title">
          {job.status === "running" && <span className="spinner" />}
          {job.status === "done" && <Icon name="check" size={14} />}
          {job.status === "error" && <Icon name="alert" size={14} />}
          <span className="truncate">
            {JOB_LABEL[job.kind]}
            {job.kind !== "library" && ` · ${job.personName}`}
          </span>
        </span>
        <span className="job-stage truncate">
          {job.status === "error" ? job.error : job.stage ?? "Starting…"}
        </span>
        <span className="job-bar">
          <span style={{ width: `${pct}%` }} />
        </span>
      </button>
      {job.status !== "running" && (
        <button type="button" className="icon-btn tiny" title="Dismiss" onClick={onDismiss}>
          <Icon name="x" size={13} />
        </button>
      )}
    </div>
  );
}

export function Sidebar() {
  const { people, health } = usePeople();
  const { jobs, dismiss } = useJobs();
  const { pending } = useInbox();
  const { info, show } = useUpdate();
  const update = updateButton(info);

  // Without a Gemini key the app still works when every switchable job runs on the local model.
  const allLocal = !!health?.providers && Object.values(health.providers).every((p) => p === "local");
  // Offline mode (SHOGAI_OFFLINE) blocks the cloud, so only an all-local setup is ready.
  const offline = !!health?.offline;
  const modelsReady = !!health && (allLocal || (!offline && health.gemini_configured));
  const statusText = !health
    ? "Backend offline"
    : offline
      ? allLocal
        ? "Offline mode"
        : "Offline: cloud jobs blocked"
      : modelsReady
        ? "Models"
        : "Gemini key missing";

  return (
    <aside className="sidebar">
      <Link to="/" className="brand">
        <span className="brand-mark" aria-hidden="true">
          生涯
        </span>
        <span className="brand-text">
          <strong>Shōgai</strong>
          <small>personal relationship advisor</small>
        </span>
      </Link>

      <QuickSearch />

      <nav className="nav">
        <NavLink to="/" end>
          <Icon name="users" /> People
        </NavLink>
        <NavLink to="/consume">
          <Icon name="consume" /> Consume
        </NavLink>
        <NavLink to="/advisor">
          <Icon name="chat" /> Advisor
        </NavLink>
        <NavLink to="/resources">
          <Icon name="academic" /> Resources
        </NavLink>
        {publicProfile(health) && (
          <NavLink to="/me" title="The notes about you that anyone can read">
            <Icon name="user" /> About me
          </NavLink>
        )}
        <NavLink to="/requests" title="What people asked you on your relay, with one of your keys">
          <Icon name="inbox" /> Requests
          {pending > 0 && (
            <span className="nav-badge" aria-label={`${pending} waiting for your reply`}>
              {pending}
            </span>
          )}
        </NavLink>
        <NavLink to="/usage" title="Tokens each model call used, from data/logs/token_usage.csv">
          <Icon name="chart" /> Token usage
        </NavLink>
        <NavLink to="/models" title="Switch each AI job between Gemini and the local model">
          <Icon name="sparkle" /> Models
        </NavLink>
        <NavLink to="/settings" title="Data folder, updates, feedback and other choices about this app">
          <Icon name="settings" /> Settings
        </NavLink>
      </nav>

      <NavLink to="/circle" className="circle-btn" title="See how the people in your circle are linked">
        <Icon name="graph" /> Your circle
        <span className="count">{people.length}</span>
      </NavLink>

      <div className="side-spacer" />

      {jobs.length > 0 && (
        <div className="jobs-tray">
          <div className="side-head">
            <span>Activity</span>
          </div>
          {jobs.slice(0, 4).map((job) => (
            <JobRow key={job.id} job={job} onDismiss={() => dismiss(job.id)} />
          ))}
        </div>
      )}

      {update && (
        <button type="button" className="update-btn" onClick={() => show(update.dialog)}>
          <Icon name={update.dialog === "news" ? "check" : "refresh"} /> <span className="truncate">{update.label}</span>
        </button>
      )}

      <div className="side-foot" title={health?.data_dir}>
        <span className={`dot ${modelsReady ? "ok" : "bad"}`} />
        <Link
          to="/models"
          className="side-status"
          title={offline ? "Offline mode (SHOGAI_OFFLINE=1): nothing is sent to the cloud" : "Switch models"}
        >
          {statusText}
        </Link>
        {health && (
          <ul className="side-models">
            {modelSet(health.models).map(({ model, uses }) => (
              <li key={model} title={`${model}: ${uses.join(", ")}`}>
                <span className="side-model">{model}</span>
                <span className="side-model-uses">{uses.join(" · ")}</span>
              </li>
            ))}
          </ul>
        )}
        {health && (
          <span className="side-version" title={buildStamp(health)}>
            v{health.version}
          </span>
        )}
      </div>
    </aside>
  );
}

/** Each distinct model in use, with what it does — e.g. qwen for images, Gemini for the rest. */
export function modelSet(models: Health["models"]): { model: string; uses: string[] }[] {
  const notes = models.notes ?? models.analyze; // the local model can take notes; video, audio, papers stay on Gemini
  const roles: [string | null | undefined, string][] = [
    [models.image ?? models.analyze, "images"],
    ...(notes === models.analyze
      ? ([[models.analyze, "notes, video, audio, papers"]] as [string, string][])
      : ([[notes, "notes"], [models.analyze, "video, audio, papers"]] as [string, string][])),
    [models.synthesize, "profiles"],
    [models.advisor, "chat"],
  ];
  const out: { model: string; uses: string[] }[] = [];
  for (const [model, use] of roles) {
    if (!model) continue;
    const entry = out.find((e) => e.model === model);
    if (entry) entry.uses.push(use);
    else out.push({ model, uses: [use] });
  }
  return out;
}
