import type {
  ChatEvent,
  Correction,
  DownloadStatus,
  FeedbackInfo,
  GreenFlagReport,
  ReviewEvent,
  GraphData,
  Health,
  UsageSummary,
  InfoRequest,
  LibraryData,
  MeInfo,
  ModelsInfo,
  Provider,
  PersonProperties,
  JobSnapshot,
  LinkResult,
  FollowUp,
  FollowUpInput,
  MediaFile,
  NoteSearch,
  Org,
  OrgMemberInput,
  OrgProperties,
  OrgSummary,
  Person,
  PersonSummary,
  PublicFileDetail,
  PublicInfo,
  RelayInfo,
  RelayKey,
  RelaySyncResult,
  RequestCounts,
  RequestList,
  RequestStatus,
  ResourceDetail,
  ResourceInput,
  ResourceSummary,
  SourceDetail,
  SourceKind,
  SourceObservations,
  SourceRecord,
  UpdateInfo,
  Subject,
} from "./types";
import { cleanQuestion } from "./ask/question";
import type { Observation } from "./observations";
import type { FolderPlan, PlannedPerson } from "./organize";
import { reach } from "./reach";
import { orgRef, subjectPath } from "./subjects";

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function send(path: string, init?: RequestInit): Promise<Response> {
  const res = await reach(path, init);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, detail || `HTTP ${res.status}`);
  }
  return res;
}

const request = async <T>(path: string, init?: RequestInit): Promise<T> => (await send(path, init)).json() as Promise<T>;

const json = (method: string, body: unknown): RequestInit => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

/** A person by their slug, or an organization by its ref: what both have (sources, media…) takes either. */
const p = (ref: string) => `/api${subjectPath(ref)}`;
/** What only organizations have, by slug. */
const o = (slug: string) => p(orgRef(slug));
/** A file in the public folder: each path segment encoded, the slashes kept. */
const pf = (path: string) => path.split("/").map(encodeURIComponent).join("/");
const res = (slug: string) => `/api/resources/${encodeURIComponent(slug)}`;
const r = (id: string) => `/api/requests/${encodeURIComponent(id)}`;

