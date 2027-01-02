import type { Observation } from "./observations";

export type SourceKind = "image" | "text" | "video" | "audio" | "academic";

export interface PersonProperties {
  priority: number; // whole number, 1 = highest; DEFAULT_PRIORITY when not set
  follow_up: boolean;
  phone: string | null;
  email: string | null;
  linkedin: string | null;
  facebook: string | null;
  instagram: string | null;
  github: string | null;
  blog: string | null;
  related_webs: string[];
}

export type FollowUpKind = "check-in" | "promise";

/** One line of people/<slug>/follow-ups.md: a check-in you scheduled or a promise to keep. */
export interface FollowUp {
  /** From the line's text, so ticking it off keeps the id; it changes when the line is edited. */
  id: string;
  kind: FollowUpKind;
  title: string;
  /** YYYY-MM-DD; null only for a hand-written line without a date. */
  date: string | null;
  /** HH:MM (24-hour); null means all day. */
  start: string | null;
  end: string | null;
  note: string;
  done: boolean;
}

/** What the dialog sends to add a follow-up. */
export interface FollowUpInput {
  kind: FollowUpKind;
  title: string;
  date: string;
  start: string | null;
  end: string | null;
  note: string;
}

/** What lists show of a person or an organization. */
export interface SubjectSummary {
  slug: string;
  /** An organization's; a person goes by their slug (subjects.ts). */
  ref?: string;
  name: string;
  relationship: string;
  aliases: string[];
  tags: string[];
  summary: string;
  avatar: string | null;
  created: string;
  updated: string;
  source_count: number;
}

/** What the pages of a person and an organization have in common. */
export interface Subject extends SubjectSummary {
  body: string;
  raw: string;
  /** Where the [[links]] in the profile (and a person's intention) lead. */
  links: NoteLink[];
}

export interface PersonSummary extends SubjectSummary {
  properties: PersonProperties;
  open_follow_ups: number;
  /** The soonest open follow-up. */
  next_follow_up: FollowUp | null;
}

/** A link between two people: `source` lists `target` in the References section of their profile. */
export interface GraphEdge {
  source: string;
  target: string;
  /** Both profiles list each other. */
  mutual: boolean;
}

export interface GraphData {
  edges: GraphEdge[];
  /** References entries that match no one in the circle. */
  unresolved: { person: string; target: string }[];
}

export interface LinkResult {
  scanned: number;
  profiles: number;
  links: number;
  added: Record<string, string[]>;
  graph: GraphData;
}

export interface Person extends PersonSummary, Subject {
  /** Open ones first, soonest first; then done ones, latest first. */
  follow_ups: FollowUp[];
  /** The user's intention for the relationship (intention.md); "" when none. */
  intention: string;
  intention_updated: string | null;
}

export interface OrgProperties {
  website: string | null;
  phone: string | null;
  email: string | null;
  address: string | null;
  linkedin: string | null;
  facebook: string | null;
  instagram: string | null;
  github: string | null;
  related_webs: string[];
}

/** One line of orgs/<slug>/members.md: someone who is part of the organization. */
export interface OrgMember {
  /** From who it is: changing what they do there keeps it. */
  id: string;
  /** Their slug when they are in your circle. */
  person: string | null;
  name: string;
  /** What they do there. */
  role: string;
}

/** Someone who may be part of it: its sources, its notes or their own profile say so. */
export interface OrgSuggestion {
  person: string | null;
  name: string;
  role: string;
  why: string;
}

/** What adds or changes one of its people: someone in your circle, or the name of someone who isn't. */
export interface OrgMemberInput {
  person?: string | null;
  name?: string;
  role?: string;
}

export interface OrgSummary extends SubjectSummary {
  ref: string;
  properties: OrgProperties;
  members: OrgMember[];
}

export interface Org extends OrgSummary, Subject {
  ref: string;
  /** Its notes and documents: the resources that belong to it. */
  resources: ResourceSummary[];
  /** What else links to it. */
  backlinks: LinkTarget[];
  suggestions: OrgSuggestion[];
}

