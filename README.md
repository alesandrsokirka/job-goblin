# Job Agent 2

Finds data and analytics jobs, scores them with your local Ollama model, and writes a daily HTML shortlist with conversational cover notes. Your profile and generated letters stay on your PC. Job boards and publisher RSS feeds are fetched over the internet. Nothing is submitted or emailed automatically.

## Launchpad app (recommended)

Double-click **Launchpad** on your Desktop, or `Launchpad.cmd` in this folder.
It opens a local application at http://127.0.0.1:8765. No account or cloud hosting is needed.

- Remote-job inbox with company/title search and sorting.
- Saved, In progress, Applied and Dismissed queues, stored in SQLite.
- Editable introductions with witty/technical, technical, and concise styles.
- Verified resume stories; no generated achievements or invented metrics.
- **Apply** opens the employer form when a direct link is available. Review all fields and attachments before pressing Submit.
- **Apply with help** opens LinkedIn or Indeed in a separate window. Sign in there if needed and click Apply yourself. Once the employer site opens, return to **In progress** in Job Goblin, verify the domain, then click **Fill on …**. **Fill this step** checks for empty fields again on a later step.
- **Open in my browser** uses your normal browser session. Copy the employer form URL back into **Paste employer link** if the separate window cannot reach the site. Forms that depend on a signed-in session may require a second sign-in.
- For Easy Apply, select **Ask AI about a question**, paste one question and review the answer before copying. The assistant does not fill LinkedIn or Indeed pages.
- Links above the inbox open remote US searches for the selected role in your browser. Use **Paste text** to analyze a listing if the site limits automated access.
- If a submission is not detected, click **I submitted this application** and confirm after submitting.
- Opening a posting never marks an application as submitted.
- Your original resume PDF is accessible from the sidebar.
- Search runs on opening, then every hour while the app is open. Choose 30 minutes,
  one hour, two hours or four hours in Search settings, or pause automatic searching.
- Closing all app tabs stops searching within 90 seconds; the local server exits after
  about 150 seconds. **Quit app** stops immediately. Sleep/background throttling can
  pause activity; reopen the shortcut if the app reports a lost connection.
- Untouched matches first discovered over 45 days ago are omitted from Discover.
  Saved and applied history remains available. Confirm the role is still open on its website.

The previous **Alex Job Agent - Daily at sign-in** Windows task is disabled so
searches now follow the app's open/closed state. The installation script remains
available if you later want that independent schedule back.

The app uses the existing local Ollama scorer. Cover notes are assembled from
verified project blocks with a clearly disclosed AI-agent voice and are editable.
When Ollama is unavailable, keyword scoring continues; the app can still prepare
notes from verified stories. Board blocks and rate limits appear in Source health.

## Open your results

Double-click **open-latest.cmd** in this folder. It opens `output/latest.html`.

- `output/digest-*.html`: archived reports.
- `output/last-run.json`: counts, status, source errors, output path, and news source.
- `logs/agent.log`: rotating diagnostic log.
- `jobs.db`: saved jobs, processing queue, delivery state, applied flags, and run history.

A report is written even if there are no matches or sources fail. A blocked source is reported as an issue, not treated as proof that there are no openings.

## What the letters sound like

The agent assembles a short, conversational note with a concrete project story and a question about the work. Ollama chooses a relevant story from the verified, editable `cover_letter_stories` in your profile; code inserts those exact facts, so free-form model claims cannot introduce invented achievements. Every generated note ends with:

> This note was prepared by an AI agent I built and run locally on my PC.

Recent context comes from publisher RSS feeds, with a maximum age of 14 days. A related dated headline and source link are appended only when the news and posting share a specific technical topic. Unrelated headlines are omitted. Check each draft and the selected story before using it. No application is automatically submitted.

## Sources and coverage