export const api = {
  health: () => request<Health>("/api/health"),
  models: () => request<ModelsInfo>("/api/models"),
  /** Switch jobs between providers; null puts a job back on its .env default. */
  setModels: (providers: Record<string, Provider | null>) =>
    request<ModelsInfo>("/api/models", json("PUT", { providers })),
  resetModels: () => request<ModelsInfo>("/api/models", { method: "DELETE" }),
  /** (Re)start the local model with a context window of this many tokens. */
  startLocalModel: (context: number) => request<ModelsInfo>("/api/models/local/start", json("POST", { context })),
  stopLocalModel: () => request<ModelsInfo>("/api/models/local/stop", { method: "POST" }),
  /** Download the local model's files, or resume a partial download; returns at once. */
  downloadLocalModel: () => request<ModelsInfo>("/api/models/local/download", { method: "POST" }),
  pauseLocalModelDownload: () => request<ModelsInfo>("/api/models/local/download", { method: "DELETE" }),
  localModelDownload: () => request<DownloadStatus>("/api/models/local/download"),
  // The Mac app keeps the Gemini key in the keychain; from source it is GEMINI_API_KEY in backend/.env.
  setGeminiKey: (key: string) => request<ModelsInfo>("/api/models/gemini-key", json("PUT", { key })),
  removeGeminiKey: () => request<ModelsInfo>("/api/models/gemini-key", { method: "DELETE" }),
  // The Mac app's own updates. A download runs in the background: follow it with update().
  update: () => request<UpdateInfo>("/api/update"),
  checkForUpdate: () => request<UpdateInfo>("/api/update/check", { method: "POST" }),
  setUpdateAuto: (auto: boolean) => request<UpdateInfo>("/api/update/auto", json("PUT", { auto })),
  downloadUpdate: (version: string) => request<UpdateInfo>("/api/update/download", json("POST", { version })),
  stopUpdateDownload: () => request<UpdateInfo>("/api/update/download", { method: "DELETE" }),
  /** Close the app, put the downloaded version in place and open it. */
  restartToUpdate: (version: string) => request<UpdateInfo>("/api/update/restart", json("POST", { version })),
  /** Open the downloaded DMG in the Finder, where the app can't replace itself. */
  openUpdateInstaller: (version: string) => request<UpdateInfo>("/api/update/installer", json("POST", { version })),
  updateSeen: () => request<UpdateInfo>("/api/update/seen", { method: "POST" }),
  /** Whom each file of a folder is about; creates nothing. */
  planFolder: (files: { path: string; size: number; head: string }[]) =>
    request<FolderPlan>("/api/organize/plan", json("POST", { files })),
  usage: (limit = 200, since?: string) =>
    request<UsageSummary>(`/api/usage?limit=${limit}${since ? `&since=${encodeURIComponent(since)}` : ""}`),
  people: () => request<PersonSummary[]>("/api/people"),
  person: (slug: string) => request<Person>(p(slug)),
  /** A person or an organization, for the pages that take both. */
  subject: (ref: string) => request<Subject>(p(ref)),
  createPerson: (body: { name: string; relationship?: string; aliases?: string[]; tags?: string[] }) =>
    request<Person>("/api/people", json("POST", body)),
  /** Save the profile's Markdown file. */
  saveRaw: <T extends Subject>(ref: string, markdown: string) => request<T>(p(ref), json("PUT", { markdown })),
  /** Save the user's intention for the relationship (intention.md); empty removes it. */
  setIntention: (slug: string, markdown: string) =>
    request<Person>(`${p(slug)}/intention`, json("PUT", { markdown })),
  /** The last Green flags reading of the person, or null. */
  greenFlags: (slug: string) => request<{ report: GreenFlagReport | null }>(`${p(slug)}/green-flags`),
  /** Read everything about the person and write a new Green flags reading (takes a while). */
  assessGreenFlags: (slug: string) =>
    request<{ report: GreenFlagReport }>(`${p(slug)}/green-flags`, { method: "POST" }),
  updateProperties: (slug: string, props: Partial<PersonProperties>) =>
    request<Person>(`${p(slug)}/properties`, json("PATCH", props)),
  /** Replace the nicknames; the server tidies them and leaves out the name itself. */
  setAliases: <T extends Subject>(ref: string, aliases: string[]) =>
    request<T>(`${p(ref)}/aliases`, json("PUT", { aliases })),
  /** Add a check-in or a promise to the person's follow-ups.md; it puts them on the follow-up list. */
  addFollowUp: (slug: string, input: FollowUpInput) =>
    request<Person & { added: FollowUp }>(`${p(slug)}/follow-ups`, json("POST", input)),
  /** Tick a follow-up off (or reopen it); the last open one done takes them off the follow-up list. */
  setFollowUpDone: (slug: string, id: string, done: boolean) =>
    request<Person>(`${p(slug)}/follow-ups/${encodeURIComponent(id)}`, json("PATCH", { done })),
  deleteFollowUp: (slug: string, id: string) =>
    request<Person>(`${p(slug)}/follow-ups/${encodeURIComponent(id)}`, { method: "DELETE" }),
  deletePerson: (slug: string) => request<{ deleted: string }>(p(slug), { method: "DELETE" }),
  orgs: () => request<OrgSummary[]>("/api/orgs"),
  org: (slug: string) => request<Org>(o(slug)),
  createOrg: (body: { name: string; relationship?: string }) => request<Org>("/api/orgs", json("POST", body)),
  deleteOrg: (slug: string) => request<{ deleted: string }>(o(slug), { method: "DELETE" }),
  updateOrgProperties: (slug: string, props: Partial<OrgProperties>) =>
    request<Org>(`${o(slug)}/properties`, json("PATCH", props)),
  /** Add someone to the organization's people (orgs/<slug>/members.md). */
  addMember: (slug: string, who: OrgMemberInput) => request<Org>(`${o(slug)}/members`, json("POST", who)),
  setMember: (slug: string, id: string, who: OrgMemberInput) =>
    request<Org>(`${o(slug)}/members/${encodeURIComponent(id)}`, json("PUT", who)),
  removeMember: (slug: string, id: string) =>
    request<Org>(`${o(slug)}/members/${encodeURIComponent(id)}`, { method: "DELETE" }),
  rebuild: (slug: string) => request<JobSnapshot>(`${p(slug)}/rebuild`, { method: "POST" }),
  sources: (slug: string) => request<SourceRecord[]>(`${p(slug)}/sources`),
  source: (slug: string, id: string) => request<SourceDetail>(`${p(slug)}/sources/${encodeURIComponent(id)}`),
  deleteSource: (slug: string, id: string) =>
    request<{ deleted: string }>(`${p(slug)}/sources/${encodeURIComponent(id)}`, { method: "DELETE" }),
  /** The observations the AI model wrote in a source note, as data to correct. */
  observations: (slug: string, id: string) =>
    request<SourceObservations>(`${p(slug)}/sources/${encodeURIComponent(id)}/observations`),
  /** Replace them with the user's corrected list; `change` (undoable) is null when nothing changed. */
  saveObservations: (slug: string, id: string, observations: Observation[]) =>
    request<SourceObservations & { change: Correction | null }>(
      `${p(slug)}/sources/${encodeURIComponent(id)}/observations`,
      json("PUT", { observations }),
    ),
  media: (slug: string) => request<MediaFile[]>(`${p(slug)}/media`),
  /** Move a stored original, and the source notes made from it, to data/.trash. */
  deleteMedia: (slug: string, name: string) =>
    request<{ deleted: string; sources: string[]; avatar_cleared: boolean }>(
      `${p(slug)}/media/${encodeURIComponent(name)}`,
      { method: "DELETE" },
    ),
  /** The notes that mention every word of `q` (accents optional), one hit per note, best first. */
  searchNotes: (q: string, limit: number, signal?: AbortSignal) =>
    request<NoteSearch>(`/api/search?${new URLSearchParams({ q, limit: String(limit) })}`, { signal }),
  jobs: () => request<JobSnapshot[]>("/api/jobs"),
  graph: () => request<GraphData>("/api/graph"),
  linkPeople: () => request<LinkResult>("/api/graph/link", { method: "POST" }),
  job: (id: string) => request<JobSnapshot>(`/api/jobs/${id}`),
  /** Your own resources, the last edited first. */
  resources: () => request<ResourceSummary[]>("/api/resources"),
  resource: (slug: string) => request<ResourceDetail>(res(slug)),
  createResource: (body: ResourceInput) => request<ResourceDetail>("/api/resources", json("POST", body)),
  /** Save a resource; a new name also goes into the [[links]] of the notes that link to it. */
  saveResource: (slug: string, body: ResourceInput) => request<ResourceDetail>(res(slug), json("PUT", body)),
  /** Keep a PDF or .md file with a resource, in place of the one it has. */
  putResourceFile: (slug: string, file: File) => {
    const form = new FormData();
    form.append("file", file, file.name);
    return request<ResourceDetail>(`${res(slug)}/file`, { method: "PUT", body: form });
  },
  deleteResourceFile: (slug: string) => request<ResourceDetail>(`${res(slug)}/file`, { method: "DELETE" }),
  deleteResource: (slug: string) => request<{ deleted: string }>(res(slug), { method: "DELETE" }),
  /** Academic works mentioned in people's notes. */
  library: () => request<LibraryData>("/api/library"),
  scanLibrary: (force = false) =>
    request<JobSnapshot>(`/api/library/scan${force ? "?force=true" : ""}`, { method: "POST" }),
  me: () => request<MeInfo>("/api/me"),
  meFile: (path: string) => request<PublicFileDetail>(`/api/me/files/${pf(path)}`),
  saveMeFile: (path: string, markdown: string) =>
    request<PublicFileDetail>(`/api/me/files/${pf(path)}`, json("PUT", { markdown })),
  deleteMeFile: (path: string) => request<{ deleted: string }>(`/api/me/files/${pf(path)}`, { method: "DELETE" }),
  requests: (status?: RequestStatus) => request<RequestList>(`/api/requests${status ? `?status=${status}` : ""}`),
  requestCounts: () => request<RequestCounts>("/api/requests/counts"),
  reply: (id: string, message: string, publish: boolean, ai: boolean) =>
    request<InfoRequest & { published: string | null; relay_error: string | null }>(
      `${r(id)}/reply`,
      json("POST", { message, publish, ai }),
    ),
  decline: (id: string, message: string, ai: boolean) =>
    request<InfoRequest & { relay_error: string | null }>(`${r(id)}/decline`, json("POST", { message, ai })),
  draftReply: (id: string, instructions: string) =>
    request<{ draft: string }>(`${r(id)}/draft`, json("POST", { instructions })),
  deleteRequest: (id: string) => request<{ deleted: string }>(r(id), { method: "DELETE" }),
  relay: () => request<RelayInfo>("/api/relay"),
  relayConnect: (server: string, code: string) =>
    request<RelaySyncResult>("/api/relay/connect", json("POST", { server, code })),
  relayDisconnect: () => request<RelayInfo & { warning: string | null }>("/api/relay/disconnect", { method: "POST" }),
  relayCreateKey: (label: string) =>
    request<{ key: RelayKey; relay: RelayInfo }>("/api/relay/keys", json("POST", { label })),
  relayRevokeKey: (id: string) => request<RelayInfo>(`/api/relay/keys/${encodeURIComponent(id)}`, { method: "DELETE" }),
  relaySync: () => request<RelaySyncResult>("/api/relay/sync", { method: "POST" }),
  /** Revert one edit the review agent made (refused with 409 while a later edit of the same file stands). */
  undoCorrection: (id: string) =>
    request<Correction>(`/api/corrections/${encodeURIComponent(id)}/undo`, { method: "POST" }),
  /** Feedback (404 when the server has it off): the user's choice, and whether to show the quick form. */
  feedback: () => request<FeedbackInfo>("/api/feedback"),
  setFeedbackConsent: (allow: boolean) => request<FeedbackInfo>("/api/feedback/consent", json("PUT", { allow })),
  feedbackShown: () => request<{ ok: boolean }>("/api/feedback/shown", { method: "POST" }),
  /** A quick-form answer; sent false = kept on this computer until the service can be reached. */
  sendFeedback: (rating: number, chips: string[], text: string) =>
    request<{ sent: boolean }>("/api/feedback", json("POST", { rating, chips, text })),
  /** Count a page view by its route template (see routeTemplate); the server counts only with consent. */
  countPage: (template: string) => request<{ counted: boolean }>("/api/feedback/page", json("POST", { template })),
  deleteFeedbackSent: () => request<{ deleted: number }>("/api/feedback/sent", { method: "DELETE" }),
};