export interface SourceRecord {
  id: string;
  kind: SourceKind;
  title: string;
  summary: string;
  created: string;
  filename: string;
  original: string | null;
  media: string | null;
  note: string | null;
  url: string | null;
}

export interface SourceDetail extends SourceRecord {
  markdown: string;
  links: NoteLink[];
}

/** A note (a source, or the profile itself) that mentions every word of a search: GET /api/search. */
export interface NoteHit {
  /** Whom it is about: a ref (subjects.ts). */
  person: string;
  /** Their name. */
  name: string;
  /** null when the words are in the profile. */
  source_id: string | null;
  title: string | null;
  kind: SourceKind | null;
  /** When the source was added, or when the profile last changed (ISO). */
  date: string;
  /** Relative to the data folder. */
  file: string;
  line: number;
  /** The best line as plain text, cut around the match ("…" where cut). */
  snippet: string;
  /** Where the words start in the snippet: code point offsets, as Highlight takes them. */
  ranges: [number, number][];
}

export interface NoteSearch {
  query: string;
  results: NoteHit[];
}

/** GET /api/people/{slug}/sources/{id}/observations */
export interface SourceObservations {
  source: SourceRecord;
  observations: Observation[];
  /** The day the user last corrected them (YYYY-MM-DD), if ever. */
  corrected: string | null;
}

export interface MediaFile {
  name: string;
  size: number;
  path: string;
}

export interface Health {
  ok: boolean;
  version: string;
  commit: string | null;
  built_at: string | null;
  gemini_configured: boolean;
  offline?: boolean; // SHOGAI_OFFLINE: every cloud call is blocked
  public_profile?: boolean; // SHOGAI_PUBLIC_PROFILE: About me and the public page (off in the Mac app)
  models: { analyze: string; notes?: string; image?: string; synthesize: string | null; advisor: string }; // null: the app merges profiles itself
  providers?: Record<string, Provider>;
  language: string;
  keep_media: boolean;
  data_dir: string;
  people: number;
  busy?: boolean; // adding files or running a job: the app does not change the data folder meanwhile
  desktop?: boolean; // the macOS app (SHOGAI_DESKTOP): it shows a setup screen while the local model is missing
  local_model?: DownloadState;
  feedback?: boolean; // the quick form and opt-in usage counts (SHOGAI_FEEDBACK_URL; off in offline mode)
  updates?: boolean; // the macOS app updates itself (SHOGAI_UPDATE_URL; off in offline mode)
}

/** A ready-made comment on the quick form. */
export interface FeedbackChip {
  id: string;
  label: string;
}

/** GET /api/feedback: the user's choice (null = not asked yet) and whether to show the quick form now. */
export interface FeedbackInfo {
  enabled: boolean;
  consent: boolean | null;
  install_id: string | null;
  prompt_due: boolean;
  chips: FeedbackChip[];
  waiting: number; // ratings and weeks not sent yet
  last_sent: string | null;
  service: string | null; // the feedback service's address
}

/** A version newer than the one that runs. */
export interface UpdateOffer {
  version: string;
  published: string;
  notes: string; // Markdown
  page: string; // the release on GitHub
  size: number;
  problem: string | null; // why this Mac can't have it
}

/** GET /api/update, in the installed app: the newest version, if it is newer, and how far installing it is. */
export interface UpdateInfo {
  version: string; // the one that runs
  auto: boolean; // looks for a new version once a day
  checked_at: string | null;
  phase: "none" | "available" | "downloading" | "preparing" | "ready" | "failed";
  offer: UpdateOffer | null;
  done_bytes: number;
  error: string | null;
  by_hand: string | null; // why the app can't replace itself here: the user installs the download
  command: string | null; // Ubuntu: what to type to install the download by hand
  updated_from: string | null; // the version before this one, until the user has seen what's new
  notes: string | null; // what's new in the version that runs
  page: string | null;
}

