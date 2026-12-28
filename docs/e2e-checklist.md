# End-to-end checklist: the installed macOS app

TSK-009.9. What a beta user does with `Shogai-<version>-arm64.dmg`, by hand, ideally on a **new standard (non-admin)
macOS user account**: nothing of Shōgai in its `~/Library`, its keychain or its privacy settings. The automated check
(`./scripts/macos-app.sh check`, see [macos-packaging.md](macos-packaging.md)) runs the app with an empty environment
but cannot click inside the window, answer macOS's own prompts or use a second account; this list covers that.

Use made-up people only. Never point the app at a real `data/` folder.

## Before the run

The tester's own (admin) account prepares:

1. **The account.** System Settings ▸ Users & Groups ▸ Add User: *Standard*, e.g. "Shogai Test" (`shogaitest`). Log in
   once, skip the Apple Account and Siri screens. Fast User Switching (Control Center) moves between the accounts
   without logging out. (To run it in your own account instead, first move aside `~/Library/Application Support/Shogai`,
   `~/Library/Logs/Shogai`, `~/Library/WebKit/app.shogai.Shogai`, `~/Library/Caches/app.shogai.Shogai` and the
   app's preferences, and stop any `llama-server` of your own; put them back afterwards.)
2. **Test files** in `/Users/Shared/shogai-e2e/` (readable by every account, made up, no real person):
   - `note-minh-anh.txt`: a note about a made-up friend, Minh Anh Vũ (birthday 12 March, new UX job in Tây Hồ,
     hiking at Ba Vì, tea, vegetarian, a brother in Đà Nẵng, Sa Pa photos, a made-up email). Don't use the phone
     number `0912 345 678`: it is the app's own placeholder, so it is in the UI's code and the privacy grep finds it;
   - `photo-birthday.heic`: a drawn birthday cake reading "Happy 27th, Minh Anh!" (HEIC, HEVC; `sips -s format heic`);
   - `import-sample/data/`: a source checkout's `data/` with two made-up people (`people/<slug>/profile.md` with
     `name` and `relationship`), for File ▸ Import Data Folder…;
   - `collect.sh`: run in the test account (`sh /Users/Shared/shogai-e2e/collect.sh <label>`), it writes what the
     app left on disk, its processes and ports, the log's tail, whether the keychain holds the key (never the key)
     and any made-up name found in the logs, caches and preferences to `/Users/Shared/shogai-e2e/evidence/`.