Remote-only mode is enabled. Searches cover the United States with remote filters;
the profile requires remote work. Collection and final reports require explicit
remote evidence, reject hybrid/office requirements, and omit uncertain listings.
This also applies to older saved matches. Check each employer's permitted states
and any travel requirements before applying.

- Public Greenhouse employer feeds: Stripe, Reddit, Discord, DoorDash, Smartsheet, and OfferUp. Employer names/tokens are editable in `config.yaml`.
- LinkedIn guest search and Indeed public search remain enabled. They can deny requests or require verification; the agent stops that source for the run and continues with the others. It does not solve or bypass verification pages.
- Employer feeds include currently open matching roles, including older postings newly discovered by this agent. Their published or updated date is labeled accurately.
- Employer titles are filtered for your configured searches, analytics engineering, or business intelligence. Country-only US locations need explicit remote wording in the description to qualify.
- LinkedIn/Indeed start with a 48-hour window; after a gap, this expands to elapsed time since the last completed run, up to seven days. Search result caps still limit coverage.
- Default threshold is 55/100; up to five letters per run. Processing is capped at 35 new jobs and approximately 25 minutes, plus the current network/model request. Unprocessed jobs remain queued.

## Manual commands

Use PowerShell from this folder:

```powershell
.\.venv\Scripts\python.exe main.py --no-browser
.\.venv\Scripts\python.exe main.py --daily --no-browser
.\.venv\Scripts\python.exe main.py --dry-run --no-browser
.\.venv\Scripts\python.exe main.py --mark-applied 'greenhouse:stripe:12345'
.\.venv\Scripts\python.exe -m unittest discover -s tests -q
```

`--daily` enforces the daily guard. Without it, a manual run may run again that day. `--dry-run` uses sample jobs in an in-memory database, does not scrape or call Ollama, and writes only to `output/demo/`. It never changes the live job database or daily completion state. `--mark-applied` records an application you submitted yourself; it does not submit anything.

Double-click **run-now.cmd** for an interactive manual run.

## Settings

`profile.yaml` holds your experience, contact details, skills, cover-letter stories and requirements. It is created by the first-run wizard from your résumé and is never committed (see `.gitignore`). `config.yaml` controls searches, boards, model, limits, disclosure, and news feeds.

If an Ollama request fails, the agent stops making model requests for that run instead of repeating long timeouts. Full LinkedIn descriptions that cannot be fetched remain queued for a later run, rather than receiving permanent low scores from a title alone. Jobs with confirmed HTTP 404/410 descriptions are marked unavailable.

The model does not have to live in Ollama. Point `ollama.url` in `config.yaml` at any OpenAI-compatible local server (Magnitude, LM Studio, llama.cpp: an address ending in `/v1`) and set `ollama.model` to the id that server lists. Add `ollama.fallback` with a second `url` and `model` and the app uses it whenever the main server is not running.

The original 128 saved jobs and their application state are preserved. Legacy sample rows remain archived and will not reappear in real reports. Job IDs deduplicate within each source; the same opening advertised on different sources can still appear twice.

## Reinstall or manage the task

```powershell
.\install-daily-task.ps1
Get-ScheduledTask -TaskName 'Alex Job Agent - Daily at sign-in'
Disable-ScheduledTask -TaskName 'Alex Job Agent - Daily at sign-in'
Enable-ScheduledTask -TaskName 'Alex Job Agent - Daily at sign-in'
```

If the folder moves, recreate the Python virtual environment and reinstall the task, because both contain absolute paths.

