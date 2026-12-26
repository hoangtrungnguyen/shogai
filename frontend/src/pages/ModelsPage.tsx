import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { Icon } from "../components/Icon";
import { DownloadBar } from "../components/ModelSetup";
import { downloadAction, downloadPercent } from "../download";
import { KEY_STORE } from "../platform";
import { usePeople } from "../state";
import type { ContextOption, LocalModelStatus, ModelJob, ModelsInfo, Provider } from "../types";

// "gemini" means the cloud: Gemini, or for photos the vision model set by SHOGAI_VISION_API_KEY.
const PROVIDER_NAME: Record<Provider, string> = { gemini: "Cloud", local: "Local" };

/** What is wrong with running this job where it is set to run, if anything. */
function jobWarning(job: ModelJob, info: ModelsInfo): string | undefined {
  if (job.provider === "gemini" && info.offline) return "Offline mode blocks the cloud: switch this job to Local.";
  if (job.provider === "gemini" && !job.cloud_ready)
    return info.gemini.key_editable
      ? "No Gemini key: add yours above, or switch this job to Local."
      : "No Gemini key: add GEMINI_API_KEY to backend/.env.";
  const download = info.local.download;
  if (job.provider === "local" && info.local.can_manage && download.state === "downloading")
    return `The local model is downloading (${downloadPercent(download)}%)…`;
  if (job.provider === "local" && info.local.can_manage && download.state !== "ready")
    return "The local model isn't downloaded yet: download it above.";
  if (job.provider === "local" && info.local.starting) return "The local model is starting…";
  if (job.provider === "local" && !info.local.reachable) return "The local model isn't running.";
  if (job.job === "image" && job.provider === "local" && info.local.vision === false)
    return "The local model was started without vision (SHOGAI_LOCAL_LLM_VISION=off).";
  return undefined;
}

const k = (tokens: number) => `${Math.round(tokens / 1024)}k`;

function optionLabel(o: ContextOption): string {
  return `${k(o.tokens)} tokens${o.ram_mb ? ` · ${o.ram_mb.toLocaleString()} MB` : ""}`;
}

/** The model's files: progress, and Download / Resume / Retry or Pause, until they are all here. */
function DownloadRow({
  local,
  busy,
  onDownload,
  onPause,
}: {
  local: LocalModelStatus;
  busy: boolean;
  onDownload: () => void;
  onPause: () => void;
}) {
  const download = local.download;
  const action = downloadAction(download.state);
  return (
    <div className="models-download">
      <DownloadBar download={download} />
      <div className="models-context">
        {action && (
          <button type="button" className="btn small primary" disabled={busy} onClick={onDownload}>
            <Icon name="refresh" size={14} /> {action}
          </button>
        )}
        {download.state === "downloading" && (
          <button type="button" className="btn small ghost" disabled={busy} onClick={onPause}>
            <Icon name="pause" size={14} /> Pause
          </button>
        )}
        <span className="muted">
          From Hugging Face, checked against its SHA256 before use
          {download.folder && (
            <>
              {" "}
              · <code>{download.folder}</code>
            </>
          )}
        </span>
      </div>
      {download.state === "failed" && download.error && (
        <p className="models-warning">
          <Icon name="alert" size={13} /> {download.error}
        </p>
      )}
    </div>
  );
}