export type Provider = "gemini" | "local";

/** ready, or downloading; paused = partly downloaded; unavailable = the app can't download it here. */
export type DownloadState = "ready" | "downloading" | "failed" | "paused" | "missing" | "unavailable";

/** The local model's download (./scripts/local-llm.sh download, followed through its files' sizes). */
export interface DownloadStatus {
  state: DownloadState;
  done_bytes: number;
  total_bytes: number; // the model and its vision projector
  files: string[];
  folder: string | null;
  error: string | null; // why it failed, or why it is unavailable
}

/** One AI job on the Models page. */
export interface ModelJob {
  job: string;
  label: string;
  description: string;
  provider: Provider;
  default: Provider; // what .env says
  saved: boolean; // switched on the Models page (wins over .env)
  model: string; // the model that runs it now
  gemini_model: string; // the cloud model (Gemini, or the vision model for photos when one is set)
  cloud_ready: boolean; // that cloud model has its API key
}

export interface ContextOption {
  tokens: number;
  ram_mb: number; // peak RAM measured at this size (0 = not measured)
}

export interface LocalModelStatus {
  url: string;
  name: string;
  reachable: boolean;
  model: string | null;
  vision: boolean | null;
  context: number; // tokens: what the running model reports, else the last size picked, else .env
  saved_context: number | null; // the size last picked on the Models page
  error: string | null;
  can_manage: boolean; // the app can start and stop it here
  unavailable: string | null; // why not
  started_here: boolean; // this backend started it and it hasn't exited
  starting: boolean; // started, not answering yet (loading)
  exit_code: number | null;
  log_tail: string | null; // the end of data/logs/local-llm.log when it failed
  options: ContextOption[];
  download: DownloadStatus; // its files: start it once they are here
}

export interface ModelsInfo {
  jobs: ModelJob[];
  gemini: {
    configured: boolean;
    model: string;
    key_source: "app" | "env" | null; // saved on the Models page (the Mac app's keychain), or GEMINI_API_KEY
    key_hint: string | null; // the key's last four characters
    key_editable: boolean; // the Mac app: the key is set on the Models page
    key_error: string | null; // the keychain could not be read
  };
  offline?: boolean; // SHOGAI_OFFLINE: jobs on the cloud fail until switched to local
  local: LocalModelStatus;
  always_gemini: string[];
}

export interface UsageTotals {
  key: string;
  calls: number;
  errors: number;
  input_tokens: number;
  output_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  duration_ms: number;
}

export interface UsageCall {
  timestamp: string;
  provider: string;
  model: string;
  task: string;
  input_tokens: number | null;
  output_tokens: number | null;
  reasoning_tokens: number | null;
  total_tokens: number | null;
  duration_ms: number | null;
  status: "ok" | "error";
  error: string;
}

export interface UsageSummary {
  path: string;
  overall: UsageTotals;
  by_model: UsageTotals[];
  by_task: UsageTotals[];
  by_day: UsageTotals[];
  by_hour: UsageTotals[];
  recent: UsageCall[];
}

export interface JobSnapshot {
  id: string;
  kind: "ingest" | "rebuild" | "library";
  /** Whom it is about: a ref (subjects.ts). */
  person: string;
  person_name: string;
  label: string;
  created: string;
  status: "running" | "done" | "error";
  result: JobResult | null;
  error: string | null;
}

export interface JobResult {
  person: string;
  name: string;
  /** `item`: the consumed item (plan id) each note came from. */
  sources: (SourceRecord & { item?: string })[];
  changes: string[];
  failed: { id: string; message: string }[];
}

export type JobEvent =
  | { type: "plan"; ts: string; items: { id: string; kind: SourceKind; label: string }[] }
  | { type: "stage"; ts: string; stage: string; message: string }
  | {
      type: "item";
      ts: string;
      id: string;
      status: "running" | "done" | "error";
      message: string;
      summary?: string;
      observations?: number;
      about_subject?: boolean;
    }
  | { type: "done"; ts: string; result: JobResult }
  | { type: "error"; ts: string; message: string };