For a new environment:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\install-daily-task.ps1
```

Public API documentation: https://docs.greenhouse.io/job-board
Local model API: https://docs.ollama.com/api/generate
Task Scheduler: https://learn.microsoft.com/en-us/powershell/module/scheduledtasks/new-scheduledtasktrigger

## Supervisor, AI setup and sharing (added December 9, 2026)

- **Agent supervisor** panel: after every search it pauses boards that block the
  agent (HTTP 429/403: 2h, then 6h, then 24h; "Try again now" clears it), writes a
  short review (facts from code, one line of advice from the local model) and offers
  bounded adjustments (match threshold, search interval, turning a board off).
  Nothing changes until you click Apply; every adjustment has Undo. Adjustments are
  stored in `jobs.db` (`supervisor_overrides`), `config.yaml` is not edited.
- Your Saved / In progress / Applied / Dismissed decisions are added to the scoring
  prompt as preference examples once there are at least three.
- **AI setup** (sidebar): detects GPU/RAM/disk, recommends a qwen3 model, installs
  Ollama from ollama.com if missing, downloads the model and measures its speed to
  set the timeout.
- **Profile & resume** (sidebar): first-run wizard for new users; re-running it
  replaces `profile.yaml` (the old one is kept in `backups/`).
- **Sharing**: run `.\build-package.ps1`. It writes `dist\JobAgent.zip` with program
  files only (no profile, resume, jobs.db, browser profile or logs) and refuses to
  build if your name/email/phone appear in any packaged file. Friends unzip it and
  run `Install.cmd`.

## Version 2.1.0 (December 9, 2026)

- Launchpad opens in its own window (Edge or Chrome app mode; `app.py --tab` for a
  browser tab). Apply and "View original posting" open in your default browser.
- macOS: `Install.command` and `Job Agent.command`; AI setup recognizes Apple
  Silicon shared memory and installs Ollama for Mac.
- Cover notes speak as the agent: who built it, whom it works for, that it only
  shortlists the strongest matches, and which posting skills appear on the resume.
  In friends' packages, notes credit the builder (`agent.creator` in config.yaml;
  `build_package.py --no-credit` to turn it off).
- Partial skill overlap now scores as a good fit; existing scores are not recalculated.
- Pay is read from postings: shown on cards, sortable, and filterable (minimum pay,
  only jobs that list pay).
- `.\build-package.ps1` now writes `dist\JobAgent-<version>.zip` for Windows and Mac.

## Direct employer applications (2.1.0)

- New public sources: Lever (`lever.companies`) and Ashby (`ashby.companies`) in
  config.yaml, next to Greenhouse.
- `direct_links: true`: for LinkedIn/Indeed matches, the agent checks whether the
  employer has a public Greenhouse/Lever/Ashby board (cached 30 days). If the same
  role is there, Apply opens the employer's posting ("Direct on employer site"),
  the LinkedIn/Indeed duplicate is hidden, and the board joins future searches.
  A board is only added after a matching role confirms it belongs to that employer.
- Employers with their own career systems (Amazon, Microsoft, Workday sites) are
  not covered; "Find on company site" opens a web search for the role instead.
- Nothing is submitted automatically, and LinkedIn/Indeed protections are not bypassed.
- The local model now ranks which verified stories each app cover note leads with
  (up to 20 matches per search, stored in `jobs.story_ids`); "Another angle" moves to
  its second pick. The model only orders existing stories and never writes note text.
  Untouched drafts are labelled "Story chosen by your local AI". Without Ollama,
  keyword matching chooses as before.
- Cover letter files: the **PDF** and **Word** buttons next to the note save it to
  `Downloads/Job Agent letters/<Name> - Cover Letter - <Company>.pdf|.docx` (name and
  contact header, date, company, "Re: <role>", the note) and show the file in
  Explorer/Finder. **Apply** also saves the PDF, ready to attach in the employer's form.
  The app never uploads anything itself.

## Version 2.2.0 — Job Goblin

- The app is now called **Job Goblin** (new goblin-with-a-monocle icon in the window,
  the desktop shortcut and the friend package).
- **Application window** (`job_agent/apply_window.py`): Apply opens the employer's form
  (Greenhouse, Lever, Ashby and other employer sites; not LinkedIn/Indeed) in a separate
  Playwright browser window with its own profile (`.apply-profile`). Filling, in order:
  standard fields by rule (green), the person's earlier answers to the same question
  (green), then the local AI (blue) for the rest using only the résumé text, the profile
  and earlier answers. AI answers are validated: choices must be one of the form's
  options, numbers must appear in the facts, and prose must mostly use words from the
  facts. Work authorization, visa, salary, demographics, consent and similar questions are
  never sent to the AI (demographics default to the "decline" option); they stay orange
  for the person. Saved form answers: `application_answers` table, editable under
  **Saved answers**. The window never presses Submit and does not touch CAPTCHAs. When
  the employer's page confirms the application, the job is marked applied.
  Settings: `apply_window: false` to use the normal browser, `apply_ai: false` to fill
  without the AI.
- Witty cover notes add a true fun fact from the agent's own week ("I read 59 postings
  and passed 18 to Alex; you're one of the 18", only when that is literally true for the
  posting), an "Exhibit A" story header, and a rotating P.S. joke about the agent itself.
- Submission is also detected without a thank-you page: the person pressed the form's
  submit button, the site accepted a POST afterwards (uploads, résumé parsing and
  analytics excluded), and no form errors are visible 2.5 s later. Also counted when the
  tab is closed right after a successful submit.
- Standard questions (work authorization, sponsorship, salary) are answered once in
  **Saved answers** (stored as `std.*` in `app_settings`), required before applying,
  and filled into matching questions on every form (choices matched to the form's
  options). Form answers are now saved as the person types and when the window closes;
  React-select pickers are read from their own control (fixes "+1" being stored).
  The window is raised to the foreground on Windows. App log: `logs/app.log`.
- No duplicate applications: a role whose employer (suffixes like Inc ignored) and title
  (`direct.same_role`) match an application already sent is hidden from Discover, flagged
  "Already applied" elsewhere, and Apply asks before opening it again.
- Pickers (react-select) are chosen from their own opened list, with "City, ST" mapped to
  a matching city or the state's full name; all pickers are closed after filling so the
  first click on Submit works.
- Work arrangements: choose Remote / Hybrid / On-site at the top of the app (or in setup).
  Hybrid and on-site roles are searched and kept only near your city/state; remote stays the default.
- Standard answers (work authorization, sponsorship, salary) are also learned from what you type
  in an application form, so the next form gets them automatically.
- Starting the app while an older copy is running replaces that copy (code fingerprint check);
  on Windows the port is bound exclusively so two copies can't share it.
- More jobs, legitimately: a built-in catalog of ~80 employer boards (Greenhouse/Lever/Ashby,
  `job_agent/catalog.py`, off with `catalog_boards: false`); Remotive and Himalayas public APIs
  (`boards.remotive` / `boards.himalayas`, Remotive read at most 4×/day as it asks); LinkedIn jobs
  whose description is rate-limited are scored from title/company/location ("Title only").
- Add a job by link: paste a LinkedIn, Greenhouse, Lever, Ashby or any careers-page link above
  the list; the app reads that one public page (schema.org JobPosting for other sites), scores
  it, and always shows it. It never signs in to LinkedIn or works around blocks.
- After applying: each applied job has a stage (waiting, replied, interview, offer, not this time),
  a follow-up reminder after 7 days without a reply (with a ready message to copy), and numbers
  for the Applied list (reply rate, interviews, offers).
- Interview prep: the local model lists likely questions and ties each to one verified story;
  hints that add anything not in that story are dropped. Works without AI with standard questions.
- LinkedIn "Title only" matches are re-read and re-scored once LinkedIn answers again; a board
  switched off for blocking is switched back on after 24 hours (cooldowns still apply).
- Before the application window opens, one public request checks that an employer-board posting
  (Greenhouse/Lever/Ashby) still exists; a clear 404 offers to dismiss it. Doubt never blocks applying.
- Note jokes rotate through several ideas per job and reject worn-out phrases, so notes differ.
