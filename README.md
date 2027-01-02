# Shōgai · 生涯

**Personal Relation Agent Advisor.** Feed it what you know about the people in your life — photos,
personal thoughts, videos, voice memos, academic papers — and Gemini turns it into one living,
source-cited Markdown profile per person. Then ask the advisor anything about them.

```
                ┌──────────────── Feature 1 · Consume Info ────────────────┐
 images  ──▶ Gemini vision ─┐
 thoughts ─▶ Gemini text  ──┤   one source note per input      Gemini merge
 video/audio ▶ Gemini video ┼──▶ people/<slug>/sources/sN.md ──▶ people/<slug>/profile.md
 papers  ──▶ Gemini read + ─┘   (observations, evidence,        (sections + [sN] citations)
             Google-Search        quotes, fact-check)
             fact-check
                └──────────────────────────────────────────────────────────┘
                ┌──────────────── Feature 2 · Advisor ─────────────────────┐
 you ──▶ streaming Gemini chat agent ──tools──▶ list_people · get_person_profile
                                               search_notes · get_source
                └──────────────────────────────────────────────────────────┘
```

## Features

**Consume Info** (`/consume`)
- Pick a person or an organization (or create one), then add any mix of: personal thoughts, image files, videos, audio,
  PDFs / text files, and links (YouTube, arXiv / DOI / PDF URLs, web pages). Paste an image with ⌘V (Ctrl+V):
  point at the drop area, no click needed.
- Voice memos: *Record a memo* records you in the browser (pause, resume, listen back before you consume it);
  *Upload a recording* adds a voice message or call recording (m4a, mp3, wav, ogg, opus, webm…). On a Mac, the page
  shows the folder of Apple's Voice Memos app, to copy and paste into the file dialog (⇧⌘G). Gemini takes the
  voice in a memo recorded here as yours, telling what you know, so your words and tone are not filed as the
  person's. Browsers only allow the microphone on `localhost` or `https`.
- Each input is routed to its Gemini processor (up to 3 in parallel):

  | Source | Processor | What Gemini does |
  |---|---|---|
  | Image | `analyzers/image.py` | Vision (qwen when `SHOGAI_VISION_API_KEY` is set, else Gemini): scene, mood, people, visible text (OCR of chats/cards); picks a portrait as avatar. Reads when, where and on which device a photo was taken from its metadata, and the profile's Timeline gets the occasion with a map link. HEIC photos go to the model as PNG (`heic2png/`) |
  | Text | `analyzers/text.py` | Extracts every fact, preference, date and feeling from notes, chat exports, documents, web pages |
  | Video / audio | `analyzers/video.py` | Files API upload (or YouTube URL): key moments with timestamps, verbatim quotes, tone |
  | Academic paper | `analyzers/academic.py` | Reads the PDF/URL (how it relates to the person: author / mentioned / topic), then **fact-checks** key claims with Google Search grounding: publication status, authorship, per-claim verdicts, applicability caveats, web sources |

- Every analysis is saved as `sources/sNNN-*.md`; Gemini then merges the new sources into
  `profile.md`, citing each fact as `[s3]` and marking inferences `(likely)` / `(uncertain)`.
- Progress streams live (SSE). Jobs run in the background — navigate away and they keep going.

**Sort a folder** (`/consume/folder`, or `python -m shogai organize`)
- Pick a folder of loose files: an AI model says whom each file is about, you check the list, and Shōgai puts the files
  in one folder per person (someone new, or someone already in your circle). Your folder is only read.
- The model sees each file's path and the first 2,000 characters of text files; photos, recordings and PDFs are not
  opened. It only names a person: `backend/shogai/organize.py` checks every answer and makes the folders.
- A file is kept only when its own path or first lines name that person. Unknown or ambiguous ones are left out and
  listed with the reason: `IMG_2041.jpg` on its own, `lan.jpg` when you know two people called Lan, `ha.jpg` with both a
  Hà and a Hạ, a dinner with three people, a file type Shōgai can't read.
- A Shōgai data folder inside the picked one (such as your own, if you keep it there) is not read at all, and the page
  says so. A folder that is nothing but a data folder is refused: import that one.
- Files go to `media/`, `.md` and `.txt` notes also become sources, word for word, and the phone, email and links written
  in them fill the empty properties (not when two notes disagree). Identical copies are added once.
- It does not read what the notes say about someone, look at photos or link people: *Rebuild profile* on their page reads
  the notes afterwards.
- From the command line it makes a data folder of its own, which `import` then takes:
  `cd backend && uv run python -m shogai organize ~/Documents/People ~/Shogai/sorted` (`--dry-run` only shows the plan).

**Advisor** (`/advisor`)
- Streaming chat. Focus on one or more people (their full profiles go into context), or ask
  open questions — the agent calls tools to list people, read profiles, search all notes, open
  the source behind a citation, and read your resources (your notes and their PDF or `.md` files).
- Conversations are kept in your browser (localStorage) under *History*.

**Resources** (`/resources`)
- Your own collection: books, articles, tools, places, each with a name, an optional link and a Markdown note you write
  or fill from a `.md` file (its other frontmatter, such as tags, is kept). No AI model rewrites them.