/** What the public page uses: the same routes the public listener serves. */
export const publicApi = {
  info: () => request<PublicInfo>("/api/public?full=true"),
  /** Ask the AI about the notes. Its answer arrives through `onText`, piece by piece; returns the questions left today. */
  async ask(question: string, onText: (piece: string) => void): Promise<number> {
    const res = await send("/api/public/ask", json("POST", { question: cleanQuestion(question) }));
    const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
    for (let piece = await reader.read(); !piece.done; piece = await reader.read()) onText(piece.value);
    return Number(res.headers.get("x-questions-left"));
  },
};

export interface IngestFile {
  file: File;
  kind: SourceKind;
  note: string;
  /** A voice memo recorded on the Consume page: Gemini takes the voice as the user's. */
  recorded?: boolean;
}

export interface IngestLink {
  url: string;
  kind: SourceKind;
  note: string;
}

export function ingest(person: string, thoughts: string, files: IngestFile[], links: IngestLink[]) {
  const form = new FormData();
  form.append("person", person);
  form.append("thoughts", thoughts);
  form.append(
    "manifest",
    JSON.stringify(files.map((f) => ({ kind: f.kind, note: f.note, ...(f.recorded ? { recorded: true } : {}) }))),
  );
  form.append("links", JSON.stringify(links));
  for (const f of files) form.append("files", f.file, f.file.name);
  return request<JobSnapshot>("/api/ingest", { method: "POST", body: form });
}

