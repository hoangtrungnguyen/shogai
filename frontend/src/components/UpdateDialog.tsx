import * as Dialog from "@radix-ui/react-dialog";
import { useState } from "react";
import { api } from "../api";
import { IS_MAC } from "../platform";
import { useJobs } from "../state";
import type { UpdateInfo, UpdateOffer } from "../types";
import { downloadLabel, inProgress, progressLabel, updatePercent } from "../updates";
import { useUpdate } from "../updateState";
import { copyText } from "../util";
import { Icon } from "./Icon";
import { Markdown } from "./Markdown";

function day(iso: string): string {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleDateString(undefined, { dateStyle: "long" });
}

function Notes({ notes, page }: { notes: string | null; page: string | null }) {
  return (
    <>
      {notes && <Markdown text={notes} className="update-notes" />}
      {page && (
        <a className="update-page" href={page} target="_blank" rel="noreferrer noopener">
          {notes ? "This version on GitHub" : "What's new, on GitHub"} <Icon name="open" size={14} />
        </a>
      )}
    </>
  );
}

function Ok() {
  return (
    <div className="update-actions">
      <Dialog.Close asChild>
        <button type="button" className="btn primary">
          OK
        </button>
      </Dialog.Close>
    </div>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  const copy = async () => setCopied(await copyText(text));
  return (
    <button type="button" className="btn primary" onClick={() => void copy()}>
      <Icon name={copied ? "check" : "copy"} size={16} /> {copied ? "Copied" : "Copy"}
    </button>
  );
}

/** What to do about the newer version, by phase: download it, wait, restart, or install it by hand. */
function Steps({ info, offer }: { info: UpdateInfo; offer: UpdateOffer }) {
  const { act, busy } = useUpdate();
  const { jobs } = useJobs();
  const [restarting, setRestarting] = useState(false);
  const running = jobs.filter((job) => job.status === "running").length;
  const later = (
    <Dialog.Close asChild>
      <button type="button" className="btn ghost">
        {inProgress(info) ? "Hide" : "Later"}
      </button>
    </Dialog.Close>
  );

  if (offer.problem) {
    return (
      <>
        <p className="banner small">{offer.problem}</p>
        <Ok />
      </>
    );
  }
  if (inProgress(info)) {
    const percent = info.phase === "preparing" ? 100 : updatePercent(info);
    return (
      <>
        <div className="download">
          <div
            className="download-bar downloading"
            role="progressbar"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={percent}
            aria-valuetext={progressLabel(info)}
          >
            <span style={{ width: `${percent}%` }} />
          </div>
          <span className="muted">{progressLabel(info)}</span>
        </div>
        <div className="update-actions">
          <button type="button" className="btn" disabled={busy} onClick={() => void act(api.stopUpdateDownload)}>
            <Icon name="stop" size={16} /> Stop
          </button>
          {later}
        </div>
      </>
    );
  }
  if (info.phase === "ready" && info.command) {
    return (
      <>
        <p>{info.by_hand} You can install the new version yourself. Quit Shōgai, then run this in a terminal:</p>
        <pre className="update-command">{info.command}</pre>
        <div className="update-actions">
          <CopyButton text={info.command} />
          <button
            type="button"
            className="btn"
            disabled={busy}
            onClick={() => void act(() => api.openUpdateInstaller(offer.version))}
          >
            <Icon name="open" size={16} /> Show the package
          </button>
          {later}
        </div>
      </>
    );
  }
  if (info.phase === "ready" && info.by_hand) {
    return (
      <>
        <p>{info.by_hand} You can install the new version yourself:</p>
        <ol className="update-steps">
          <li>Open the installer: a window shows Shogai next to the Applications folder.</li>
          <li>Quit Shōgai.</li>
          <li>In that window, drag Shogai onto Applications, and choose Replace. Then open Shōgai again.</li>
        </ol>
        <div className="update-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => void act(() => api.openUpdateInstaller(offer.version))}
          >
            <Icon name="open" size={16} /> Open the installer
          </button>
          {later}
        </div>
      </>
    );
  }
  if (info.phase === "ready") {
    const restart = async () => setRestarting(await act(() => api.restartToUpdate(offer.version)));
    return (
      <>
        <p>
          {running > 0
            ? `Ready to install once Shōgai has finished ${running === 1 ? "the job" : `the ${running} jobs`} it is working on.`
            : IS_MAC
              ? "Ready to install: Shōgai closes, and opens again as the new version. Save what you are writing first. " +
                "If you choose Later, it is installed when you quit."
              : "Ready to install: Ubuntu asks for your password, then Shōgai closes and opens again as the new version. " +
                "Save what you are writing first. If you choose Later, nothing is installed until you come back here."}
        </p>
        <div className="update-actions">
          <button
            type="button"
            className="btn primary"
            disabled={busy || restarting || running > 0}
            onClick={() => void restart()}
          >
            <Icon name="refresh" size={16} /> {restarting ? "Restarting…" : "Restart now"}
          </button>
          {later}
        </div>
      </>
    );
  }
  return (
    <>
      {info.error && <p className="banner error small">{info.error}</p>}
      <div className="update-actions">
        <button
          type="button"
          className="btn primary"
          disabled={busy}
          onClick={() => void act(() => api.downloadUpdate(offer.version))}
        >
          <Icon name="consume" size={16} /> {downloadLabel(info)}
        </button>
        {later}
      </div>
    </>
  );
}

/** The newer version (what's new in it, and installing it), or, after an update, what this one brought. Only the user
 *  opens it: from the sidebar, the Settings page, or Shōgai ▸ Check for Updates…. */
export function UpdateDialog() {
  const { info, act, busy, error, dialog, show } = useUpdate();
  if (!info) return null;
  const { offer } = info;

  const close = () => {
    show(undefined);
    if (dialog === "news") void act(api.updateSeen);
  };
  return (
    <Dialog.Root open={!!dialog} onOpenChange={(open) => !open && close()}>
      <Dialog.Portal>
        <Dialog.Overlay className="dialog-overlay" />
        <Dialog.Content className="consent card update-dialog" aria-describedby={undefined}>
          {dialog === "news" ? (
            <>
              <Dialog.Title className="consent-title">Shōgai is now {info.version}</Dialog.Title>
              <p className="muted">{info.updated_from && `Updated from ${info.updated_from}. `}Your data is as it was.</p>
              <Notes notes={info.notes} page={info.page} />
            </>
          ) : offer ? (
            <>
              <Dialog.Title className="consent-title">Shōgai {offer.version} is out</Dialog.Title>
              <p className="muted">
                Published {day(offer.published)}. You have {info.version}.
              </p>
              <Notes notes={offer.notes} page={offer.page} />
            </>
          ) : (
            <Dialog.Title className="consent-title">
              {busy ? "Looking for a new version…" : error ? "Can't look for a new version" : "Shōgai is up to date"}
            </Dialog.Title>
          )}
          {error && <p className="banner error small">{error}</p>}
          {dialog === "update" && offer ? (
            <Steps info={info} offer={offer} />
          ) : (
            <>
              {dialog === "update" && !busy && !error && <p>{info.version} is the newest version.</p>}
              <Ok />
            </>
          )}
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