- A resource can hold the thing itself: a PDF (up to 100 MB, opens in a browser tab) or a `.md` file (up to 5 MB, shown
  on the resource's page). Replacing or removing it moves the old one to the trash.
- The advisor reads them, so you can ask "what did Khoa recommend?" or "which of my books would suit Linh?". It sees the
  list of your resources and, with a person's profile, the notes that link to that person; it opens and searches the
  notes as it needs. They then go to the model that runs the advisor chat: Gemini, or the local model.
- It reads and searches the files too, and says which page something is on. The text of a PDF is taken out on this
  computer; only the pages the advisor opens and the passages its search finds go to the model. A scanned PDF without a
  text layer, or one with a password, can be opened by you but not read by the advisor.
- Link to a person or another resource from a note with `[[Name]]`, `[[Name|shown text]]` or `[[Name#Heading]]`. Typing
  `[[` lists the matches (accents optional). Nicknames work too; `[[people/<slug>]]` and `[[resources/<file name>]]` tell
  apart two that share a name, and the list writes those for you.
- The same links work in what you write about a person: your thoughts on the *Consume* page, their profile (the
  *Markdown* tab), your intention, and an observation you correct. Gemini is told to keep them when it turns a note into
  the profile; one it writes as plain text becomes a link again, and one it leaves out goes to `## References`.
- A link to a name nothing has yet is dashed; click it to add that resource. A resource shows which resources and people
  link to it, and renaming it updates their links. Renaming a person doesn't: fix those links by hand.
- Each one is a file in `data/resources/`. A `.md` file you put there yourself shows up as a resource too.

**Organizations** (`/?tab=orgs`, the *Organizations* tab of the People page; one is at `/orgs/<slug>`)
- A company, a school, a club: *Add organization* gives it a profile of its own, built from what you consume about it the
  way a person's is (*An organization* on the *Consume* page), with its website, phone, email, address and pages.
- *People* lists who is part of it and what they do there. Add someone from your circle, or just the name of someone who
  isn't in it; the name becomes a link once that person is. *Also part of it?* suggests people its sources name, or whose
  profile names it. A person's page shows the organizations they are part of.
- *Knowledge* holds your notes and documents about it: resources that belong to the organization, each with a note, a
  link, a PDF or a `.md` file. They are on the *Resources* page too.
- Link to one with `[[Name]]` or `[[orgs/<slug>]]`, find it with ⌘K, and focus the advisor on it. *Your circle* and the
  academic resources scan are about people only.

**Academic resources** (`/resources?tab=mentioned`, the *Mentioned in notes* tab)
- Lists the papers, books, textbooks, courses and reports **mentioned in your notes** — nothing else.
  *Scan notes* has Gemini read your original text notes (imported `.md`/`.txt` files and typed
  thoughts) in batches. Every entry must quote its note word for word; the backend checks each quote
  against the note and drops anything it cannot find, so suggested or invented works never appear.
- Each entry shows who it relates to, the exact line, and a link to the note. Titles completed from a
  partial mention (e.g. "80-20" → *The 80/20 Principle*) are marked "details completed by Gemini".
- Papers you consumed are listed with their fact-check verdicts. Scans are cached per note, so only
  new or edited notes are sent to Gemini.

**Models** (`/models`)
- A Cloud / Local switch for each AI job (notes and links, photos, profile merging, advisor chat, review chat,
  resources scan, reply drafts), applied at once and saved. Shows whether the Gemini key is set and whether the
  local model is running. See *Local AI model* below.

**Your circle** (`/circle`, the sidebar button)
- A graph of the people in your circle. Two people are linked when one profile lists the other under
  `## References` or has a `[[link]]` to them. Drag to pan, scroll to zoom, drag people around; hover to light up
  someone's links, click for a card with their links, double-click to open the profile. People without links are
  hidden until you tick *Show unlinked*.
- *Find links in notes* adds links the notes already make: Obsidian wiki links (`[[Name]]`) in a person's notes
  and other people's full names written in their profile. A one-word name only counts when no one else's name
  has that word, and a name inside a longer capitalised name ("Vạn Xuân" for "Xuân") is skipped. It also runs
  after every consume and rebuild. Links are only ever added: delete a line to remove one (a later scan re-adds
  it if the notes still mention that person).

**About me** (`/me`): your public notes
- A folder of Markdown about **you** (`data/public/`). Write it on the *About me* page or in any editor. In
  `about.md`, the frontmatter `name` and `headline` introduce you. Everything in the folder is public, except files
  and folders whose name starts with a dot and files with `draft: true` in their frontmatter.
- People read the notes on your public page and AI agents through a JSON API and `/llms.txt`. The page has a port of
  its own, **8001**, and is read-only: it serves `data/public/` and nothing else. Port 8000 has no login and holds your
  whole circle, so 8001 is the only port you may expose, e.g. `cloudflared tunnel --url http://127.0.0.1:8001`; then set
  `SHOGAI_PUBLIC_URL` to the address you get.
- `SHOGAI_PUBLIC_ASK=on` adds a question box to the public page: an **AI answers visitors' questions** about you from
  your public notes, and nothing else. It is off by default, because nobody needs a key and every answer uses your
  Gemini key, or your local model when *Reply drafts* is set to Local on the *Models* page. Each visitor may ask 3
  questions of up to 500 characters a day, and all visitors together may use 10,000 tokens a day. The notes sent along
  with a question count too: that is about 20 questions a day with a few lines of notes and about 8 with long ones (at
  most 3,000 characters are sent: the beginning and the parts closest to the question), fewer if the model thinks first. Questions and answers are not saved;
  *About me* shows how much was used today.
- `SHOGAI_PUBLIC_PROFILE=off` turns all of this off: *About me* leaves the sidebar, port 8001 never opens (whatever
  `SHOGAI_PUBLIC_PORT` says), and `/api/me`, `/api/public`, `/llms.txt` and `/ask.html` answer 404. *Requests* and the
  relay keep working; their replies can't be added to `faq.md` then. The Mac app sets it off for now.

**Requests** (`/requests`): questions from people you gave a key
- Questions reach you through a **Shōgai Relay** ([relay/](relay/README.md)): a small server you run, or one run by
  someone you trust, with its own Dockerfile and docker-compose. Only people who hold one of your keys can ask you
  anything there, and only whoever sent a question can read your answer: they need the key and the question's own
  token. Nothing on your computer is exposed: this app fetches the questions and sends your replies back.
- On the *Requests* page, connect to the relay (its address and sign-up code), then make a key per person or group
  (**New key**) and send them **Copy link**: it opens the relay with the key filled in. Revoke a key to cut its holders
  off; the relay then deletes their questions. *Disconnect* deletes your account on the relay.
- The app syncs every minute (`SHOGAI_RELAY_POLL`) and right after you reply: it sends your name and headline, fetches
  new questions into `data/requests/`, and sends your replies, declines and deletions. A reply written while the relay is
  unreachable waits for the next sync.
- Nothing is answered automatically. Each question shows the key it came with (and your label for it); the sidebar
  shows how many wait. *Draft from my public notes* has Gemini draft a reply from your public notes only, leaving `[…]`
  gaps for what they don't say; you edit it before sending. *Also add to faq.md* publishes the question and your reply.
- When a sender's typed name matches someone in your circle, the question shows that person, marked *not verified*:
  the key tells you more about who sent it.
- With an outbound-router server of your own, people who are registered there can
  ask you too, without holding a relay key. Make one key for the server here (*Copy link*, then `outbound-server
  connect-shogai`). Their questions carry the name they are registered under.
- *Draft…* can use your own AI instead of Gemini: register this computer with that server (`outbound-client register`) and
  set `SHOGAI_OUTBOUND_CLIENT` to the path of `outbound-client`. The AI gets the question and the parts of your public
  notes closest to it, as it reads less at once than Gemini. You still edit every draft before it is sent.
- A reply that AI drafted is labelled *Drafted by AI*: here, for whoever asked, and in `faq.md` if you publish it. The label
  stays when you edit the draft. Empty the box to write your own reply without it.

**Settings** (`/settings`): the data folder, updates of the installed app, and feedback, opt-in
- **Data folder:** the path of the folder Shōgai uses. In the Mac and Ubuntu apps, *Change folder…* picks another one and
  *Show in Finder* (on Ubuntu, *Show folder*) opens it, as the File menu does
  ([what happens to your data](#deploys-keep-your-data)). Not while Shōgai sorts a folder, adds files or runs a job:
  it says so, and you try again when that is done.
- **Updates** (the Mac and Ubuntu apps): once a day the app asks GitHub for the newest version; a switch turns that off, *Check now*
  or Shōgai ▸ Check for Updates… (on Ubuntu, Help ▸) asks right away. When there is one, *Update to …* in the sidebar shows what's new and
  downloads it; *Restart now* installs it, or it goes in when you quit. Your data stays as it is. If the new version
  does not start, the app offers to go back ([details](docs/macos-packaging.md#updates)). On Ubuntu the install asks for
  your password, and nothing goes in when you quit ([details](#updates-of-the-ubuntu-app)).
- On first use the app asks whether it may send feedback to its developer, with **Allow** and **Don't allow** as equal
  choices; nothing is counted or sent until you allow it. The switch on *Settings* changes your choice later.
- With it on, a quick form (1-5 stars, a few ready-made comments, optional words) pops up in the bottom-right corner
  now and then: at most twice a week, never twice in a day. *Give feedback now* opens it any time.
- Once a week the app also sends counts: pages opened by kind (`person`, `advisor`…, never which person), AI jobs by
  kind and outcome, and model calls by task and provider. Never your notes, the people in them, names, photos, files,
  questions, answers or keys.
- They go, with a random install id shown on *Settings*, to the developer's feedback service ([feedback/](feedback/README.md):
  Cloud Run and Firestore on Google Cloud). The backend sends them, not the browser; what can't be sent waits in
  `data/settings/feedback.json` for the next try. *Delete what I've sent* asks the service to delete everything from
  your install id. `SHOGAI_FEEDBACK_URL=off` removes the feature, and offline mode turns it off.

**Profiles** (`/people/<slug>`): rendered profile with clickable citations → source drill-down,
media gallery, raw Markdown editor, *Rebuild profile* (re-merge all sources), delete (moves to `data/.trash`).

**Follow up** (the *Follow up* button on a profile's *Details* card)
- Opens a dialog with two kinds of follow-up: **Schedule a check-in** (the next time you talk or meet: what, when,
  how long, a note; *Call*, *Coffee*, *Message* and *Meet up* fill in the title) or **Remind a promise** (something
  you promised them, with a reminder on the day). Quick dates: tomorrow, in 3 days, next week, in 2 weeks, next month.
- *Add to Google Calendar* saves the follow-up and opens Google Calendar's new-event page in a new tab, filled in:
  title, time in your browser's time zone, your note and a link back to the profile. You save the event there, and
  Google's own notifications remind you. Shōgai has no access to your calendar, so nothing reaches Google until you
  save; a check-in can also invite the person when their email is known (Google asks before it sends the invite).
  *Save only* keeps it in Shōgai; the calendar button next to a follow-up adds it to Google Calendar later.
- The dialog lists the open follow-ups (soonest first, overdue ones in red) and the done ones: tick one off when it's
  done, or delete it. The *Details* card shows the next one, and the People page shows it on each card (sort by
  *Next follow-up* to see who is due).
- The `follow_up` property follows the list: adding a follow-up turns it on, and ticking off or deleting the last open
  one turns it off. With nothing open, tick *Keep … on my follow-up list* in the dialog to mark someone by hand.
- The advisor sees each person's next follow-up, and the whole list for the people it reads or you focus on, so you
  can ask "what did I promise Linh?" or "who should I follow up with this week?".

**Find someone by name** (⌘K / Ctrl+K anywhere, or *Find someone* in the sidebar)
- Type part of a name or nickname (`aliases` in the frontmatter). Accents and case don't matter: `truong` finds
  Trương. Each word you type matches the start of a word in the name, in any order (`ngoc`, `bao ngoc`,
  `ngoc truong`); words typed together (`baongoc`) and initials (`tbn`) work too. A word never matches from its
  middle, so `uyen` finds Uyên without every Nguyễn.
- The whole name comes first, then names that start with what you typed, then whole words before the start of
  longer ones (`an` lists An before Anh). Ties go to the higher priority. Relationship and tags count too, below names.
- **In notes**, below the people: from 3 letters on, the notes that mention every word you typed, one row per
  source or profile with the line that mentions them. The same rules apply (accents optional, words match from
  their start), and only what you'd read counts: not the frontmatter, the profile's title or its Source Log. Words
  as a phrase, written like a name (`Trương`, not `trường`) or with the accents you typed come first, and at most
  two notes per person come before everyone else's. Note text isn't loaded in the browser, so this part asks the
  server (`GET /api/search`) once you pause typing; the people never wait for it.
- Enter opens the profile, or on a note that source (or the profile); ⌘Enter (Ctrl+Enter) adds info about the
  person. With nothing typed, it lists the people you opened lately (kept in this browser).
- The same search runs in the browser, on the list already loaded, in the People page filter (which also searches
  summaries), the person pickers on Consume and Advisor, and *Find someone* on Your circle.

## The database: a folder of Markdown

```
data/people/linh-tran/
  profile.md            # YAML frontmatter (name, relationship, tags, summary, avatar…) + profile
  sources/
    s001-text-university-friend-notes.md
    s002-image-birthday-card-for-linh.md
    s003-academic-shared-novel-activities….md   # includes the fact-check table + web sources
  media/                # original uploads and typed thoughts (SHOGAI_KEEP_MEDIA=true)
  history/              # last 20 versions of profile.md (written before every change)
  follow-ups.md         # check-ins and promises, a Markdown task list (Gemini never reads or rewrites it)
data/orgs/harbor-labs/   # an organization: the same files as a person, and members.md (who is part of it)
data/resources/
  deep-work.md          # one of your resources: name and url in the frontmatter, then your note
  .history/             # the last 20 versions of each
  files/deep-work.pdf   # its PDF or .md file, as you added it (.text/ holds the text read from PDFs)
data/library/
  resources.md          # academic resources mentioned in the notes (regenerated on every scan)
  .index.json           # per-note scan cache (content hash → mentions)
data/public/            # Markdown about you, for anyone to read (SHOGAI_PUBLIC_DIR)
  about.md              # frontmatter `name` + `headline` introduce you on the public page
data/requests/          # one .md per question fetched from your relay (private)
data/public-ask.json    # how much visitors asked the AI today (only with SHOGAI_PUBLIC_ASK; addresses are hashed)
data/relay.json         # your relay's address, this app's account token there, and your keys (readable by you only)
data/.trash/            # deleted people / sources / resources
```

Every `profile.md` frontmatter carries these properties (Obsidian shows them as typed fields):

```yaml
priority: 1              # whole number: 1 = highest, 4 = default
follow_up: true          # boolean
phone: '0912345678'      # string (quoted so it stays text)
email: name@example.com  # string
linkedin: https://www.linkedin.com/in/…   # url
facebook: https://www.facebook.com/…      # url
instagram: handle                         # name, without @
github: https://github.com/…              # url
blog: https://…                           # url
related_webs: [https://…]                 # list of urls
```

Follow-ups live in `follow-ups.md`, one task per line, so they open as a task list in Obsidian and you can tick or
edit them in any editor:

```markdown
# Follow-ups with Linh Tran

- [ ] 2026-12-05 10:00–10:30 · Check-in: Coffee at The Workshop — ask about the new job
- [ ] 2026-12-10 09:00 · Promise: Send her the 80/20 book
- [x] 2026-11-20 · Check-in: Call after the move
```

A line is a follow-up when it is a task (`- [ ]`, or `- [x]` when done). Then come the date, an optional time or time
range (none means all day), `Check-in:` or `Promise:` (a task without one is a check-in), what it is, and an optional
note after ` — `. Other lines, such as your own notes, are left as they are.

Edit the properties on the profile's *Details* card or by hand. They are filled automatically, never
overwriting a value you set, from the person's own notes: note frontmatter (`fb:`, `linked:`, `web:`…),
labelled lines (`Facebook: …`, `phone:: …`) and bare profile links. A bare link counts only when its handle
matches the person's name; other links go to `related_webs`. A Facebook, Instagram, LinkedIn or GitHub profile
link added in the Consume page's *Links* box is that person's, whatever its handle, and fills the property even
when Gemini can't open the page (Instagram shows it a login screen). Such links are read as web pages, not papers.
Profiles created before these properties existed were upgraded once on startup (a backup of each is in `history/`).

Every profile has a priority. A blank or invalid value reads as the default, 4, and the app writes 4 into a
blank one when it saves the profile. On startup, profiles with a blank priority get 4 without changing their
`updated` date. A priority found in the notes replaces a 4, never any other level.

Links to other people live in a `## References` section at the end of the profile, one per line:

```markdown
## References

- [Trương Bảo Ngọc](../truong-bao-ngoc/profile.md)   # written by Shōgai; opens in Obsidian too
- [[Trương Bảo Ngọc]]                                # a wiki link to a name, alias or slug also works
- Trương Bảo Ngọc — cousin                           # so does a plain name
```

Resources that the notes link to are listed there too (`- [[Deep Work]]`) when the profile doesn't link to them itself.
Gemini never sees or rewrites this section, so rebuilding a profile keeps its links.

Plain Markdown with relative links — the `data/` folder opens fine in Obsidian or any editor.
Hand edits are welcome (keep `name` in the frontmatter); the `## Source Log` section is regenerated.

## Run it

Prerequisites: Python ≥ 3.11 with [uv](https://docs.astral.sh/uv/), Node ≥ 20. For the HEIC → PNG converter
(`heic2png/`, Rust): [rustup](https://rustup.rs) and libheif (`brew install libheif`). The scripts below build it
when Rust is installed; without it, HEIC photos go to the model as they are.

```bash
cp backend/.env.example backend/.env   # then set GEMINI_API_KEY (already done on this machine)
```

Single server (UI + API on http://127.0.0.1:8000):

```bash
./scripts/start.sh
```

Development with hot reload (UI on http://localhost:5173, API on :8000):

```bash
./scripts/dev.sh
```

Next to a running Docker deployment (same data folder, no port clashes):

```bash
./scripts/local.sh          # hot reload; picks free ports, skipping those Docker publishes
./scripts/local.sh serve    # build the UI once, one server for UI + API
```

It starts from 8000 (API) and 5173 (UI) and moves up past any port in use or published by a Docker container,
then prints the URLs. While the Docker container runs, the local copy turns off its relay sync and public page
(`SHOGAI_RELAY_POLL=0`, `SHOGAI_PUBLIC_PORT=0`), so the container keeps doing both. Set
`SHOGAI_LOCAL_API_PORT` / `SHOGAI_LOCAL_UI_PORT` to start the search somewhere else. If a job is set to the local
AI model and it isn't running, `local.sh` starts it in the background first (see *Local AI model*).

Tests (offline; Gemini is faked):

```bash
cd backend && uv run pytest
```

HEIC converter tests:

```bash
cd heic2png && cargo test
```

Frontend tests (name search; Node ≥ 22.18 runs the TypeScript as is):

```bash
cd frontend && npm test
```

### Local AI model (offline, opt-in)

The app can run its AI jobs on a small model on this computer instead of Gemini (TSK-002). The runtime is llama.cpp's
`llama-server` serving Qwen3.5-0.8B (Q4_K_M, 533 MB, `unsloth/Qwen3.5-0.8B-GGUF` at a pinned commit, SHA256
checked) with its vision projector (205 MB), through an OpenAI-compatible API, capped to stay under **1 GB of RAM**.
Gemini stays the default: in the TSK-002.2 comparison, Qwen3.5-0.8B found about a fifth of the facts Gemini finds in
a note, VisionPsy2-850M (the model used before TSK-009) about a third ([comparison](docs/local-model-comparison.md)),
so use it where privacy or being offline matters more than quality.

```bash
brew install llama.cpp
./scripts/local-llm.sh                    # downloads the model once to ~/.cache/shogai/models, serves http://127.0.0.1:8095/v1
python3 scripts/local-llm-bench.py        # RAM and tokens/sec of the running server
```

Then choose which jobs it runs on the **Models** page (sidebar): a Cloud / Local switch per job, plus "all jobs"
buttons. A switch applies to the next request without a restart and is saved in `data/settings/models.json`. The
page also shows whether the Gemini key is set and whether the local model is running (and can see images).
"Back to .env" forgets the switches. If the model isn't downloaded yet, the page downloads it (738 MB, with a
progress bar, Pause and Retry; a stopped download resumes) before it can start; the macOS app does this on first
launch.

The same page starts, stops and restarts the local model and sets its **context window** (4k to 32k tokens, with
the RAM each size takes). llama-server fixes its context when it starts, so a new size restarts it; the size is
saved and used for the next start. The app runs `./scripts/local-llm.sh` for you (output in
`data/logs/local-llm.log`); the model keeps running when the backend stops, so use *Stop* to free its memory. Only a
`llama-server` on the model's port is ever stopped. The backend reads the size from the running server and sizes
its prompts to it, so a server you start yourself with `SHOGAI_LOCAL_LLM_CTX` is followed too.

`./scripts/local.sh` and `./scripts/docker.sh` (deploy) start the model for you when a job is set to it (Models page
or `backend/.env`) and nothing listens on its port yet: `./scripts/local-llm.sh ensure` launches it in the
background at the context size saved on the Models page, logging to `data/logs/local-llm.log`. It keeps running
after Ctrl-C or a redeploy, shared by Docker and the scripts; *Stop* on the Models page (or
`pkill -f 'llama-server --model'`) ends it. `SHOGAI_LOCAL_LLM_AUTOSTART=off` never starts it, `on` always does.

The defaults come from `backend/.env`:

```bash
SHOGAI_PROVIDER=local                     # every job below on the local model
SHOGAI_PROVIDER_ADVISOR=gemini            # ...except chat; or the other way round: PROVIDER=gemini, PROVIDER_TEXT=local
```

A switch on the Models page wins over `.env`. "Cloud" means Gemini, except for photos when `SHOGAI_VISION_API_KEY`
is set: they go to that vision model.

| Job (`SHOGAI_PROVIDER_<JOB>`) | What the local model does |
|---|---|
| `TEXT` | Analyses typed notes, text files (`.md`, `.txt`, …) and links (read with its `open_url` tool, so only while online); also says whom each file is about in *Sort a folder* |
| `IMAGE` | Analyses photos and screenshots with its vision projector (HEIC converted to PNG first). It gets the visible scene right but writes about a third of the cloud model's details and names no other people ([comparison](docs/local-photo-comparison.md), measured with VisionPsy2-850M); its photos never become a profile picture, since it calls a bowl of ramen a portrait |
| `SYNTHESIZE` | Nothing: the app merges source notes into `profile.md` itself (`backend/shogai/filing.py`). Each observation goes under its heading as it is, with its citation. The model is too small to rewrite a profile: it repeated itself until its answer was cut off, or wrote examples from its instructions down as facts. What Gemini or you wrote in the profile stays |
| `ADVISOR` | The Advisor chat, with the app's tools plus the internet tools below while online. Small models rarely look things up on their own, so the app first reads the profiles of the people a question names and runs the searches the model plans (translated into the notes' language, e.g. *xe máy* → *motorcycle*). A question about someone's note or quote opens the source it cites (`[s3]`), else their newest source about them |
| `REVIEW` | The review chat that corrects a profile after a consume. An edit still applies when the model copies a passage without its `**` or `` ` `` marks; the marks around the change are kept |
| `LIBRARY` | Finds papers and books mentioned in your notes |
| `REPLY` | Drafts replies to the questions people send you through your relay |
| `FLAGS` | The Green flags reading on a person's page (traits, likely behaviour, what to do next) |

Video, audio, papers and PDF/Word documents always go to Gemini: the local model reads only text and images.
Source notes record which model wrote them (`model: qwen3.5-0.8b`), the *Token usage* page lists local calls under
the provider `local`, and the sidebar shows which model does what. A provider name other than `gemini` or `local`
stops the backend at start, so a typo never sends notes to the cloud by accident.

Limits: an 8k-token context by default. Long notes are cut to about 11,000 characters and the library scan sends
smaller batches. The Advisor lists people in short lines, highest priority first, as many as fit (about 180 of 218
at 8k; the rest are found with its tools), and focused profiles go without their Source Log. A prompt that still
doesn't fit gets a clear error: pick a bigger context on the Models page (more RAM) or use Gemini for that job. On the test Mac a note takes about 10 s, a photo about 14 s; a
profile merge takes no time.

For one session (one consume, with all its notes and photos, or one library scan) the local model writes at most
400,000 tokens (`SESSION_TOKENS` in `local_llm.py`). A single answer has no limit of its own, but it has to fit the
context window together with the note. A model that starts to repeat itself is stopped within seconds; what it had
finished is kept, or else it is asked once more.

The script caps memory: an 8k-token context (`SHOGAI_LOCAL_LLM_CTX`), one slot, no extra prompt cache in RAM,
two context checkpoints, at most 1,024 tokens per image (`SHOGAI_LOCAL_LLM_IMAGE_TOKENS`; a 2,048 px photo would
otherwise take 4,100 tokens and push the process past 1 GB) and thinking turned off (`SHOGAI_LOCAL_LLM_REASONING=on`
turns it on). `SHOGAI_LOCAL_LLM_VISION=off` skips the vision projector. Port 8090 belongs to the relay container,
hence 8095 (`SHOGAI_LOCAL_LLM_PORT`). Extra arguments go to `llama-server`.

Measured on an Apple M4 (16 GB), Metal, 8k context, vision loaded: 1,082 MB at most over the whole bench, including
a prompt that fills the context (574 MB peak footprint + 508 MB of weights mapped from the GGUF file, which Activity
Monitor does not show); about 45–53 tokens/s generated. All 13 bench cases pass, the tool call and thinking
included. **With the vision projector the model is over the 1 GB budget at every size**; with
`SHOGAI_LOCAL_LLM_VISION=off` it stays under up to 16k ([details](docs/macos-packaging.md#local-model-for-the-package)).

Peak RAM by context size, Qwen3.5-0.8B (weights included); chat, JSON notes, a full context and 30 requests in a row
pass at every size. The Models page shows the "with vision" row next to each size:

| Context | 4k | 8k (default) | 16k | 32k |
|---|---|---|---|---|
| Peak RAM, with vision | 1033 MB (over) | 1082 MB (over) | 1189 MB (over) | 1390 MB (over) |
| Peak RAM, without vision | 845 MB | 850 MB | 953 MB | — |
| Reading a full context | 5 s | 11 s | 34 s | 80 s |

`python3 scripts/local-llm-bench.py --ctx 4096,8192,16384,32768` repeats this; each size gets a fresh server.

**Internet tools.** While this computer is online, the local model gets `open_url` (read a web page) and, when a
search provider is set up, `web_search`. Offline, it gets neither and answers from what it knows. Search providers,
first one set wins: `BRAVE_SEARCH_API_KEY`, `TAVILY_API_KEY`, `SHOGAI_SEARXNG_URL` (your own SearXNG), or
`SHOGAI_WEB_CONTACT` (your email or URL), which turns on Wikipedia search because Wikimedia requires contact details
in the User-Agent. Only public internet addresses can be opened: links to this computer (including this app's API on
`:8000`) or the local network are refused at every redirect. Queries and opened links leave your machine;
`SHOGAI_LOCAL_WEB=off` turns the tools off.

**Offline mode.** `SHOGAI_OFFLINE=1` makes sure nothing leaves this computer for an AI service: every call to Gemini,
the vision API (`SHOGAI_VISION_API_KEY`) and the local model's internet tools fails with one clear message instead.
Jobs set to Local keep working; jobs still on the cloud (and video, audio and papers, which only Gemini reads) answer
"Offline mode is on". The sidebar and the Models page show it, and the Models page flags each job still on the cloud.
Your Shōgai Relay is not affected. In the macOS app: `open --env SHOGAI_OFFLINE=1 /Applications/Shogai.app`;
`./scripts/privacy-check.sh` runs an offline session in the app and checks that it connects to nothing outside the
Mac and leaves no personal detail in logs or caches.

```bash
cd backend && uv run python -m shogai.local_llm "What is Hội An known for?"
```

**Client.** `backend/shogai/local_llm.py` talks to any OpenAI-compatible server: the local model by default, and the
hosted vision model (`SHOGAI_VISION_API_KEY`, through `vision.py`). It offers structured JSON checked against the
app's schemas, plain text, streamed text and streamed tool chats, and writes every call to the usage log. Answers
that come back in code fences, wrapped in prose, with trailing commas or cut off at the token limit are repaired
first; a cut-off list keeps only its finished items. An answer that still doesn't fit the schema goes back to the
model once with the error. The local model reads each source without the profile so far, because it
repeats that as if the new source said it. Its notes are corrected too: an observation it repeats is kept once, a year
that isn't in the source is dropped, and "not about this person" counts only when it observed nothing.

### When Hugging Face can't be reached

A computer that has the model can share it with other Shōgai apps. On that computer:

```bash
./scripts/share-model.sh     # prints its address, e.g. http://192.168.1.20:8097, and runs until Ctrl-C
```

An app that knows the address (`SHOGAI_LOCAL_LLM_FALLBACK`) still asks Hugging Face first. If that can't be reached,
stalls or refuses, it continues the same download from the other computer, and checks the files against the same
pinned SHA256, so a wrong or changed copy is refused. Put the address into the app when you build it
(`SHOGAI_LOCAL_LLM_FALLBACK=http://192.168.1.20:8097 ./scripts/ubuntu-app.sh`), or set it when you start one. The
computer hands out the two model files and nothing else. Its address works on the same network only, unless you put a
tunnel or a proxy in front of it (`./scripts/share-model.sh local`).

## Ubuntu app

```bash
./scripts/ubuntu-app.sh            # build build/ubuntu/shogai_<version>_amd64.deb
./scripts/ubuntu-app.sh check      # build it, then run it from the package in an empty environment and check it; and
                                   # install and update it on a clean Ubuntu in memory (scripts/ubuntu-rehearsal.sh)
sudo apt install ./build/ubuntu/shogai_*_amd64.deb     # add --reinstall for a new build of the same version
```

One package with everything in it, like the Mac app: its own Python, `heic2png`, `llama-server` (on the processor, not
the graphics card) and a window. It is built on Ubuntu, for x86-64 PCs with AVX2 (since about 2013), and runs on the
Ubuntu version it was built on or a later one. `./scripts/ubuntu-app.sh --help` lists what the build needs.

- **Your data** is in `~/.local/share/shogai/data`, readable only by you, with `backups/` and the local model's
  `models/` beside it. Removing the app leaves it there. File ▸ *Import Data Folder…* copies in another data folder,
  such as `data/` of a source checkout, after a backup. File ▸ *Change Data Folder…* keeps the data in a folder you pick.
- **The Gemini key** goes in on the Models page and is kept in the login keyring (GNOME Keyring).
- **The log** is `~/.local/state/shogai/shogai.log`.
- **Not in it for now:** *About me* and the public page (off, as in the Mac app).

### Updates of the Ubuntu app

The app finds and downloads a new version as the Mac app does, from `update-ubuntu.json` of the latest GitHub release,
signed with the same key. *Restart now* then has Ubuntu ask for an administrator's password and runs
`/opt/shogai/install-update` as root. That program belongs to root, trusts nothing in your folders, and checks everything
again: it installs only a newer Shōgai that the developer signed, from a copy only root can change. Then the new version
opens with the same data. Where Ubuntu can't ask for a password, the app shows the same command to run with `sudo`.
There is no going back to the version before; install its package from GitHub if you need to.

To publish one, after `./scripts/publish-release.sh` has made the release on the Mac:

```bash
./scripts/release.sh                 # every test, then the package, from the commit the Mac app was built from
./scripts/publish-ubuntu.sh --dry-run   # then without --dry-run: adds the package and update-ubuntu.json to the release
```

The package can also be built first: then the Mac app is built from its commit ([how](#one-version-one-commit)).
`release.sh` needs every check to run; `SHOGAI_CHECK_ALL=0` lets one that this computer can't run be skipped with a note,
such as the install on a clean Ubuntu, which knows only Ubuntu 26.04.

It signs with the update key, which the Mac has in its keychain: copy it over once with `./scripts/update-key.sh export
FILE` there and `./scripts/update-key.sh import FILE` here (it goes into the login keyring), then delete the file.

A version without a Mac app gets a release of its own with `./scripts/publish-ubuntu.sh --alone --notes FILE`, which needs
no key. GitHub must not call it the latest release, and the script sees to that: Mac apps look for their `update.json` in
the latest one, and the website for the Mac app. So installed Ubuntu apps are not offered it either; people download it.

## Run with Docker

One image holds the built UI and the API (http://127.0.0.1:8000). It reads `backend/.env` and mounts the data
folder (`./data`), so Docker and the scripts above share the same database. Needs Docker with Compose v2.

```bash
./scripts/docker.sh             # deploy the main branch as shogai:<VERSION> (first time: mkdir data)
./scripts/docker.sh logs -f     # any other arguments go to `docker compose`
./scripts/docker.sh down
```

- The ports are published on `127.0.0.1` only: 8000 for the app, 8001 for the public page. Stop
  `./scripts/start.sh` first, or pick other ports: `SHOGAI_PORT=8080 SHOGAI_PUBLIC_PORT=8081 ./scripts/docker.sh`.
- On Linux, the data folder must be writable by uid 1000 (or set `user:` in `docker-compose.yml`).
- The local AI model is not in the image: it runs on the host (`./scripts/local-llm.sh`, which deploy starts when a
  job is set to it), and the container reaches it at `http://host.docker.internal:8095/v1`. The Models page in Docker
  switches jobs and shows the model's state, but can't start, stop or resize it: do that on the host. This works as
  is on Docker Desktop (Mac, Windows); on Linux, `llama-server` must also listen on the Docker bridge address.

### Deploys keep your data

`./scripts/docker.sh` always deploys the committed `main` branch, whatever branch this folder is on: it builds from a
temporary checkout of `main` (its code, `VERSION` and `docker-compose.yml`), so your branch and uncommitted changes
stay as they are and are not deployed. `SHOGAI_DEPLOY_BRANCH` picks another local branch. If GitHub's `main` is ahead
of your local `main`, it says so and deploys the local one (`git fetch origin main:main` brings it up to date).

It deploys in this order and stops at the first problem:

1. Builds the new image while the current version keeps serving, then checks there's free disk space for the
   backup (up to the data folder's size). If not, it stops here and the current version keeps running.
2. Stops the current version. Running jobs (consume, rebuild, library scan) get up to 4 minutes to finish
   (`SHOGAI_SHUTDOWN_GRACE`); Docker waits up to 5.
3. Backs up the data folder to `backups/<time>-deploy-<old>-to-<new>.tar.gz` and reads the archive back. If the
   backup fails, the old version is started again and nothing is deployed.
4. Starts the new version and waits until it reports healthy; if it doesn't, it prints how to go back.

The data lives on the host, never in the image or the container, so new images, rebuilds and `docker compose down`
(with or without `-v`) leave it alone. Files are written to a temp file and then renamed, so a stop or crash never
leaves half a file. The data folder is never created automatically: a wrong path stops the start instead of opening
an empty database.

- **Another data folder in the Mac or Ubuntu app:** *Settings* ▸ *Change folder…*, or File ▸ *Change Data Folder…*,
  copies your data to an empty folder you pick (or uses a Shōgai data folder as it is) and keeps using it. The old folder stays until you delete it
  ([details](docs/macos-packaging.md#data-folder-import-and-gemini-key-tsk-0094)).
- **Another data folder from source:** stop Shōgai, run `cd backend && uv run python -m shogai copy ~/Shogai/data`, then
  set `SHOGAI_DATA_DIR=~/Shogai/data` in `backend/.env`.
- **Data outside the repo (Docker):** set `SHOGAI_DATA_PATH` and `SHOGAI_BACKUP_PATH` in your shell (e.g. `~/Shogai/data`,
  `~/Shogai/backups`), so a re-clone or `git clean -X` can't take them along.
- **Backups:** `./scripts/docker.sh backup` makes one now. The newest 20 are kept (`SHOGAI_BACKUP_KEEP`, `0` keeps
  all). `backups/` is gitignored and never sent to the Docker build.
- **Restore:** `./scripts/docker.sh restore backups/<file>.tar.gz` stops Shōgai, backs up the current data
  (`…-before-restore.tar.gz`), then puts the archive's data in place.
- **Roll back a release:** restore the backup its deploy made, then start the older image:
  `SHOGAI_VERSION=0.1.0 docker compose up -d --no-build`. Restore first, because the newer version may have changed
  the files in ways the older one doesn't expect. Changes made after that backup stay in the `before-restore` backup.
- Point Docker or the local scripts at a data folder, not both at once.
- Advisor chats are stored in the browser for each address; keep using the same URL to see them.

### Versions

`VERSION` at the repo root is the release version. `./scripts/docker.sh` tags each build `shogai:<VERSION>` (and moves
`shogai:latest` to it), and stamps the git commit of `main` and the build
time. The running version shows in the sidebar footer (hover it for commit and build time), in `GET /api/health`
(`version`, `commit`, `built_at`) and as OCI labels (`docker inspect shogai:0.1.0`).

- **Release:** set `VERSION` (e.g. `0.2.0`) and commit it to `main`, then run `./scripts/docker.sh`. Earlier images stay: `docker images shogai`.
- `SHOGAI_IMAGE` renames the image (default `shogai`).
- **Publish the image:** `./scripts/docker.sh push` builds GitHub's `main` in a temporary checkout and pushes it as
  `ghcr.io/<owner>/<repo>:<VERSION>` and `:latest`, listed under the repository's Packages. First it checks the
  image:
  - no env file and nothing under `app/data`;
  - not the Gemini key from `backend/.env`;
  - none of your person folder names.

  It refuses a `VERSION` that is published already. `--dry-run` builds and checks without pushing. It needs `gh` with
  the `write:packages` permission (`gh auth refresh -h github.com -s write:packages`), signs Docker in to ghcr.io
  only for the push (nothing stays in the keychain), and builds for this machine's platform (`linux/arm64` on a
  Mac with Apple silicon). GitHub makes a new package private: Package settings ▸ Change visibility makes it public.
  To run a published image:
  `SHOGAI_IMAGE=ghcr.io/<owner>/<repo> SHOGAI_VERSION=<version> docker compose up -d --no-build`.
- Plain `docker compose up -d --build` works too, but takes no backup and tags the build `shogai:latest` only,
  without commit or build time.
- **macOS app (beta, in progress):** `./scripts/release.sh` on the Mac runs every test suite, builds
  `Shogai-<VERSION>-arm64.dmg` and checks the app copied out of it, then puts the DMG and its SHA256 in
  `build/release`. It is signed ad hoc until there is an Apple Developer account, so a downloaded copy opens only
  after System Settings ▸ Privacy & Security ▸ Open Anyway ([details](docs/macos-packaging.md#dmg-and-release-gate-tsk-0096)).
  `./scripts/publish-release.sh --notes FILE` then publishes that DMG on the repository's Releases page as `v<VERSION>`,
  with what's new from `FILE` and install notes (`--dry-run` shows what it would publish, `--draft` keeps it unpublished
  until you press Publish). Installed apps offer it to their users within a day, if it is signed with the update key:
  `./scripts/update-key.sh create` makes that key once, before the first release that can update itself
  ([details](docs/macos-packaging.md#updates)).
- **Ubuntu app:** `./scripts/release.sh` on Ubuntu does the same for the `.deb`, and `./scripts/publish-ubuntu.sh` adds it
  to that release ([details](#updates-of-the-ubuntu-app)).

#### One version, one commit

The Mac app and the Ubuntu app of the same version are built from the same commit, whichever comes first:

1. The first `./scripts/release.sh` that passes, on either computer, saves its commit on GitHub as the tag `v<VERSION>`.
2. On the other computer, the same command builds that commit, even if its checkout has moved on. It does so in
   `build/release-source`, so your branch and files stay as they are.

The two apps can be at different versions: raise `VERSION` and build it on one computer only. A published version is not
built again. If a fault shows up once the commit is saved, fix it and raise `VERSION`. Only builds of `release.sh` count:
`macos-app.sh` and `ubuntu-app.sh` build whatever is in the checkout, and the publish scripts refuse a package that is not
from the version's commit.

## Configuration (`backend/.env`)

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | — | Required unless every job you use runs locally. Values in `backend/.env` override variables exported in your shell. |
| `SHOGAI_PROVIDER` | `gemini` | `local` runs the AI jobs on the local model (see *Local AI model*); video, audio and papers stay on Gemini. The Models page overrides it per job |
| `SHOGAI_PROVIDER_<JOB>` | — | Per job: `TEXT`, `IMAGE`, `SYNTHESIZE`, `ADVISOR`, `REVIEW`, `LIBRARY`, `REPLY`, `FLAGS` = `gemini` or `local` |
| `SHOGAI_OFFLINE` | off | `1` blocks every cloud call (Gemini, vision API, the local model's internet tools); local jobs keep working |
| `SHOGAI_LOCAL_LLM_URL` | `http://127.0.0.1:8095/v1` | The local model's API (`./scripts/local-llm.sh`) |
| `SHOGAI_LOCAL_LLM_CTX` | `8192` | Its context window; set the same value for the script and the backend |
| `SHOGAI_LOCAL_LLM_AUTOSTART` | `auto` | Whether `local.sh` / `docker.sh` start the local model: `auto` (when a job uses it), `on`, `off` |
| `SHOGAI_MODELS_DIR` | `~/.cache/shogai/models` | Where the local model's files are downloaded (the Mac app: `~/Library/Application Support/Shogai/models`; the Ubuntu app: `~/.local/share/shogai/models`) |
| `SHOGAI_LOCAL_LLM_MIRROR` | `https://huggingface.co` | A Hugging Face mirror to download the local model from; the files are still checked against their pinned SHA256 |
| `SHOGAI_LOCAL_LLM_FALLBACK` | — | Where to download it when that fails: a computer that runs `./scripts/share-model.sh`, e.g. `http://192.168.1.20:8097` |
| `SHOGAI_MODEL_ANALYZE` | `gemini-flash-latest` | Image / text / video / audio / paper analysis + fact-check |
| `SHOGAI_MODEL_SYNTHESIZE` | `gemini-flash-latest` | Merging sources into `profile.md` |
| `SHOGAI_MODEL_ADVISOR` | `gemini-flash-latest` | Chat agent (e.g. `gemini-pro-latest` for deeper answers) |
| `SHOGAI_VISION_API_KEY` | — | Set it (e.g. your ofox.ai key) to send images to an OpenAI-compatible vision model instead of Gemini |
| `SHOGAI_VISION_BASE_URL` | `https://api.ofox.ai/v1` | That model's API address |
| `SHOGAI_MODEL_VISION` | `qwen/qwen3.8-flash` | The vision model |
| `SHOGAI_HEIC2PNG` | found automatically | Path to the `heic2png` converter; `off` sends HEIC photos to the model as they are |
| `SHOGAI_USAGE_LOG` | `data/logs/token_usage.csv` | One row per model call (tokens, time); shown on the *Token usage* page |
| `SHOGAI_*_THINKING` | `low` / `medium` / `medium` | Gemini thinking level per stage |
| `SHOGAI_LANGUAGE` | `English` | Language profiles and source notes are written in |
| `SHOGAI_DATA_DIR` | `data` | Database folder (relative to repo root; the Mac app: `~/Library/Application Support/Shogai/data`; the Ubuntu app: `~/.local/share/shogai/data`; in both apps *Settings* or File ▸ *Change Data Folder…* picks another) |
| `SHOGAI_BACKUP_PATH` | `backups` | Where `python -m shogai backup` / `import` and `scripts/docker.sh` put archives |
| `SHOGAI_KEEP_MEDIA` | `true` | Keep original uploads next to the profile |
| `SHOGAI_GEMINI_API_VERSION` | `v1beta` | Gemini API version (keys in the `AQ.` format need `v1beta`) |
| `SHOGAI_SHUTDOWN_GRACE` | `240` | Seconds running jobs get to finish when the server stops (deploy, Ctrl-C); keep it under Docker's 5-minute stop timeout |
| `SHOGAI_PUBLIC_PROFILE` | `on` | *About me* and the public page; `off` hides them and keeps port 8001 closed (the Mac and Ubuntu apps set `off`). Requests and the relay stay |
| `SHOGAI_PUBLIC_DIR` | `data/public` | Your public notes (relative to the repo root) |
| `SHOGAI_PUBLIC_HOST` | `127.0.0.1` | Where the public page listens (Docker sets `0.0.0.0` inside the container) |
| `SHOGAI_PUBLIC_PORT` | `8001` | Port of the public page; `0` turns it off |
| `SHOGAI_PUBLIC_ASK` | `off` | `on` lets visitors of the public page ask an AI about you; it reads your public notes only |
| `SHOGAI_PUBLIC_ASK_PER_VISITOR` | `3` | Questions one visitor may ask a day. A visitor is an internet address, so people sharing a connection share them |
| `SHOGAI_PUBLIC_ASK_TOKENS` | `10000` | Tokens all visitors together may use a day, your notes and the instructions sent with each question included. The day starts at midnight, server time (UTC in Docker) |
| `SHOGAI_OUTBOUND_CLIENT` | — | Path of the `outbound-client` program. Reply drafts are then written by your own AI through your outbound-router server, whatever the *Models* page says |
| `SHOGAI_OUTBOUND_DIR` | `~/.config/outbound-router/client` | The folder with that program's key, if it isn't the usual one |
| `SHOGAI_PUBLIC_URL` | — | The address visitors use (your tunnel or proxy), shown on the *About me* page |
| `SHOGAI_RELAY_POLL` | `60` | Seconds between syncs with your Shōgai Relay; `0` syncs only when you press *Sync now* |
| `SHOGAI_UPDATE_URL` | the newest GitHub release's `update.json` (on Linux, `update-ubuntu.json`) | The installed app only: where it looks for a new version; `off` removes the feature. Offline mode turns it off |
| `SHOGAI_FEEDBACK_URL` | the developer's service | The feedback service ([feedback/](feedback/README.md)) the quick form and weekly usage counts go to once you allow it; `off` removes the feature. Offline mode turns it off |

## API

| Method & path | |
|---|---|
| `GET /api/health` | version + build stamp, config, Gemini status, the provider of each job, `busy` (adding files or running a job) |
| `GET /api/models` | each AI job with its provider (`gemini`/`local`), `.env` default and model; Gemini key and local model status |
| `PUT /api/models` | `{providers: {job: "gemini"\|"local"\|null}}`: switch jobs at once (`null` = back to `.env`); saved in `data/settings/models.json` |
| `DELETE /api/models` | forget every switch: all jobs follow `.env` again |
| `POST /api/models/local/start` | `{context}` (4096, 8192, 16384 or 32768): (re)start the local model with that context window |
| `POST /api/models/local/stop` | stop the local model (only a `llama-server` on its port) |
| `GET/POST /api/people` | list (each with `next_follow_up` and `open_follow_ups`) / create (`{name, relationship}`) |
| `PATCH /api/people/{slug}/properties` | update priority (whole number ≥ 1; `null` resets it to 4), follow_up, contacts (validated) |
| `POST /api/people/{slug}/follow-ups` | `{kind: "check-in"\|"promise", title, date, start?, end?, note?}` (`HH:MM` times; no start means all day) → the person, with `added`; turns `follow_up` on |
| `PATCH /api/people/{slug}/follow-ups/{id}` | `{done}`: tick a follow-up off or reopen it; the last open one done turns `follow_up` off |
| `DELETE /api/people/{slug}/follow-ups/{id}` | remove the line from `follow-ups.md` (404 when the line was edited meanwhile: reload) |
| `PUT /api/people/{slug}/aliases` | replace the nicknames (`{aliases: [...]}`, `[]` removes them): trimmed, repeats and the person's own name dropped; at most 12, of 80 characters each (422) |
| `GET/PUT/DELETE /api/people/{slug}` | read (with its `follow_ups`) / replace raw Markdown / move to trash |
| `POST /api/people/{slug}/rebuild` | re-merge all sources (background job) |
| `GET /api/people/{slug}/sources[/{sN}]`, `DELETE …/{sN}` | source notes |
| `GET /api/people/{slug}/media[/{file}]` | original uploads |
| `GET /api/search?q=&limit=` | notes (profiles and sources) that mention every word of `q`, accents optional: one hit per note with a plain-text snippet and highlight `ranges` |
| `POST /api/ingest` | multipart: `person`, `thoughts`, `files[]`, `manifest` (JSON `[{kind, note}]`), `links` (JSON `[{url, kind, note}]`) → job |
| `POST /api/organize/plan` | `{files: [{path, size, head}]}` (`head`: how a text file begins) → `{people: [{name, relationship, aliases, slug, files}], left_out: [{path, reason}], skipped: [{path, reason}]}` (`skipped`: Shōgai data folders in it, not read); creates nothing |
| `POST /api/organize/person` | multipart: `name`, `relationship`, `aliases` (JSON), `slug` (empty creates them), `files[]`, `paths` (JSON, one per file) → `{slug, name, added, duplicates, filled}` |
| `GET /api/graph` | links between people from their References sections (+ entries that match no one) |
| `POST /api/graph/link` | add the links found in notes and profiles to References sections; returns the new graph |
| `GET/POST /api/resources` | your resources, last edited first / add one (`{name, url?, markdown?}`) |
| `GET/PUT/DELETE /api/resources/{slug}` | read (with its `links`, `backlinks` and `file`) / replace / move to trash |
| `GET/PUT/DELETE /api/resources/{slug}/file` | its PDF or `.md` file: read / add or replace (multipart `file`) / move to trash |
| `GET/POST /api/orgs` | organizations, each with its `members` / create (`{name, relationship}`); elsewhere (`person` in `/api/ingest`, `focus` in `/api/chat`) one is `orgs/<slug>` |
| `GET/PUT/DELETE /api/orgs/{slug}` | read (with its `resources` and `suggestions`) / replace raw Markdown / move to trash; `aliases`, `properties`, `sources`, `media` and `rebuild` as for a person |
| `POST /api/orgs/{slug}/members`, `PUT/DELETE …/{id}` | add (`{person?, name?, role?}`) / change / remove someone who is part of it |
| `GET /api/library` | academic resources + scan status |
| `POST /api/library/scan[?force=true]` | scan new/edited notes (or all) for resources → job |
| `GET /api/jobs/{id}/events` | job progress as Server-Sent Events (replayable, `Last-Event-ID`) |
| `POST /api/chat` | `{messages, focus}` → SSE stream of `text` / `tool` / `done` / `error` events |
| `GET /api/me` | your public notes (drafts included), name and headline, the public page's address and state |
| `GET/PUT/DELETE /api/me/files/{path}` | read / create or replace (`{markdown}`) / move to trash |
| `GET /api/requests[?status=pending\|replied\|declined]` | requests sent to you, newest first, with counts |
| `GET /api/requests/counts` | how many are pending / replied / declined (the sidebar badge) |
| `POST /api/requests/{id}/reply` | `{message, publish?}`; `publish` appends the question and reply to `faq.md` |
| `POST /api/requests/{id}/decline` | `{message?}` |
| `POST /api/requests/{id}/draft` | `{instructions?}` → a Gemini draft from your public notes (nothing is sent) |
| `DELETE /api/requests/{id}` | move to trash (and delete it on the relay) |
| `GET /api/feedback` | feedback on or off, your choice (`consent`: `null` until asked), the install id, whether the quick form is due, its chips (404 when feedback is off) |
| `PUT /api/feedback/consent` | `{allow}`; turning it off clears the counts and anything not sent yet |
| `POST /api/feedback` | `{rating, chips, text}` → `{sent}` (`false`: kept and sent later); 409 without consent |
| `POST /api/feedback/shown` | the quick form was shown (sent or closed) |
| `POST /api/feedback/page` | `{template}`: count a page by its route template (`person`, never a path); only with consent |
| `DELETE /api/feedback/sent` | ask the feedback service to delete everything this install sent → `{deleted}` |
| `GET /api/update` | the installed app's updates: `phase` (`none`, `available`, `downloading`, `preparing`, `ready`, `failed`), the newer version offered, bytes fetched, why it must be installed by hand if so (404 outside the Mac app). The routes below answer the same |
| `PUT /api/update/auto` | `{auto}`: look for a new version once a day, or not |
| `POST /api/update/check` | ask GitHub now; 502 when that fails |
| `POST /api/update/download`, `DELETE …` | `{version}`: download and check it in the background / stop |
| `POST /api/update/restart` | `{version}`: install it and open it; 409 while jobs run |
| `POST /api/update/installer` | `{version}`: open its DMG, or the folder with its package, for an app that can't replace itself |
| `POST /api/update/seen` | the user has seen what the last update brought |
| `GET /api/relay` | the relay you're connected to, your keys, the last sync and its error |
| `POST /api/relay/connect` | `{server, code}`: open an account on a relay |
| `POST /api/relay/disconnect` | delete that account (its keys and questions) and forget the relay |
| `POST /api/relay/keys` | `{label}` → a new key; the relay gets only its hash |
| `DELETE /api/relay/keys/{id}` | revoke a key |
| `POST /api/relay/sync` | sync now |

The public page (port 8001) serves the visitor page at `/`, `/llms.txt`, `/docs` and these routes only
(port 8000 has them too, for the preview at `/ask.html`):

| Method & path | |
|---|---|
| `GET /api/public[?full=true]` | your name and headline, the list of public notes (with their text) |
| `GET /api/public/files/{path}` | one note |
| `GET /api/public/all` | every public note in one Markdown document (also `/llms.txt`, with how to use the API) |
| `GET /api/public/search?q=` | keyword search in the public notes |
| `POST /api/public/ask` | only with `SHOGAI_PUBLIC_ASK=on`: `{question}` → the AI's answer, streamed as plain text; the `X-Questions-Left` header has the visitor's questions left today (`429` when there are none) |

The relay's own API is in [relay/README.md](relay/README.md).

## Privacy

Everything is stored locally in `data/`. The server listens on `127.0.0.1` only (in Docker, the published ports are
bound to `127.0.0.1`). The public page (port 8001) serves `data/public/` only, read-only; nothing in your circle is
reachable from it, and it never calls Gemini, unless you turn on `SHOGAI_PUBLIC_ASK`: then a visitor's question and
your public notes go to Gemini, or stay on this computer when *Reply drafts* is set to Local. Questions people send you
with a key, and your replies to them, pass through your Shōgai Relay, whose operator can read them; the relay never sees
your circle, your other notes or the labels of your keys. Drafting a reply sends your public notes and the question to
Gemini, or to your own server when `SHOGAI_OUTBOUND_CLIENT` is set (it can read them, and so can the AI behind it). Content you consume is sent to the Gemini API for analysis, except for the jobs you run on the local model, which stay on this computer
(links it reads and web searches it makes do leave it) (uploaded video/audio/PDF files are deleted from Gemini right after
analysis; they would otherwise expire after 48 h). The analyzers are instructed not to infer sensitive
traits (health, religion, sexuality, politics…) from appearance and not to identify people by their face.
*Sort a folder* sends the paths of the folder's files, the start of its text files and the names of the people in your
circle to Gemini, or to the local model when *Notes & links* is set to Local on the Models page.

Feedback is off until you allow it. Then the app sends your quick-form answers and weekly counts of pages (by kind),
AI jobs and model calls, with a random install id, to the developer's feedback service on Google Cloud; never your
notes or the people in them. *Settings* turns it off and deletes what was sent.

Once a day the Mac or Ubuntu app asks GitHub which version is the newest. The request holds the app's version and nothing about
you; *Settings* turns it off. Updates are downloaded only when you say so, and installed only if the developer's key
signed them.

Photo metadata is read on this machine. The place name comes from an offline list (GeoNames), so a photo's GPS
position is never looked up online. The image model gets the time, device and place name; the source note keeps
the exact position as a map link, which the profile merge (Gemini) also sees. HEIC photos go to the model as PNG
without metadata; JPEG, PNG and WebP files go as uploaded, metadata included.

## Troubleshooting

- **`401 API key not valid … ACCESS_TOKEN_TYPE_UNSUPPORTED`** — an old `GEMINI_API_KEY` exported in your
  shell profile, or API version `v1`. Shōgai reads `backend/.env` with priority and pins `v1beta`.
- **429** — rate limit / quota; wait and retry. Requests are retried automatically with backoff.
- A source analysis looks wrong → delete it on the *Sources* tab, then *Rebuild profile*.