/** Put files of a folder in one person's folder; without a slug it creates them. */
export function organizePerson(
  person: PlannedPerson,
  files: [path: string, file: File][],
): Promise<{ slug: string; name: string; added: number; duplicates: number; filled: string[] }> {
  const form = new FormData();
  form.append("name", person.name);
  form.append("relationship", person.relationship);
  form.append("aliases", JSON.stringify(person.aliases));
  form.append("slug", person.slug ?? "");
  form.append("paths", JSON.stringify(files.map(([path]) => path)));
  for (const [, file] of files) form.append("files", file, file.name);
  return request("/api/organize/person", { method: "POST", body: form });
}

export function mediaUrl(slug: string, path: string): string {
  const name = path.replace(/^(\.\.\/)?media\//, "");
  return `${p(slug)}/media/${encodeURIComponent(name)}`;
}

/** The PDF or .md file of a resource, as the browser shows it. */
export const resourceFileUrl = (slug: string): string => `${res(slug)}/file`;

/** HEIC / HEIF photos (iPhone), which most browsers cannot show. */
export const isHeic = (path: string): boolean => /\.hei[cf]$/i.test(path);

/** URL for showing a stored photo in an <img>: HEIC / HEIF comes as a PNG preview, others as stored. */
export function imageUrl(slug: string, path: string): string {
  const url = mediaUrl(slug, path);
  return isHeic(path) ? `${url}?preview=1` : url;
}

/** POST /api/chat and yield server-sent events as they arrive. */
export function streamChat(
  body: { messages: { role: string; content: string }[]; focus: string[] },
  signal?: AbortSignal,
): AsyncGenerator<ChatEvent> {
  return streamEvents<ChatEvent>("/api/chat", body, signal);
}

/** The review chat about a person: the agent corrects their profile and source notes as it answers. */
export function streamReview(
  slug: string,
  body: { messages: { role: string; content: string }[]; sources: string[] },
  signal?: AbortSignal,
): AsyncGenerator<ReviewEvent> {
  return streamEvents<ReviewEvent>(`${p(slug)}/review`, body, signal);
}

async function* streamEvents<T>(url: string, body: unknown, signal?: AbortSignal): AsyncGenerator<T> {
  const res = await reach(url, { ...json("POST", body), signal });
  if (!res.ok || !res.body) {
    let detail = res.statusText;
    try {
      detail = (await res.json()).detail ?? detail;
    } catch {
      /* ignore */
    }
    throw new ApiError(res.status, detail);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const chunk = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      const data = chunk
        .split("\n")
        .filter((line) => line.startsWith("data:"))
        .map((line) => line.slice(5).trimStart())
        .join("\n");
      if (data) yield JSON.parse(data) as T;
    }
  }
}