function LocalCard({
  local,
  busy,
  onStart,
  onStop,
  onDownload,
  onPause,
}: {
  local: LocalModelStatus;
  busy: boolean;
  onStart: (tokens: number) => void;
  onStop: () => void;
  onDownload: () => void;
  onPause: () => void;
}) {
  const [picked, setPicked] = useState(local.saved_context ?? local.context);
  const running = local.reachable || local.starting;
  const failed = local.exit_code !== null && !!local.log_tail;
  const needsDownload = local.can_manage && !running && local.download.state !== "ready";
  let action = "Start";
  if (running) action = picked === local.context ? "Restart" : `Restart with ${k(picked)}`;

  return (
    <div className="card models-provider">
      <div className="models-provider-head">
        <span className={`dot ${local.reachable ? "ok" : local.starting ? "idle" : "bad"}`} />
        <strong>Local</strong>
        <span className="muted">on this computer</span>
      </div>
      {local.reachable ? (
        <p>
          <code>{local.model ?? local.name}</code> at <code>{local.url}</code>
          {local.vision === true && " · sees images"}
          {local.vision === false && " · no vision"}
          {" · "}
          <strong>{local.context.toLocaleString()}</strong>-token context
        </p>
      ) : local.starting ? (
        <p>Starting… loading the model.</p>
      ) : needsDownload ? (
        <p>Not downloaded yet: Qwen3.5-0.8B with its vision projector, so it reads photos too.</p>
      ) : (
        <p>Not running.</p>
      )}

      {needsDownload && <DownloadRow local={local} busy={busy} onDownload={onDownload} onPause={onPause} />}

      {local.can_manage ? (
        <div className="models-context">
          <label>
            <span className="muted">Context window</span>
            <select value={picked} disabled={busy} onChange={(e) => setPicked(Number(e.target.value))}>
              {local.options.map((o) => (
                <option key={o.tokens} value={o.tokens}>
                  {optionLabel(o)}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className="btn small primary"
            disabled={busy || needsDownload}
            title={needsDownload ? "Download the model first" : undefined}
            onClick={() => onStart(picked)}
          >
            <Icon name="refresh" size={14} /> {action}
          </button>
          {running && (
            <button type="button" className="btn small ghost" disabled={busy} onClick={onStop}>
              <Icon name="stop" size={14} /> Stop
            </button>
          )}
        </div>
      ) : (
        <p className="muted">
          {local.unavailable} To change the context, start it yourself:{" "}
          <code>SHOGAI_LOCAL_LLM_CTX={picked} ./scripts/local-llm.sh</code>
        </p>
      )}
      {failed && (
        <div className="banner error small models-log">
          <Icon name="alert" size={14} />
          <div>
            <span>The local model stopped (exit code {local.exit_code}). End of data/logs/local-llm.log:</span>
            <pre>{local.log_tail}</pre>
          </div>
        </div>
      )}
      <p className="muted">
        Private and works offline, but finds about a third of what Gemini finds in a note. A bigger context fits more
        of your circle and longer notes, and takes more memory; restarting takes a few seconds. The app stops it
        when you quit (run from source, it keeps running); use Stop to free its memory sooner.
      </p>
    </div>
  );
}

/** The app's key field: the key goes to the keychain (on Ubuntu, the keyring), and only its last four characters come back. */
function KeyForm({ busy, onSave, label }: { busy: boolean; onSave: (key: string) => void; label: string }) {
  const [key, setKey] = useState("");
  return (
    <form
      className="models-context models-key"
      onSubmit={(e) => {
        e.preventDefault();
        if (key.trim()) onSave(key);
      }}
    >
      <input
        type="password"
        value={key}
        onChange={(e) => setKey(e.target.value)}
        placeholder="Paste your Gemini API key"
        aria-label="Gemini API key"
        autoComplete="off"
        spellCheck={false}
        disabled={busy}
      />
      <button type="submit" className="btn small primary" disabled={busy || !key.trim()}>
        <Icon name="check" size={14} /> {label}
      </button>
    </form>
  );
}

function GeminiCard({
  info,
  busy,
  onSaveKey,
  onRemoveKey,
}: {
  info: ModelsInfo;
  busy: boolean;
  onSaveKey: (key: string) => void;
  onRemoveKey: () => void;
}) {
  const { gemini } = info;
  const hint = gemini.key_hint ? ` (ending ${gemini.key_hint})` : "";
  let status = "No API key: set GEMINI_API_KEY in backend/.env and restart.";
  if (gemini.key_source === "app") status = `API key saved in ${KEY_STORE}${hint}.`;
  else if (gemini.key_source === "env") status = `API key from GEMINI_API_KEY${hint}.`;
  else if (gemini.key_editable) status = "No API key yet.";
  return (
    <div className="card models-provider">
      <div className="models-provider-head">
        <span className={`dot ${gemini.configured && !info.offline ? "ok" : "bad"}`} />
        <strong>Gemini</strong>
        <span className="muted">cloud</span>
      </div>
      <p>{info.offline ? `Blocked by offline mode (SHOGAI_OFFLINE=1). ${status}` : status}</p>
      {gemini.key_error && (
        <p className="models-warning">
          <Icon name="alert" size={13} /> {gemini.key_error}
        </p>
      )}
      {gemini.key_editable &&
        (gemini.key_source === "app" ? (
          <div className="models-context">
            <button
              type="button"
              className="btn small ghost"
              disabled={busy}
              onClick={() => {
                if (window.confirm(`Remove the Gemini API key from ${KEY_STORE}? Jobs set to Cloud stop working.`))
                  onRemoveKey();
              }}
            >
              <Icon name="trash" size={14} /> Remove key
            </button>
          </div>
        ) : (
          <>
            <KeyForm busy={busy} onSave={onSaveKey} label={gemini.key_source === "env" ? "Save instead" : "Save"} />
            <p className="muted">
              Get a key at{" "}
              <a href="https://aistudio.google.com/apikey" target="_blank" rel="noreferrer">
                Google AI Studio
              </a>
              . It is kept in {KEY_STORE}, not in your data folder or its backups.
            </p>
          </>
        ))}
      <p className="muted">
        Best quality. Your notes, photos and questions are sent to Google for the jobs it runs.
      </p>
    </div>
  );
}

function StatusCards({
  info,
  busy,
  onStart,
  onStop,
  onDownload,
  onPause,
  onSaveKey,
  onRemoveKey,
}: {
  info: ModelsInfo;
  busy: boolean;
  onStart: (tokens: number) => void;
  onStop: () => void;
  onDownload: () => void;
  onPause: () => void;
  onSaveKey: (key: string) => void;
  onRemoveKey: () => void;
}) {
  return (
    <div className="models-status">
      <GeminiCard info={info} busy={busy} onSaveKey={onSaveKey} onRemoveKey={onRemoveKey} />
      <LocalCard
        local={info.local}
        busy={busy}
        onStart={onStart}
        onStop={onStop}
        onDownload={onDownload}
        onPause={onPause}
      />
    </div>
  );
}

export function ModelsPage() {
  const { refreshHealth } = usePeople();
  const [info, setInfo] = useState<ModelsInfo>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState<string>(); // the job (or "all") being switched

  const load = useCallback(async () => {
    try {
      setInfo(await api.models());
      setError(undefined);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // While the local model starts, check every 2 seconds until it answers (or fails);
  // while it downloads, every second; when the download ends the sidebar's health is refreshed too.
  const starting = !!info?.local.starting;
  const downloading = info?.local.download.state === "downloading";
  useEffect(() => {
    if (!starting && !downloading) return;
    const timer = window.setInterval(() => void load(), downloading ? 1000 : 2000);
    return () => window.clearInterval(timer);
  }, [starting, downloading, load]);
  useEffect(() => {
    if (!downloading) void refreshHealth();
  }, [downloading, refreshHealth]);

  const apply = async (key: string, change: () => Promise<ModelsInfo>) => {
    setBusy(key);
    try {
      setInfo(await change());
      setError(undefined);
      void refreshHealth(); // the sidebar lists the models in use
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(undefined);
    }
  };

  const setAll = (provider: Provider) =>
    apply("all", () => api.setModels(Object.fromEntries((info?.jobs ?? []).map((j) => [j.job, provider]))));
  const allOn = (provider: Provider) => !!info && info.jobs.every((j) => j.provider === provider);
  const anySaved = !!info && info.jobs.some((j) => j.saved);

  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>Models</h1>
          <p className="sub">
            Choose who runs each AI job: a cloud model (Gemini), or the local model on this computer. A switch applies to
            the next request, no restart needed, and is saved in <code>data/settings/models.json</code>.
          </p>
        </div>
        <div className="head-actions">
          <button type="button" className="btn ghost" onClick={() => void load()} disabled={!!busy}>
            <Icon name="refresh" size={16} /> Check again
          </button>
        </div>
      </header>

      {error && (
        <div className="banner error">
          <Icon name="alert" size={16} /> <span>{error}</span>
        </div>
      )}

      {info?.offline && (
        <div className="banner info">
          <Icon name="alert" size={16} />{" "}
          <span>
            Offline mode is on (<code>SHOGAI_OFFLINE=1</code>): nothing is sent to Gemini, the vision API or the
            internet. Jobs set to Cloud fail until you switch them to Local.
          </span>
        </div>
      )}

      {info && (
        <>
          <StatusCards
            info={info}
            busy={!!busy}
            onStart={(tokens) => void apply("local", () => api.startLocalModel(tokens))}
            onStop={() => void apply("local", api.stopLocalModel)}
            onDownload={() => void apply("local", api.downloadLocalModel)}
            onPause={() => void apply("local", api.pauseLocalModelDownload)}
            onSaveKey={(key) => void apply("key", () => api.setGeminiKey(key))}
            onRemoveKey={() => void apply("key", api.removeGeminiKey)}
          />

          <div className="models-bulk">
            <span className="muted">All jobs:</span>
            <button
              type="button"
              className="btn small"
              disabled={!!busy || allOn("gemini")}
              onClick={() => void setAll("gemini")}
            >
              Cloud
            </button>
            <button
              type="button"
              className="btn small"
              disabled={!!busy || allOn("local")}
              onClick={() => void setAll("local")}
            >
              Local
            </button>
            <button
              type="button"
              className="btn small ghost"
              disabled={!!busy || !anySaved}
              onClick={() => void apply("all", api.resetModels)}
              title="Forget the switches made here; every job follows backend/.env again"
            >
              <Icon name="history" size={14} /> Back to .env
            </button>
          </div>

          <div className="card models-jobs">
            {info.jobs.map((job) => {
              const warning = jobWarning(job, info);
              return (
                <div className="models-job" key={job.job}>
                  <div className="models-job-text">
                    <strong>{job.label}</strong>
                    <span className="muted">{job.description}</span>
                    <span className="models-job-model">
                      <code>{job.model}</code>
                      {job.saved && job.provider !== job.default && (
                        <span className="muted"> · .env says {PROVIDER_NAME[job.default]}</span>
                      )}
                    </span>
                    {warning && (
                      <span className="models-warning">
                        <Icon name="alert" size={13} /> {warning}
                      </span>
                    )}
                  </div>
                  <div className="segmented" role="group" aria-label={`Who runs ${job.label}`}>
                    {(["gemini", "local"] as const).map((provider) => (
                      <button
                        key={provider}
                        type="button"
                        className={job.provider === provider ? "active" : ""}
                        aria-pressed={job.provider === provider}
                        disabled={!!busy}
                        onClick={() =>
                          job.provider !== provider &&
                          void apply(job.job, () => api.setModels({ [job.job]: provider }))
                        }
                      >
                        {PROVIDER_NAME[provider]}
                      </button>
                    ))}
                  </div>
                </div>
              );
            })}
          </div>

          <p className="muted models-note">
            Always on Gemini, because the local model reads only text and images: {info.always_gemini.join(", ")}
            {info.offline ? " (blocked in offline mode)" : ""}.
            Source notes record which model wrote them, and the Token usage page lists local calls under{" "}
            <code>local</code>.
          </p>
        </>
      )}
    </div>
  );
}
