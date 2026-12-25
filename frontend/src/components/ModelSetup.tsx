import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api";
import { downloadAction, downloadLabel, downloadPercent, readSetupChoice, SETUP_KEY, setupPlan } from "../download";
import type { SetupChoice } from "../download";
import { THIS_COMPUTER } from "../platform";
import { usePeople } from "../state";
import type { DownloadStatus } from "../types";
import { Icon } from "./Icon";

const storage = () => (typeof localStorage === "undefined" ? undefined : localStorage);

function remember(choice: SetupChoice) {
  try {
    storage()?.setItem(SETUP_KEY, choice);
  } catch {
    // private mode: the screen comes back next launch, nothing worse
  }
}

/** A bar with the download's progress, and its words for screen readers. */
export function DownloadBar({ download }: { download: DownloadStatus }) {
  const percent = downloadPercent(download);
  return (
    <div className="download">
      <div
        className={`download-bar ${download.state}`}
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={downloadLabel(download)}
      >
        <span style={{ width: `${percent}%` }} />
      </div>
      <span className="muted">{downloadLabel(download)}</span>
    </div>
  );
}

/** The Mac app's first-launch step: download the local model (the app's install has no step of its own). It starts
 *  by itself; the user can go on in the background or skip. A failed download offers Retry, here and on the Models
 *  page, and the app works without it (TSK-009.5). */
export function ModelSetup({ onVisibleChange }: { onVisibleChange?: (visible: boolean) => void } = {}) {
  const { health, refreshHealth } = usePeople();
  const [choice, setChoice] = useState(() => readSetupChoice(storage()));
  const [download, setDownload] = useState<DownloadStatus>();
  const [error, setError] = useState<string>();
  const [busy, setBusy] = useState(false);
  const [closed, setClosed] = useState(false);
  // Decided once, from the first health answer: a download started later on the Models page opens no screen here.
  const [plan, setPlan] = useState<{ show: boolean; start: boolean }>();
  const started = useRef(false);
  const state = download?.state ?? health?.local_model;

  const act = useCallback(
    async (change: () => Promise<DownloadStatus>) => {
      setBusy(true);
      try {
        setDownload(await change());
        setError(undefined);
      } catch (e) {
        setError(e instanceof Error ? e.message : String(e));
      } finally {
        setBusy(false);
      }
    },
    [],
  );
  const start = useCallback(() => act(async () => (await api.downloadLocalModel()).local.download), [act]);

  useEffect(() => {
    if (health && !plan) setPlan(setupPlan(health.desktop, health.local_model, choice));
  }, [health, plan, choice]);

  // At launch: start (or resume) the download once, on the screen or, after "background", out of sight.
  useEffect(() => {
    if (!plan?.start || started.current) return;
    started.current = true;
    void start();
  }, [plan, start]);

  // While it downloads, on the screen or in the background, follow it every second; when it ends the app's health
  // (the sidebar, the Models page's warnings) learns the model is there.
  const visible = !!plan?.show && !closed && choice === undefined;
  const downloading = state === "downloading" && (visible || choice === "background");
  useEffect(() => {
    if (!downloading) return;
    const timer = window.setInterval(() => {
      void api
        .localModelDownload()
        .then((d) => {
          setDownload(d);
          if (d.state !== "downloading") void refreshHealth();
        })
        .catch(() => undefined);
    }, 1000);
    return () => window.clearInterval(timer);
  }, [downloading, refreshHealth]);

  // Tell the app whether the screen is up, once it has decided (the consent dialog waits for it).
  useEffect(() => {
    if (plan) onVisibleChange?.(visible);
  }, [plan, visible, onVisibleChange]);

  if (!visible) return null;

  const choose = (next: SetupChoice) => {
    remember(next);
    setChoice(next);
    if (next === "skipped" && downloading) void act(async () => (await api.pauseLocalModelDownload()).local.download);
  };
  const action = state ? downloadAction(state) : undefined;
  const failed = state === "failed" ? download?.error : undefined;

  return (
    <div className="setup" role="dialog" aria-modal="true" aria-labelledby="setup-title">
      <div className="setup-box card">
        <div className="enso small" aria-hidden="true" />
        <h2 id="setup-title">{state === "ready" ? "The local model is ready" : "Setting up the local model"}</h2>
        <p>
          Shōgai downloads its AI model once from Hugging Face: Qwen3.5-0.8B, which also reads photos (738 MB). It runs
          on {THIS_COMPUTER}, so what you give it stays here. Gemini, in the cloud, finds more but needs your key: add it on
          the Models page.
        </p>
        {download && <DownloadBar download={download} />}
        {(failed || error) && (
          <div className="banner error small">
            <Icon name="alert" size={14} /> <span>{failed ?? error}</span>
          </div>
        )}
        <div className="setup-actions">
          {state === "ready" ? (
            <button type="button" className="btn primary" onClick={() => setClosed(true)}>
              <Icon name="check" size={16} /> Start using Shōgai
            </button>
          ) : (
            <>
              {action && (
                <button type="button" className="btn primary" disabled={busy} onClick={() => void start()}>
                  <Icon name="refresh" size={16} /> {action}
                </button>
              )}
              {downloading && (
                <button type="button" className="btn" onClick={() => choose("background")}>
                  Continue in the background
                </button>
              )}
              <button type="button" className="btn ghost" disabled={busy} onClick={() => choose("skipped")}>
                Skip: use Gemini only
              </button>
            </>
          )}
        </div>
        {state !== "ready" && (
          <p className="muted small-print">
            Stopped or skipped downloads continue where they left off: Models ▸ Local ▸ {action ?? "Resume"}.
          </p>
        )}
      </div>
    </div>
  );
}
