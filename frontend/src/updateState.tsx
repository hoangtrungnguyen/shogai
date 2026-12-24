// Updates of the Mac app: the server finds, downloads and checks a new version (backend/shogai/updates.py) and the app's
// shell puts it in place. Here: what the server knows, shared by the sidebar, the dialog and the Settings page.
import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from "react";
import { api } from "./api";
import { usePeople } from "./state";
import type { UpdateInfo } from "./types";
import { inProgress, updatesOff, type UpdateDialogKind } from "./updates";

interface UpdateCtx {
  info?: UpdateInfo; // undefined: this copy does not update itself, or the server has not answered yet
  /** Do something and show the server's answer. Whether it worked; if not, `error` says why. */
  act: (change: () => Promise<UpdateInfo>) => Promise<boolean>;
  busy: boolean;
  error?: string;
  dialog?: UpdateDialogKind;
  show: (dialog: UpdateDialogKind | undefined) => void;
}

const Ctx = createContext<UpdateCtx | null>(null);

export function useUpdate(): UpdateCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useUpdate outside UpdateProvider");
  return ctx;
}

export function UpdateProvider({ children }: { children: ReactNode }) {
  const { health } = usePeople();
  const on = !!health?.updates;
  const [info, setInfo] = useState<UpdateInfo>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [dialog, setDialog] = useState<UpdateDialogKind>();

  const act = useCallback(async (change: () => Promise<UpdateInfo>) => {
    setBusy(true);
    setError(undefined);
    try {
      setInfo(await change());
      return true;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return false;
    } finally {
      setBusy(false);
    }
  }, []);
  const show = useCallback((next: UpdateDialogKind | undefined) => {
    setError(undefined);
    setDialog(next);
  }, []);

  // Every second while a download runs; else every minute, for what the server's daily check found.
  const following = inProgress(info);
  useEffect(() => {
    if (!on) return setInfo(undefined);
    const look = () => void api.update().then(setInfo).catch(() => undefined); // no answer: keep the last one
    look();
    const timer = window.setInterval(look, following ? 1000 : 60_000);
    return () => window.clearInterval(timer);
  }, [on, following]);

  // Shōgai ▸ Check for Updates… in the menu bar (desktop/src/main.rs).
  const offline = health?.offline;
  useEffect(() => {
    const onMenu = () => {
      if (!on) return window.alert(updatesOff(offline));
      show("update");
      void act(api.checkForUpdate);
    };
    window.addEventListener("shogai:check-updates", onMenu);
    return () => window.removeEventListener("shogai:check-updates", onMenu);
  }, [on, offline, act, show]);

  const value = useMemo(() => ({ info, act, busy, error, dialog, show }), [info, act, busy, error, dialog, show]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
