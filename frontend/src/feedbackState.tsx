// Feedback (TSK-009.10): the user's choice, the quick form's timing and the page counts, shared by the consent dialog,
// the quick form and the Settings page. Everything goes through the app's own server (its CSP allows nothing else);
// the server counts and sends only once the user has allowed it.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { useLocation } from "react-router-dom";
import { api } from "./api";
import { PROMPT_AFTER_MS, routeTemplate } from "./feedback";
import { usePeople } from "./state";
import type { FeedbackInfo } from "./types";

interface FeedbackCtx {
  info?: FeedbackInfo; // undefined: feedback is off, or the server has not answered yet
  refresh: () => Promise<FeedbackInfo | undefined>;
  setConsent: (allow: boolean) => Promise<void>;
  formOpen: boolean;
  openForm: () => void;
  closeForm: () => void;
}

const Ctx = createContext<FeedbackCtx | null>(null);

export function useFeedback(): FeedbackCtx {
  const ctx = useContext(Ctx);
  if (!ctx) throw new Error("useFeedback outside FeedbackProvider");
  return ctx;
}

export function FeedbackProvider({ children }: { children: ReactNode }) {
  const { health } = usePeople();
  const on = !!health?.feedback;
  const [info, setInfo] = useState<FeedbackInfo>();
  const [formOpen, setFormOpen] = useState(false);
  const location = useLocation();
  const counted = useRef<string | undefined>(undefined);
  const prompted = useRef(false);

  const refresh = useCallback(async () => {
    const next = await api.feedback().catch(() => undefined);
    setInfo(next);
    return next;
  }, []);

  useEffect(() => {
    if (on) void refresh();
    else setInfo(undefined);
  }, [on, refresh]);

  const setConsent = useCallback(async (allow: boolean) => {
    setInfo(await api.setFeedbackConsent(allow));
    if (!allow) setFormOpen(false);
  }, []);

  // Each page opened, by its route template only (never the path, which can name a person).
  const allowed = info?.consent === true;
  useEffect(() => {
    if (!allowed || counted.current === location.key) return;
    counted.current = location.key;
    void api.countPage(routeTemplate(location.pathname)).catch(() => undefined);
  }, [allowed, location.key, location.pathname]);

  // About two minutes in, once per launch: the server says whether the quick form is due (at most twice a week).
  useEffect(() => {
    if (!allowed || prompted.current) return;
    const timer = window.setTimeout(() => {
      prompted.current = true;
      void refresh().then((latest) => {
        if (latest?.consent === true && latest.prompt_due) setFormOpen(true);
      });
    }, PROMPT_AFTER_MS);
    return () => window.clearTimeout(timer);
  }, [allowed, refresh]);

  const openForm = useCallback(() => setFormOpen(true), []);
  const closeForm = useCallback(() => setFormOpen(false), []);
  const value = useMemo(
    () => ({ info, refresh, setConsent, formOpen, openForm, closeForm }),
    [info, refresh, setConsent, formOpen, openForm, closeForm],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}