3. **A relay** for section I, on this Mac only: `cd relay && SHOGAI_RELAY_DATA_DIR=<scratch folder>
   SHOGAI_RELAY_SIGNUP_CODE=<code> uv run shogai-relay` (http://127.0.0.1:8090, reachable from both accounts).
4. **A process log** in the admin account, to time quits from outside the test account:
   `while :; do date +%T; ps -U shogaitest -o pid,ppid,etime,command | grep -E 'Shogai|-m shogai|llama-server' | grep -v grep; sleep 1; done > ps.log`.

Result: ✅ passed · ❌ failed (see Known issues) · ➖ not run (why). ✅* passed, done another way (Seen says how).
"Seen" says what was observed.

## Run

Build: v0.3.1 (4e14aa6), `Shogai-0.3.1-arm64.dmg` from the GitHub release | Date: 2026-12-15 | Mac: Mac16,12 (M4) |
macOS: 15.3 | Account: the tester's own admin account, at their request (the test account was made but not used),
with their Shōgai state moved aside and put back afterwards. The window was driven by Claude (computer use); the
tester answered macOS's prompts, typed the password and pasted the key.

### A. Download and install

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| A1 | In Safari, open the release page (github.com/hoangtrungnguyen/shogai/releases), download the DMG and its `.sha256` | Both in `~/Downloads`; the DMG is quarantined (`xattr -p com.apple.quarantine`) | ✅* | `gh release download` into an empty folder, then a Safari-style quarantine flag set on the DMG (`0083;…;Safari;…`) |
| A2 | Terminal: `cd ~/Downloads && shasum -a 256 -c Shogai-*.dmg.sha256` (from the release notes) | `OK` | ✅ | `Shogai-0.3.1-arm64.dmg: OK` |
| A3 | Open the DMG | A window with **Shogai** and an **Applications** link | ❌ | Known issue 1: macOS refused the ad hoc–signed, quarantined DMG ("Apple could not verify…", Done / Move to Trash), with no Open Anyway for it; a click on Move to Trash deleted it, twice. The same DMG converted unsigned (`hdiutil convert`) opened with no prompt: window with Applications (left) and Shogai (right). The rest of the run used that copy |
| A4 | Drag Shogai onto Applications | Copied to `/Applications` (a standard user is asked for an administrator's name and password: macOS, not the app) | ✅* | `ditto` from the mounted DMG plus the DMG's quarantine flag (the window was on another Space for the drag); the app then ran from an App Translocation path, as an app macOS did not see moved does |
| A5 | Eject the DMG | Ejects; nothing of it still in use | ✅ | Ejected |

### B. First launch (Gatekeeper)

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| B1 | Open Shōgai from Applications | macOS: "Apple could not verify 'Shogai' is free of malware…", **Done** / **Move to Trash** (as the release notes say). Click Done | ✅ | "“Shogai” Not Opened. Apple could not verify “Shogai” is free of malware…", Done / Move to Trash |
| B2 | System Settings ▸ Privacy & Security ▸ Open Anyway, then **Open** | The app opens; macOS does not ask again at the next launch | ✅ | "“Shogai” was blocked to protect your Mac." ▸ Open Anyway ▸ password ▸ Open; later launches of that copy asked nothing (quarantine flag `00c3…`) |
| B3 | Watch the window | Its start page, then the People page within about 5 s; title "Shōgai"; File, Edit, View, Window menus | ✅ | Server ready after 1.2–1.4 s, UI loaded; menus Shōgai, File, Edit, View, Window |

### C. Onboarding: the model download (setup screen)

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| C1 | First launch | The setup screen opens over the app and starts downloading Qwen3.5-0.8B (738 MB) at once, with progress | ✅ | Setup screen over People, 34 MB of 738 MB after about 4 s |
| C2 | After 100 MB or so, press **Skip: use Gemini only** | The screen closes; the download stops; the app works (People page) | ✅ | Closed; paused at 136,867,840 bytes; People page works |
| C3 | Quit (Cmd+Q) and open the app again | The setup screen does not open again | ✅ | Server stopped after 0.2 s, everything gone; reopened without the setup screen |
| C4 | Models page | The local model says it isn't downloaded, with **Resume** (or Download) and progress so far; **Start** is off ("Download the model first") | ✅ | First ❌ (Known issue 2): the tester's own Homebrew `llama-server` on 8095 showed as the app's model, running, with no Download row. With it stopped: "Not downloaded yet… Paused at 137 MB of 738 MB", Resume, Start off |
| C5 | Press Resume | It continues from where it stopped (not from 0), then both files pass their check; Start turns on | ✅ | Went on from 137 MB (`curl -C -`); both files in place (532,517,120 and 204,987,232 bytes), "Not running", Start on |
| C6 | (Optional, cuts this Mac's network) Turn Wi-Fi off during C5 for 10 s, on again | The Models page says why it failed and offers **Retry**, which goes on from there. Covered by the automated check (connection cut at 100 MB) when not run | ➖ | Not run: it would have cut the tester's network; the automated check covers it |

### D. Gemini key in the keychain

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| D1 | Models page: paste a Gemini API key (the tester types or pastes it), **Save** | Saved at once, no restart; the page shows only its last four characters | ✅ | After Remove key (D3, OK): "No API key yet", every Cloud job "No Gemini key…", keychain item gone, log "Gemini API key removed from the keychain." The tester pasted the key, Save: "API key saved in this Mac's keychain (ending …QEnw)", log "Gemini API key saved in the keychain." with no part of the key. (A first paste did not reach the field; Save stays off while it is empty) |
| D2 | Keychain Access ▸ login ▸ search "Shōgai" | One item, "Shōgai: Gemini API key" (service `Shogai`, account `GEMINI_API_KEY`); `collect.sh` says *present* | ✅ | `security find-generic-password -s Shogai -a GEMINI_API_KEY` finds it; `collect.sh`: present |
| D3 | **Remove**, then **Cancel** in the sheet | A sheet on the window asks "Remove the Gemini API key…?"; Cancel keeps the key | ✅ | Sheet "Remove the Gemini API key from this Mac's keychain? Jobs set to Cloud stop working."; Cancel kept it |
| D4 | Quit and open the app | The key is still set (read back from the keychain) | ✅ | Shown again after relaunch and after the reinstall (L4) |

### E. Onboarding: About me (prompt and confirm sheets)

From 0.3.2 the Mac app has the public profile off (`SHOGAI_PUBLIC_PROFILE=off`): E1–E2 were run on 0.3.1 and can't be
run on later builds. Confirm sheets are still seen in F6; the text-field sheet has no other place in the app.

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| E1 | Me page ▸ **New file**, type `about.md`, OK | A sheet with a text field (WebKit's `prompt()`); the file is created and opens | ✅ | Sheet with a text field; `about.md` made and opened with "# About" |
| E2 | Type a line, leave without saving (New file again) | Sheet "Discard your unsaved changes?"; Cancel keeps the text, OK drops it | ✅ | Sheet shown; Cancel kept the text. OK then leads to the name prompt; cancelling that leaves the unsaved text as it was (nothing done), which is fine |
| E3 | From 0.3.2: look at the sidebar and at Requests | No *About me* in the sidebar; Requests has no *Your public notes* button, no *Also add … faq.md* box, and its draft button says *Draft a reply* | | |

### F. Add a person, a note, a photo, a voice memo

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| F1 | People: **Add your first person**: "Minh Anh Vũ", college friend | The person page opens; People lists her | ✅ | "Create & add info" opens Consume with her chosen; Your circle 1 |
| F2 | Consume: Minh Anh, paste `note-minh-anh.txt`, **Consume with Gemini** | The job panel shows its steps; a source note is made and the profile gets the note's facts (birthday 12 March, hiking at Ba Vì, new job…) | ✅ | Typed in; "Profile updated"; s001 and a profile with the birthday, the job in Tây Hồ, hiking, tea, vegetarian, brother Khoa, phone and email in the header, each fact cited |
| F3 | Consume: drop `photo-birthday.heic` from Finder onto the page, Consume | Dropping works (the file is listed as a photo); the job reads it (cake, "27th", Ba Vì); the person page shows the photo | ✅ | Both ways: "click to browse" opens the Open panel, and a drop from Finder lists "photo-birthday.heic 22 KB Image". Gemini: "Minh Anh's 27th Birthday Cake Graphic", her 27th birthday on 12 March and the Ba Vì planning night [s2]; under Media |
| F4 | Consume: **Record** a voice memo (say a sentence about Minh Anh) | Two prompts, once: WebKit's (may 127.0.0.1 use the microphone) and macOS's ("Shogai would like to access the microphone"); after Allow it records with a timer | ✅ | The page says "Allow the microphone…"; the tester saw both prompts and allowed both; the next recording asked nothing |
| F5 | Stop, Consume | Saved as `.m4a`; the job transcribes it into a source linked to the recording | ✅ | `media/…voice-memo-….m4a` (0:24, 190 KB, ISO Media MP4) and s003 linked to it. Its content came out as ambient noise: the sentence was played through the speakers with `say`, which the microphone barely caught (test method, not the app) |
| F6 | Record again for over 15 s, press **Discard recording** | Sheet "Discard this recording?"; Cancel keeps it, OK discards it | ✅ | Sheet "Discard this recording?" at 0:19; Cancel kept recording |
| F7 | Mic denied: System Settings ▸ Privacy & Security ▸ Microphone ▸ Shogai off, record again | The page says the microphone is blocked (no crash); turn it back on | ➖ | Not run: the tester skipped it |

### G. Analyze and advise

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| G1 | Person page ▸ **Rebuild profile from all sources** | Sheet "Re-merge all N sources into Minh Anh Vũ's profile?"; OK rebuilds it, every fact still cited | ✅ | Sheet "Re-merge all 3 sources into Minh Anh Vũ's profile with Gemini?" (the wording then); OK: "Rebuild · Profile updated", citations kept |
| G2 | Advisor: "What could I give Minh Anh for her birthday?" | A streamed answer that uses her profile (hiking, the date); the conversation is saved in the list | ✅ | Streamed, cited s1/s2: a Sa Pa photo album, a vegetarian tea place, a Ba Vì day hike; avoid coffee; her birthday 12 March. In History (also after the reinstall) |
| G3 | Models page: set **Notes** to Local; Consume a two-line note about her | The app starts its own `llama-server` (process log), the job runs on the local model, a source is made | ❌ | Known issue 3: nothing started; the job failed with "The local model isn't running. Download or start it on the Models page, or switch this job to Cloud." After **Start**: the bundled `llama-server` (child of the app's Python, 127.0.0.1:8095) ran the job, s004 `model: qwen3.5-0.8b`, 20 observations, some invented (Known issue 7) |
| G4 | Models page: Notes back to Cloud | Saved; the next note goes to Gemini | ✅ | Notes: gemini-flash-latest; the local model kept running |

### H. Follow-up reminder

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| H1 | Person page ▸ Follow up: a check-in in 2 weeks, "ask about the Ba Vì trip", Save | Listed on her page with its date | ✅ | "In 2 weeks" (29/12/2026 10:00, 30 min) and the note; after Add to Google Calendar: "Added. Google Calendar opened in a new tab…", Open 1 |
| H2 | **Add to Google Calendar** | The default browser opens Google Calendar's new-event page filled in; the window stays as it was. Don't save it | ✅ | Chrome (the default here) opened `calendar.google.com/…/eventedit` with "Check in with Minh Anh Vũ", 20261229T100000–103000, Asia/Saigon, the note and a link to her page; not saved |
| H3 | Delete the follow-up | Sheet "Delete “…”? It is removed from follow-ups.md…"; OK removes it | ✅ | Sheet "Delete “Check in with Minh Anh Vũ”? It is removed from follow-ups.md. To keep it as done, tick it instead."; OK; `follow-ups.md` left with its heading only |

### I. Relay sync

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| I1 | Requests: relay `http://127.0.0.1:8090` and its sign-up code, **Connect** | Connected | ✅ | "Relay http://127.0.0.1:8090 · synced just now" |
| I2 | Keys ▸ New key "Test friend", **Copy link**, open the link in the default browser, ask a question | The relay page knows the key; the question is sent | ✅ | "Copied"; the link (`/#key=shk_…`) opened the "You’re asking / Ask this person" page (no owner name is set, so "this person"); sent: "Waiting · not picked up yet" |
| I3 | **Sync now**, write a reply, send | The question appears; the reply reaches the relay page | ✅ | "1 new"; reply sent; the relay page, after Refresh: "Answered" with the reply |
| I4 | **Disconnect** | Sheet "Disconnect from the relay?…"; OK disconnects | ✅ | Sheet "Disconnect from the relay? Your account there is deleted, with all your keys and the questions waiting there. Questions already here stay."; OK; Replied 1 kept |

### J. Window behaviour

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| J1 | Usage ▸ **Download CSV** | `token_usage.csv` in `~/Downloads`, shown in Finder | ✅ | 1,254 bytes, quarantined, no names in it; Finder came to the front; log "Download into …/Downloads." |
| J2 | A link in a profile or a source | Opens in the default browser, not in the app's window | ✅ | A `blog:` link added in the profile's Markdown showed as "example.com" in the header; clicking it opened Chrome at https://example.com/; the window stayed on the profile |
| J3 | File ▸ **Show Data in Finder** | Finder opens `~/Library/Application Support/Shogai/data` | ✅ | Finder at `…/Application Support/Shogai/data/` |

### K. Quit

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| K1 | With the local model running (G3), Cmd+Q | The window hides at once; within a few seconds Shogai, its Python server and `llama-server` are gone (process log) | ✅ | Shōgai ▸ Quit Shōgai: all three gone within a second, "Server stopped after 0.4 s (signal: 15 (SIGTERM))", nothing listening |
| K2 | Open the app, close its window (red button) | The app quits the same way | ✅ | Server stopped after 0.2 s |
| K3 | Open the app, Dock ▸ Quit | The same | ✅ | "Server stopped after 0.2 s", "Stopped." |

### L. Uninstall and reinstall

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| L1 | Drag `/Applications/Shogai.app` to the Trash, empty it | Gone (a standard user is asked for an administrator again) | ✅* | Removed with `rm -rf` (only the test copy; the tester's Trash left alone) |
| L2 | `collect.sh after-uninstall` | `~/Library/Application Support/Shogai` still holds `data/` (Minh Anh, her sources, photo, recording) and `models/` | ✅ | `data/` with her profile, 4 sources, the HEIC and the `.m4a`, history; `models/` with both files; keychain item present |
| L3 | Install again from the same DMG (A3–A5), open it | Opens (Gatekeeper again or not: note which) | ✅ | Gatekeeper again ("Not Opened", then Open Anyway and the password): Open Anyway counts for one copy of an ad hoc app, not its next install |
| L4 | Look around | Minh Anh with her sources and photo, the saved Advisor chat and the Gemini key are all there; no setup screen; the model is ready | ✅ | All there: 4 sources, the chat in History, the key (…QEnw); no setup screen; local model "Not running", Start on |

### M. File ▸ Import Data Folder…

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| M1 | File ▸ Import Data Folder…, choose `/Users/Shared/shogai-e2e` itself | A folder picker; then "Not a Shōgai data folder" and nothing changes | ✅ | Picker "Choose a Shōgai data folder: the one with people/ in it (data/ in a source checkout or a Docker install)."; then "Not a Shōgai data folder: /Users/Shared/shogai-e2e has no people folder…"; nothing changed |
| M2 | Again, choose `/Users/Shared/shogai-e2e/import-sample` | Sheet "Import 2 people from “data”?", saying the 1 person now in Shōgai is backed up first, then replaced; **Import** | ✅ | That sheet, naming the backups folder and asking to quit any other Shōgai using the folder |
| M3 | Watch | "Importing your data…", then "Import finished"; People lists Trần Bảo Ngọc and Lê Quang Huy | ✅ | The import took 0.1 s (too quick to see the first message); "Import finished: Imported 2 people (3 files)… The 1 person (24 files, 0.3 MB) it replaced is backed up in …"; People lists both |
| M4 | `collect.sh after-import` | `backups/<time>-before-import.tar.gz`, mode 600, holds Minh Anh's folder | ✅ | `20261215T101809Z-before-import.tar.gz`, `-rw-------`, 24 entries with her profile, photo and recording; the log names folders, not people |

### N. Full removal and a fresh start (optional)

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| N1 | Quit; delete the app, `~/Library/Application Support/Shogai`, `~/Library/Logs/Shogai`, `~/Library/WebKit/app.shogai.Shogai`, `~/Library/Caches/app.shogai.Shogai`, and the keychain item | `collect.sh after-removal` finds nothing of Shōgai | ➖ | Not run (optional): the keychain item was the tester's own, and C1–C5 cover the setup screen |
| N2 | Install and open again | The setup screen opens and downloads again | ➖ | Not run, as N1 |
| N3 | **Continue in the background** | The screen closes; the Models page shows the download going on, then ready | ➖ | Not run, as N1: this button is the one setup action not tried by hand |

### P. Privacy spot check

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| P1 | `collect.sh final` | No made-up name or note text in `~/Library/Logs/Shogai`, `~/Library/Caches/app.shogai.Shogai` or `~/Library/WebKit/app.shogai.Shogai`; the server listened on 127.0.0.1 only | ✅ | None. (A first grep matched `0912 345 678` in WebKit's cache, which holds only the UI's own files: it is the Phone field's placeholder.) The server listened on 127.0.0.1:47800 only, `llama-server` on 127.0.0.1:8095 |

### Q. Feedback (TSK-009.10, from the release after 0.3.2)

Needs the feedback service deployed (its address is the app's default `SHOGAI_FEEDBACK_URL`) and `./feedback/admin.sh`
for Q5. Checked on a source build against the service on the Firestore emulator (2026-12-18); not yet in the app. Q7's
timing was checked there too with the form's random chance fixed to yes: it came at 120 s and not before, and after it
was sent the next launch asked at 2 minutes and got no form (shown twice this week, once today).

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| Q1 | A fresh install, once the setup screen is closed | "Help improve Shōgai?" saying what is sent and what never is, with **Allow** and **Don't allow** the same size; it never covers the setup screen. Esc closes it, and it asks again at the next launch | | |
| Q2 | **Don't allow**, then use the app a few minutes | Settings: the switch is off, no install id; the admin page shows nothing new | | |
| Q3 | Settings ▸ the switch on | "Thank you: feedback is on."; an install id appears | | |
| Q4 | **Give feedback now**: 4 stars, a chip, a few words, **Send** | The card in the bottom-right corner says "Thank you, it's sent." (offline: "Saved, will send when you're online.", sent at the next try) | | |
| Q5 | `./feedback/admin.sh` | The rating under Latest ratings, with the app's version and "macOS … · app"; it counts in By app version and Chips picked | | |
| Q6 | Settings ▸ **Delete what I've sent**, OK in the sheet | "Deleted N items from the feedback service."; the admin page no longer has them | | |
| Q7 | Keep using the app over a few days | The quick form comes by itself about 2 minutes after some launches: at most twice a week, never twice in a day | | |

### R. Updates (from the release after 0.3.3)

Needs two releases that trust the same update key: install the older one, as in A and B, then publish the newer one.
`./scripts/macos-app.sh check` does R2, R4, R6 and R9 with a stand-in for GitHub, but not with a copy that came through a
browser and Open Anyway, and nobody sees the window.

Run on 2026-12-24 (macOS 15.3), before any release has updates: the app from the DMG that `./scripts/release.sh` built from
the code of ed22f4d, in a scratch folder with made-up people; a stand-in for GitHub on this Mac, with GitHub's redirects;
the update information signed with the real key; 0.4.0, the same source with `VERSION` raised, and 0.5.0, which can't
start. Claude drove the window (computer use), with notes analysed by Gemini before and after. Found and fixed: after *Go
Back*, the dialog about the version that didn't start had no button to close it; opened from the menu bar, the dialog had
a focus ring around it; *Continue the download* gave the whole size instead of what is left. The fixed UI was looked at in
the same app, and did the lost connection in R3 and one more update. **Still to do: R5, R8, R10, and R11, the one closest
to what a user does.**

| # | Step | Expected | Result | Seen |
|---|---|---|---|---|
| R1 | Open the older version, installed in `/Applications` through Safari and Open Anyway; wait a minute | *Update to …* in the sidebar, by itself | ✅* | From the scratch folder (R11 is still to do): it looked 20 s after launch, and *Update to 0.4.0* was there within a minute |
| R2 | Click it, then **Download the update** | What's new, as in the release's notes; progress; then **Restart now**. macOS asks nothing (no "files on a removable volume") | ✅ | Version, date, notes, 63 MB; progress; **Restart now**. No permission prompt in macOS's log for the whole run |
| R3 | **Stop** during the download, then **Continue the download** | It goes on from where it was | ✅ | Stopped at 13 MB, went on from there (HTTP 206). With GitHub gone at 10 MB: "GitHub could not be reached…" after 7 s, and **Try again (53 MB left)** went on from there |
| R4 | **Restart now** | The app closes and opens again within seconds as the new version, without Open Anyway and without "prevented from modifying apps"; the people and chats are all there; the sidebar has *What's new in …* | ✅* | From the scratch folder (R11): 0.4.0 ran about 4 s later, every data file byte for byte as before, the Gemini key still read; *What's new in 0.4.0* went away once read. While 2 jobs ran it refused: "Shōgai is still working on 2 jobs. Update when it is done." |
| R5 | Record a voice memo | macOS asks for the microphone once more (known limit), then it records | | |
| R6 | From the older version again: download, **Later**, Cmd+Q, open the app | It is the new version | ✅* | With 0.5.0 (R9): quitting put it in place and the app stayed closed; opening the app opened 0.5.0. With a version that works, only `macos-app.sh check` |
| R7 | Shōgai ▸ Check for Updates… on the newest version; again with Wi-Fi off | "Shōgai is up to date"; "GitHub could not be reached…" | ✅* | Both; Wi-Fi stayed on, the stand-in for GitHub was stopped instead |
| R8 | In a standard account, with the app installed by an administrator: update | "Your account on this Mac may not change the folder Shōgai is in", and the steps to install by hand work | | |
| R9 | Put a version that can't start in `updates/ready` as `check_update` in `scripts/macos-app.sh` does, then **Restart now** or quit and open | "Shōgai … did not start"; **Go Back** opens the older version with the same data | ✅ | 0.5.0 downloaded, put in at quitting: "Shōgai 0.5.0 did not start. You can go back to version 0.4.0. Your data stays as it is."; **Go Back**: 0.4.0 with the same data. Check for Updates… says why 0.5.0 isn't offered again |
| R10 | Settings ▸ Updates ▸ the switch off, open the app the next day | "Last checked" stays as it was | | |
| R11 | R1, R2 and R4 with the older version downloaded in Safari, moved to `/Applications` and allowed with Open Anyway, and both versions on GitHub | The same; macOS asks nothing at the restart | | |

## Known issues

Found in the v0.3.1 run. Fixed in the branch that adds this file, unless it says otherwise; the published v0.3.1
keeps 1–6 until the next release.

The fixes for 1–3 were checked in a rebuilt app (6060cb1, 2026-12-16):

- `./scripts/macos-app.sh dmg` passed, the full check included: the DMG is unsigned, and the app copied out of it
  passes every check.
- A copy of that DMG flagged as a Safari download opened with no prompt: it mounted within a second, as a
  quarantined volume. The app in it is still rejected by Gatekeeper and needs Open Anyway, as B1–B2.
- The built app ran with an empty home folder while another server answered on 127.0.0.1:8095. It reported its
  model address as 127.0.0.1:47801 and its downloaded model as not running, so it ignored the server on 8095.
  Switching Notes to Local through the Models page's API started the bundled `llama-server` on 127.0.0.1:47801
  only, as a child of the app's server; it answered after 23 s (first load, with vision). On quit (SIGTERM, as
  Cmd+Q) the app, its server and the model stopped, and the server on 8095 kept running.

1. **The ad hoc–signed DMG is refused when a downloaded copy is opened (A3).** macOS 15 assesses a quarantined DMG
   that carries a signature; an ad hoc one gets "Apple could not verify…", Done / Move to Trash, and no Open Anyway,
   so a beta user can't get past it and one click deletes the download. *Fixed:* `scripts/macos-app.sh dmg` signs the
   DMG only with a Developer ID, and its check fails if an ad hoc build's DMG is signed. An unsigned DMG opens with
   no prompt; the app inside still needs Open Anyway, as the release notes say.
2. **The app took any `llama-server` on 127.0.0.1:8095 for its own (C4).** A model the tester ran from source or
   Homebrew showed as the app's, hid the Download/Resume row, and the Models page's Stop would have killed it.
   *Fixed:* the app gives its backend its own model address, 127.0.0.1:47801 (`desktop/src/main.rs`;
   `SHOGAI_LOCAL_LLM_URL` set for the app still wins, as the checks need).
3. **Switching a job to Local did not start the local model (G3).** The app started it only at launch, so the job
   failed until Start was pressed. *Fixed:* the Models page's switch starts it in the app, as launch does, and
   leaves a model that is still loading alone (`backend/shogai/main.py`, `local_runner.py`, with a test).
4. **"Consume with Gemini" and "Analyzing … with Gemini…" while the job runs on the local model.** *Fixed:* the
   button says "Consume" and the job "Analyzing N source(s)…".
5. **The Models page said the local model "keeps running when the app stops"**, which is untrue in the Mac app (K1).
   *Fixed:* it says the Mac app stops it when you quit.
6. **The relay page wrote "Sent. this person’s answer…"** (and "this person declined…") when its owner has no
   name. *Fixed:* "This person" at the start of a sentence.
7. **The local model (Qwen3.5-0.8B) invents details.** From a two-line note it wrote "a woman in a red jacket" and
   copied facts from her profile into the new source. *Not fixed:* the model's limit; the Models page already says
   it finds about a third of what Gemini finds.
8. **The About me page shows `SHOGAI_PUBLIC_PORT=0`** ("The public page is off…"), an environment variable a Mac
   app user can't set. *Fixed in 0.3.2:* the Mac app has the public profile off (`SHOGAI_PUBLIC_PROFILE=off`), so
   About me isn't in the sidebar and `/me` shows "Nothing here".
9. **Each fresh copy needs Open Anyway again (L3)**, and every launch of a quarantined copy that wasn't moved by
   Finder runs from an App Translocation path. *Expected* until the app is signed with a Developer ID and notarized.