export type ChatEvent =
  | { type: "text"; delta: string }
  | { type: "tool"; name: string; label: string }
  | { type: "done" }
  | { type: "error"; message: string };

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
  tools?: string[];
  error?: string;
  /** Review chat: the edits the agent made to the stored data while answering. */
  changes?: Correction[];
}

/** One edit the review agent made: a passage of profile.md or a source note, a saved note, a removed source. */
export interface Correction {
  id: string;
  kind: "profile" | "source" | "note" | "remove";
  label: string;
  source_id: string | null;
  old: string;
  new: string;
  undone: boolean;
}

export type ReviewEvent = ChatEvent | { type: "change"; change: Correction };

export interface Conversation {
  id: string;
  title: string;
  focus: string[];
  messages: ChatMessage[];
  updated: string;
}

export type ResourceType =
  | "paper"
  | "book"
  | "chapter"
  | "textbook"
  | "thesis"
  | "report"
  | "course"
  | "lecture"
  | "other";

export interface ResourceMention {
  person: string;
  name: string;
  source_id: string;
  source_file: string;
  quote: string;
  context: string;
}

export interface ConsumedPaper {
  person: string;
  name: string;
  source_id: string;
  source_file: string;
  relation: string | null;
  verdicts: string[];
  venue: string | null;
  identifier: string | null;
}

export interface LibraryResource {
  id: string;
  title: string;
  type: ResourceType;
  authors: string[];
  year: string | null;
  field: string | null;
  identified: boolean;
  mentions: ResourceMention[];
  consumed: ConsumedPaper[];
}

export interface LibraryStatus {
  notes: number;
  scanned: number;
  pending: number;
  updated: string | null;
  scanning: boolean;
}

export interface LibraryData {
  status: LibraryStatus;
  resources: LibraryResource[];
}

/* --------------------------------------------------------------- resources */

/** What a [[link]] in a note points at. */
export interface LinkTarget {
  kind: "person" | "org" | "resource";
  slug: string;
  name: string;
}

export interface NoteLink {
  /** As written: the part of [[target|shown text]] before the bar. */
  target: string;
  to: LinkTarget | null;
  /** Nothing to go to because several people, organizations or resources share the name. */
  ambiguous: boolean;
}

/** One of your own resources (data/resources/<slug>.md). */
export interface ResourceSummary {
  slug: string;
  name: string;
  url: string | null;
  created: string;
  updated: string;
  /** The slug of the organization it belongs to. */
  org: string | null;
  /** The start of the note, as plain text. */
  excerpt: string;
  file: ResourceFile | null;
}

/** The PDF or Markdown file kept with a resource. */
export interface ResourceFile {
  /** What it was called when it was added. */
  name: string;
  kind: "pdf" | "md";
}

export interface ResourceFileDetail extends ResourceFile {
  size: number;
  /** Some text could be read from it; not so for a scan. */
  readable: boolean;
  /** Pages of a PDF, when its text could be read. */
  pages: number | null;
  /** A Markdown file's text; only its start when `cut`. */
  markdown: string | null;
  /** Where the [[links]] of a Markdown file lead. */
  links: NoteLink[];
  cut: boolean;
}

export interface ResourceDetail extends ResourceSummary {
  file: ResourceFileDetail | null;
  /** Your note, without the file's frontmatter. */
  markdown: string;
  links: NoteLink[];
  /** What links to this one: the notes of other resources, and what is written about people and organizations. */
  backlinks: LinkTarget[];
}

export interface ResourceInput {
  name: string;
  url: string;
  markdown: string;
  /** The organization it belongs to: "" is none, and without it, it stays with the one it has. */
  org?: string;
}

/* ------------------------------------------------------------ about me (public) */

export interface PublicOwner {
  /** From the frontmatter of about.md. */
  name: string | null;
  headline: string | null;
}

export interface PublicFileSummary {
  /** Relative to the public folder, e.g. "about.md" or "work/projects.md". */
  path: string;
  title: string;
  updated: string;
  size: number;
  /** `draft: true` in the frontmatter: not public. */
  draft: boolean;
}

export interface PublicFileDetail extends PublicFileSummary {
  meta: Record<string, unknown>;
  body: string;
  /** The whole file (owner API only). */
  raw?: string;
}

export interface PublicInfo {
  owner: PublicOwner;
  files: PublicFileDetail[];
  /** The owner's Shōgai Relay: with a key from them, ask them there. */
  relay: string | null;
  /** What a visitor may ask the AI about these notes; null when the owner hasn't turned it on. */
  ask: PublicAskInfo | null;
}

export interface PublicAskInfo {
  per_visitor: number;
  max_chars: number;
}

/** What visitors asked the AI today, for the owner. */
export interface PublicAskStatus {
  questions: number;
  tokens: number;
  token_limit: number;
  per_visitor: number;
}

export interface PublicListener {
  enabled: boolean;
  running: boolean;
  /** Where the public listener answers on this machine, e.g. http://127.0.0.1:8001. */
  local_url: string | null;
  /** SHOGAI_PUBLIC_URL: the address visitors use (a tunnel or proxy), if set. */
  url: string | null;
  error: string | null;
}

export interface MeInfo {
  owner: PublicOwner;
  folder: string;
  files: PublicFileSummary[];
  public: PublicListener;
  ask: PublicAskStatus | null;
}

export type RequestStatus = "pending" | "replied" | "declined";

export interface InfoRequest {
  id: string;
  status: RequestStatus;
  /** As the sender typed it (not verified). */
  name: string;
  question: string;
  /** Your reply, or the message sent with a decline. */
  reply: string;
  /** AI drafted that text. The sender is told. */
  ai: boolean;
  created: string;
  updated: string;
  answered: string | null;
  /** The request on the relay. */
  relay_id: string;
  /** The key it was sent with, and the label you gave that key. */
  key_id: string;
  key_label: string | null;
  /** The relay has your latest reply (false: it is sent at the next sync). */
  synced: boolean;
  /** Deleted on the relay (its key was revoked): a reply can't reach the sender. */
  relay_gone: boolean;
  /** Someone in your circle with the same name. Not proof: anyone can type a name. */
  match: { slug: string; name: string; relationship: string; avatar: string | null } | null;
}

export interface RequestCounts {
  pending: number;
  replied: number;
  declined: number;
  all: number;
}

export interface RequestList {
  counts: RequestCounts;
  requests: InfoRequest[];
}

/** A key you hand out: whoever has it can ask you things on your relay. */
export interface RelayKey {
  id: string;
  /** Whom you gave it to; stays in this app. */
  label: string;
  key: string;
  created: string;
}

export interface RelayInfo {
  connected: boolean;
  /** Where this app reaches the relay. */
  server: string | null;
  /** The relay's address for people (key links). */
  share_url: string | null;
  /** Plain http to a machine other than this one: keys travel unencrypted. */
  insecure: boolean;
  keys: RelayKey[];
  last_sync: string | null;
  error: string | null;
}

export interface RelaySyncResult extends RelayInfo {
  added: number;
  sent: number;
}

export type FlagVerdict = "green" | "mostly_green" | "mixed" | "caution" | "too_early";

/** The Green flags reading of a person (people/<slug>/green-flags.md). */
export interface GreenFlagReport {
  verdict: FlagVerdict | null;
  verdict_label: string;
  confidence: "high" | "medium" | "low" | null;
  /** ISO time it was made. */
  assessed: string | null;
  model: string | null;
  /** How many sources the person had then. */
  source_count: number | null;
  /** Sources were added or removed since. */
  stale: boolean;
  /** The reading, citing sources like [s3]. */
  markdown: string;
}
