# Litterature Assistant

Retrieve your **existing personalized Scholar Inbox recommendations**, read their full
PDFs with your installed **Codex CLI or OpenCode CLI**, and write Markdown daily notes to:

`/path/to/your/vault/Scholar inbox`

The project lives at `~/litterature_assistant`. Notes go into the
`Scholar inbox` subfolder of `~/nextcloud/vault`. Only Markdown is written into that folder.
PDFs, page images, extracted figures, structured results and private session state stay
inside this project. There is no separate model API integration or API key to configure.
Both reading backends use your existing login and configured model; local CLI execution
does not imply that inference runs offline.

## Authentication: copy the login link from a Scholar Inbox email

**Complete this once before the first reading run.** Use a login link from one of the
Scholar Inbox emails received in Proton Mail. Merely opening Scholar Inbox in a browser
does not authenticate this command-line project.

1. Open **Terminal** on your Mac (Spotlight → type `Terminal` → Enter).
2. Run:

   ```sh
   ~/litterature_assistant/run.sh login --magic-link
   ```

3. Open **Proton Mail**, then open a recent **Scholar Inbox email** containing your
   personalized paper recommendations.
4. Find the email's link/button that opens your personalized Scholar Inbox digest or
   signs you into Scholar Inbox. **Right-click it and choose Copy Link / Copy Link Address.**
   Copy the link directly from the email, not a paper's arXiv/PDF link and not the address
   of the digest page after it opens in a browser. The expected login link looks like:

   ```text
   https://www.scholar-inbox.com/login?sha_key=…&date=…
   ```

   The important part is `sha_key=…`; the date parameter may vary or be absent.
5. Return to Terminal. At `Paste the Scholar Inbox login link (hidden):`, paste with
   **Command-V**, then press **Enter**. Nothing appears while you paste; this is intentional.
6. Wait for **Scholar Inbox login verified**. The session is now saved locally. If login
   cannot be verified, repeat with the login link from a more recent Scholar Inbox email.
7. Verify access and start the first reading run:

   ```sh
   ~/litterature_assistant/run.sh doctor --online
   ~/litterature_assistant/run.sh run
   ```

**Keep the complete login link private:** it grants access to your account. Paste it only
at the hidden Terminal prompt, never into chat, the README, research notes or a shell
command. The project stores authenticated cookies under its git-ignored `.secrets/`
folder; the pasted URL is not added to command arguments or shell history.

Daily runs reuse this saved session. You do **not** need to copy an email link every day.
If the session expires and automatic renewal fails, repeat the same `login --magic-link`
steps using a recent email, then rerun the pipeline. No daily Proton Mail access is needed.

### Account configuration and password-login limitation

Your username and recommendation count are in `config.toml`:

```toml
[scholar_inbox]
username = "you@example.com"
password = ""
password_env = "SCHOLAR_INBOX_PASSWORD"
recommendation_count = 5
```

A password is **not required for the email-link authentication method**. The config can
also hold your Scholar Inbox password (not your Proton Mail password), with an optional
`SCHOLAR_INBOX_PASSWORD` environment variable overriding the field. `config.toml` is
excluded from Git and installed with mode 600 permissions.

`./run.sh login` attempts password authentication. In the live setup test, Scholar Inbox
rejected this with a required browser security verification (Cloudflare Turnstile), rather
than reporting an incorrect password. **Use the email-link instructions above as the
normal setup method.** This project does not bypass browser verification.

## What a run does

1. Verify your Scholar Inbox session; use configured credentials if no valid session exists.
2. Ask `scholarinboxcli digest --date MM-DD-YYYY --json` for recent dates. Preserve service
   order and select its first five recommendations per date. No keyword filter, reranking, rating, preference change or mark-as-read action is
   performed during collection or analysis. Optional ratings happen only through review. Set the count to 0 to
   collect every returned paper. A first run looks back three days by default; subsequent
   runs catch up from the last successful collection date. Automatic collection skips
   Saturdays and Sundays, including saved-digest imports; use **Add from arXiv** for an
   intentional weekend addition. Weekend runs can still finish pending weekday readings.
3. Deduplicate identifiers. Read direct PDFs into memory from configured source hosts or Scholar
   Inbox's PDF cache; save a PDF only after an explicit library decision. Papers without downloadable full text stay pending. Attach a local
   PDF when needed. No attempt is made to bypass a publisher login or paywall.
4. Render **every physical PDF page**. Supply images and extracted text in three-page
   batches to the configured reading agent (`codex exec` or the OpenCode CLI), using
   sandboxed, tool-free execution and a structured output schema.
   Figures, vector graphics, equations and scanned pages are visible to the agent.
5. Assess thesis relevance and evidence quality separately from the full-page evidence.
   Use these assessments to choose brief, standard or deep analysis, then synthesize
   with page references and proportionate research suggestions. Preserve useful original
   figure/equation crops and unverified LaTeX where legible.
6. Create one `YYYY-MM-DD/` folder per daily digest. Write `Summary.md` and one
   `<Paper title>.md` directly inside it. Update them after each paper. Repeat runs replace
   only the sections between the assistant's HTML comment markers; your writing outside
   these sections is preserved. Never edit those marker lines.

The editable reading instructions are in [reading-protocol.md](reading-protocol.md).
Both Codex and OpenCode load its sections for previews, page reading, scoring, analysis
depth, synthesis, and discussions. Edit the prose while preserving the `##` section
headings and `{{placeholders}}`; keep research facts in `thesis-context.md` and writing
preferences in the protocol. The app first looks beside `config.toml`, then uses the
shipped default. Changes take effect on subsequent operations without a worker restart.
Existing notes stay as they are until you restart a paper's analysis or use `--reanalyze`;
changed instructions invalidate the reading cache for that rerun. The file is also
included in installed packages and Docker builds.

Thesis context is in `thesis-context.md`, initialized to **multimodal navigation models for
unstructured navigation**. It explicitly distinguishes that confirmed topic from inferred
reading priorities and unknown implementation details. Add sensor modalities, platform,
datasets, baselines, results and constraints to improve relevance. No other vault notes are
automatically read or uploaded. Use `--reanalyze` to reassess previous papers after changes.

## Daily folders and proportionate analysis

```text
Scholar inbox/
  2026-09-24/
    Summary.md
    FLINT - Fast Lightweight Inference for Traversability.md
    Talk2Escape - Conversational Grounding for Vision-and-Language Navigation.md
    ...
  2026-09-25/
    Summary.md
    <Paper title>.md
```

`Summary.md` contains each paper's linked title and a very short description explaining
its contribution and thesis relevance. Descriptions target 45-70 words for high relevance,
25-40 for medium, 10-20 for low, and 15-25 when relevance is unknown. All five papers stay
visible in Scholar Inbox's order; low relevance does not silently remove a paper.

Detailed notes follow a separate assessment of **interest to the thesis and strength of
the evidence**. Quality considers experimental design, baselines, controls, evaluation,
limitations and whether the central claims are supported, not institutional prestige.

| Relevance and evidence | Analysis depth | Narrative target |
| --- | --- | --- |
| High relevance, strong or mixed evidence | Deep: mechanisms, equations, ablations, transfer conditions and 2-3 experiments | 900-1400 words |
| High relevance with weak/uncertain evidence, or medium relevance with strong/mixed evidence | Standard: core method, key evidence, caveats and at most one experiment | 450-750 words |
| Low/unknown relevance, or medium relevance with weak/uncertain evidence | Brief: contribution, decisive caveat and why it has limited value | 120-250 words |

These word targets exclude metadata and source visuals. The quality judgment is provisional,
not independent validation. Every available paper still receives full-page reading; the
amount of subsequent reasoning and written detail changes. Suggested research avenues are
not mandatory when the connection is weak. Notes label both evidence quality and chosen depth.

Paper filenames preserve titles, replacing filesystem-unsafe characters (for example `:`
with ` - `). Very long titles are shortened to a safe filename length. Identical titles
receive a short disambiguating suffix; otherwise identifiers do not appear in filenames.
A repeated paper appears in each relevant day's folder, while its reading cache is shared.

Successful digest refreshes replace that day's automatic recommendations in service order;
explicit manual additions remain. Failed refreshes retain the previous membership. Only
papers belonging to a current daily reading are queued for analysis; unused reading caches
are retained for reuse.

Manual arXiv additions are also recorded individually under `data/manual-additions/`.
State loads, saves and note rendering merge these records so a run started before an
import cannot remove it, including when the browser runs in Docker and collection runs
on the Mac. Existing manual memberships are migrated on the next state save. Explicit
discard decisions still take precedence unless you explicitly re-add the paper.
Re-adding through arXiv (including linking it to a personal note) restores fresh metadata
and queues a new reading; it does not recover deleted PDFs or analyses. Restoration
decisions are saved under `data/restorations/` so stale runs cannot reinstate an older
discard. You can discard a restored paper again.

**Add from arXiv** keeps the paper in the selected digest only. Adding an existing
paper to another day moves its digest membership, preserving its reading, saved PDF,
favourites and library assignments. The selected day is recorded in
`data/manual-placements/` so refreshes and stale runs cannot recreate older duplicates.

Older versions collected weekend fallback recommendations and kept removed entries in the
processing ledger, so deleting their Obsidian folders only hid them until the next render.
Runs and renders now retire those automatic weekend entries and remove obsolete generated
notes. Original state, affected notes, filename mappings and weekend digest files are backed
up under `data/digest-backups/`. Personal text outside the assistant markers and unrelated
notes stay in place, as do shared PDFs and cached analyses. Explicit manual weekend additions
are preserved. For permanent removal of an individual paper across all dates, use **Discard
paper** in the reading room; deleting an active paper's Markdown file alone still allows
the renderer to rebuild it from its saved reading.

To migrate the original flat layout, run `./run.sh render --migrate`. Original note bytes
are backed up under `data/layout-backups/` before relocation, and personal text outside
managed blocks is retained. `./run.sh render` rebuilds notes without downloading or calling
Codex. Older completed readings automatically receive the new relevance/quality assessment
and proportional synthesis on the next run, reusing their cached full-page evidence.

## Files and commands

```text
config.toml                   Local account and pipeline settings; git-ignored
thesis-context.md             Your research context; git-ignored
.secrets/                     Private Scholar Inbox CLI session
data/state.json               Processing ledger and daily digest membership
data/discards/                Permanent discard decisions, independent of run snapshots
data/last-run.json            Latest run counts/errors
data/digests/                 Normalized daily recommendations
data/digest-backups/          State and notes retired by digest/calendar corrections
data/library/<id>/paper.pdf   PDFs explicitly saved after review
data/papers/<id>/paper.pdf    Legacy downloads or explicitly attached PDFs
data/papers/<id>/pages/       Extracted text and original page images
data/papers/<id>/reading/     Resumable page readings and synthesis
data/papers/<id>/visuals/     Selected source crops
```

```sh
./run.sh doctor                      # Local readiness; no model invocation
./run.sh doctor --online             # Also validate today's personalized digest
./run.sh run --collect-only          # Metadata/pending notes only; no Codex calls
./run.sh run --date 2026-09-24        # Date plus configured lookback
./run.sh run --reanalyze             # Reassess; unchanged caches are reused
./run.sh status
./run.sh render                      # Rebuild dated notes from cached results
./run.sh render --migrate            # Back up and migrate the old flat layout
./run.sh attach PAPER_KEY /absolute/path/paper.pdf
./run.sh run --digest-json /absolute/path/saved-digest.json
```

Images are linked using local `file:` URLs so the vault remains Markdown-only. They work
only on this Mac with these paths; clients that do not display external image embeds can
use the explicit crop/PDF links. This layout is not portable to Obsidian mobile unless
the assets are moved into/synced with the vault in a future configuration change.

The agent call cap defaults to 100 requests per run. At 12 pages each, five papers need
roughly 30 calls (four reading batches, one assessment and one synthesis per paper). Failed work remains
queued and successful page batches are cached. Set `max_papers_per_run` for a smaller pilot.
The page ceiling defaults to 150: longer papers are flagged, not silently truncated.
The newest day's recommendations are read first, followed by older catch-up work.
Before the slower PDF reading begins, Codex writes short **abstract-based previews**
for pending papers with abstracts (one model call per digest). These show provisional
thesis relevance, not assessed evidence quality. `Summary.md` and each paper note
label them clearly, and replace them with full-paper analyses as each reading finishes.
The analyzed/pending counts refer to full-paper readings; previews do not count as analyzed.
`--collect-only` still collects metadata without invoking Codex or generating previews.
The program never claims that an abstract-only entry is a full-paper reading.

Each full-paper assessment has two independent **1–5 scores**, with every integer
available:

| Score | Thesis relevance: topic and experimental conditions | Exploration: adjacent research opportunities |
| --- | --- | --- |
| 1 | No meaningful overlap | No credible connected opportunity |
| 2 | Tangential topic or largely mismatched conditions | Plausible connection, incremental ideas and limited evidence |
| 3 | Related topic, substantial adaptation needed | Useful connection with solid experiments or a supported new idea |
| 4 | Strong topic match, limited experimental mismatch | Clear opportunity with strong experiments or major supported novelty |
| 5 | Direct topic match and closely matching conditions | Exceptional opportunity with robust results or a substantiated transformative advance |

Topic fit and experimental conditions (environment, platform, sensors, real-world
versus simulation setting, and constraints) drive relevance. Exploration rewards
strong experimental results **or** major scientific novelty in connected topics;
it is independent of direct thesis fit. A high exploration score can earn a deeper
analysis even when relevance is low. Evidence quality remains a separate assessment.
Insufficient information displays as **Not assessed**, never as a low score.
Abstract previews provide provisional relevance and leave exploration unassessed
until full-paper reading. Both scales and 1–5 keywords appear in the digest and
paper note, with keywords immediately below the title, and in the reading sidebar.

Older high/medium/low relevance labels display as 5/3/1 with an explicit legacy
label. Existing readings are retained until the next analysis run reassesses both
scales and adds keywords; cached page evidence is reused. `render` alone does not
invent new assessments or keywords.

Exit codes: 0 = successful run (or requested collection-only pass), 1 = setup/fatal error,
2 = pending papers, collection failures, or incomplete readiness. No raw HTTP responses,
passwords, magic links or private Codex logs are copied into notes.

### Reading agent backend: Codex or OpenCode

`config.toml` selects the analysis engine:

```toml
[agent]
backend = "codex"                  # or "opencode"
executable = "/opt/homebrew/bin/codex"
# OpenCode backend instead:
# backend = "opencode"
# executable = "/path/to/opencode"
# model = "mistral/zai-glm-5-3"       # provider/model, optional #variant
```

- **codex** calls `codex exec` with a read-only sandbox, no web search and a
  schema-enforced JSON answer, using the CLI's own login and configured model.
- **opencode** calls your installed, authenticated OpenCode CLI (2.0.27+) through its
  local HTTP API: it creates a short-lived session pinned to this repository, using the
  no-tools reader agent defined in `.opencode/agents/reader.md` (all tool permissions
  denied, mirroring the Codex read-only sandbox), attaches the page images, polls for
  the validated JSON answer, and deletes the session. The repository's `opencode.jsonc`
  routes `mistral/zai-glm-5-3` through the OpenAI-compatible package with image input
  enabled and the `store` field omitted (verified against Mistral's API 2026-10-12);
  without that override the model is registered as text-only and page images are
  dropped. A one-time `opencode service restart` activates the configured model after
  an OpenCode upgrade.
- Switching `backend` or `model` changes the reading fingerprint, so queued papers are
  read with the new settings; completed papers keep their cached results until
  `--reanalyze`. `scripts/smoke_agent.py` verifies whichever backend is configured.

## Daily execution

The intended schedule is 08:00 Europe/Paris, via a Codex task automation that runs:

```sh
~/litterature_assistant/run.sh run
```

The automation depends on this Mac and Codex being available. Missed days are collected
when it next runs. Check the task's automation item for its actual activation state.
Authentication must be completed before the first live digest can be produced.

## Development and verification

```sh
uv venv --python python3 .venv
uv pip install --python .venv/bin/python -r requirements.lock
.venv/bin/python scripts/fetch_katex.py
.venv/bin/python -m pytest -q
.venv/bin/python scripts/smoke_agent.py
```

KaTeX browser assets are downloaded dependencies and are excluded from Git.
Run `python3 scripts/fetch_katex.py` after cloning and before running the reader,
tests, or building a Python wheel. The script verifies the pinned archive checksum
and restores JavaScript, CSS, fonts, and the license. Docker runs this step during
its build; reading equations still uses local assets without a CDN.

The smoke test makes one real reading-agent call (Codex or OpenCode, per the configured
backend) on a clearly synthetic page, consumes some of your normal model allowance, and
does not touch Scholar Inbox or write to the vault.
Unit/integration tests use temporary PDFs, synthetic digests and a fake agent. Live
account behavior cannot be verified until credentials or a login link are provided.

The community CLI is pinned to 0.1.3. We inspected its implementation and the current
Scholar Inbox frontend; these are internal endpoints, so future site changes may require
adapter updates. Password authentication extends the CLI's own client/cookie storage;
digest retrieval uses the CLI executable itself.

References: [Scholar Inbox CLI](https://pypi.org/project/scholarinboxcli/),
[Scholar Inbox sign-in](https://www.scholar-inbox.com/login),
[Codex non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode),
[PyMuPDF pages](https://pymupdf.readthedocs.io/en/latest/page.html).

## Browser reading room and review

### Docker Desktop reader

The repository-root `Dockerfile` builds `scholar-reader:local`. The accompanying
`compose.yaml` reads host paths from a private `.env` file. Copy `.env.example` to
`.env`, then set `SCHOLAR_PROJECT_DIR` to this repository’s absolute path and
`SCHOLAR_VAULT_DIR` to the exact absolute `vault_dir` in your private `config.toml`.
The same paths are mounted inside Docker so existing reading caches remain valid.
These folders stay on the Mac; credentials and reading data are excluded from the image.
Review actions and favourites update those same local folders.

From the canonical repository, build and start the reader:

```sh
cd ~/litterature_assistant
docker compose up -d --build
```

In Docker Desktop, open **Containers** and find **scholar-reader**.
Bookmark **http://127.0.0.1:8767** (use this exact address for the origin checks).
Click **Stop** when finished. Starting it again reuses the same data and port.
The published port is accessible only from this Mac. No automatic restart is configured.

This container supports browsing and review. Day-wide AI analysis still needs the Mac's
authenticated reading-agent CLI (Codex or OpenCode); the configured macOS executable is
unavailable inside the Linux container. Per-paper Codex chat uses a Mac worker: double-click
**Analysis Worker.command** (or run `./run.sh analysis-worker`) and leave it running while
using the Docker reader. It reads requests from the existing shared data directory;
no extra network port or credentials in Docker are needed. The native Mac reader starts
its own worker on the first paper-chat request if no worker is already running.
To rebuild after code changes, run `docker compose up -d --build` from this repository.
The build context is this repository, and its bind mount supplies local configuration
and paper data. The Obsidian notes folder is the only additional host mount.
The historical ChatGPT workspace is not used for builds or runtime data.

Start the local app (or double-click `Reading Room.command`):

```sh
./run.sh browse
# Choose a port, or leave the browser closed:
./run.sh browse --port 8766 --no-open
```

Keep the terminal running while using the app. It listens only on `127.0.0.1`.
Each date tab opens its `Summary.md`; click a title or the paper list to open the
corresponding detailed Markdown note, including personal annotations and local figures.
Notes refresh automatically while analysis runs.

On a paper's detailed reading, **Write my analysis in Obsidian** prepares a **My analysis**
section above the generated description in that same `.md` file, then opens it using
the [standard Obsidian URI](https://help.obsidian.md/Extending+Obsidian/Obsidian+URI).
The section includes Interpretation, Questions, and Research connections. Repeated clicks
reuse it, and existing personal text is preserved. If the browser does not launch Obsidian,
click **Open prepared note**. Obsidian must have the containing vault registered.

**Discuss this paper with Codex** opens a chat beside the generated analysis (below it
on narrow screens). Write a question and choose **Send message**. Codex consults the paper's
source pages and recent conversation to answer, without rewriting the digest or changing
relevance, exploration, or evidence-quality scores. Responses support Markdown and `$...$` math.

Choose **Add to analysis** on a saved reply to append it to the currently open paper's
Markdown file as a labeled **Codex discussion addition**, outside the generated section.
This does not change scores, does not duplicate a reply already added to that note, and
survives later analysis restarts. Your **My analysis** section remains yours to edit.

The separate **Analyze paper** button starts the first analysis. It becomes **Retry analysis**
after a failed attempt, or **Restart analysis** when a result already exists. Each request
rereads only this paper from scratch, reassesses relevance, exploration, and evidence quality,
and replaces its generated digest across its reading days. Conversation prompts do not steer
these fresh scores. The previous digest, scores, and figures remain available while the new
reading runs; failed readings retain them. Notes are validated before publication, with
rollback if a write fails. Personal text and saved discussion additions are preserved.
Both discussion and paper analysis use the Mac's authenticated Codex CLI, even when the daily
reading backend is OpenCode.

Prompts and answers persist in `data/papers/<key>/analysis-chat.json`, shared across the
paper's reading days; drafts are saved in the browser. The most recent 12 messages (up to
12,000 characters each) guide follow-ups. Personal Obsidian text is not automatically sent
as a prompt. Failed requests show an error beside the corresponding action;
an interrupted worker can be restarted and the request retried. Discarding a paper removes
its chat along with its other derived data, while preserving personal Markdown text.

New paper downloads are processed in memory, with the existing full-page analysis.
The application does not write a PDF to disk until you request **Save PDF + keep summary**.
Page images, extracted text, reading caches and selected figures are stored for review
and resumable analysis. This is not a guarantee about operating-system swap or the
existing Codex CLI's internal processing. PDFs already downloaded by previous versions
or explicitly attached remain available; the upgrade does not delete existing work.

- **Save PDF + keep summary** saves to `library_dir` (default `data/library/<key>/paper.pdf`).
  The Markdown summary and figures remain in the daily reading. This is a local library,
  independent of Scholar Inbox bookmarks and collections.
- **Keep summary only** records your decision without downloading a PDF.
- **Discard paper** removes generated paper notes across all days, the local library PDF,
  legacy project PDF, page images, extracted text, figures, reading caches, and structured
  analysis. Your text outside the generated Markdown markers is preserved. A minimal
  identifier tombstone (plus lookup metadata while requested feedback is pending) prevents later digests or `--reanalyze` from recreating the paper. Discard decisions are also saved separately in `data/discards/`, so an older running process cannot undo them by saving stale reading state. Existing discards are migrated on the next state save.
  Decisions apply to a paper across every day where it appears.

An analysis holds the project's existing run lock. Browsing continues, while review
mutations wait for you to retry after analysis finishes. This also prevents conflicts
with scheduled daily runs. The app displays incomplete analysis and failed feedback.

### Optional Scholar Inbox feedback

The review checkbox explicitly enables feedback for that action: saving/keeping sends
interest (`1`); discarding sends disinterest (`-1`). No feedback is sent automatically by
collection, analysis, or viewing. Failed feedback does not undo your local decision;
use **Retry feedback**, including after discarding a paper.

The current Scholar Inbox frontend uses `POST /api/make_rating/` with JSON
`{"rating": 1, "id": "<Scholar Inbox paper_id>"}` (verified 2026-10-06). The pinned
community CLI 0.1.3 has no rating command, so the adapter reuses its authenticated cookie
client. This is an internal website endpoint and may change. arXiv identifiers are never
sent as Scholar Inbox paper IDs. For older digests, the adapter looks up the original daily digest. For manual additions
or missing matches it uses the current search endpoint. Both paths require one exact
arXiv-ID match before rating. A missing or ambiguous match is reported
without sending a rating; no title-based guessing is used.
The implementation is tested with simulated responses; no real account ratings are
sent during development verification.

### Add arXiv papers to any day

Click **Add from arXiv**, paste an HTTPS abstract/PDF link or an arXiv identifier, choose
a date, and optionally start analysis immediately. Metadata comes from arXiv's Atom API.
Manual additions are appended to that day's reading and survive digest refreshes; adding
the same identifier twice does not duplicate it. Explicit arXiv revisions remain separate,
as in the existing pipeline. A discarded identifier is not silently restored.

The same workflow is available from the terminal:

```sh
./run.sh add-arxiv https://arxiv.org/abs/2504.08385 --date 2026-10-06 --analyze
./run.sh analyze --date 2026-10-06
```

`analyze` processes the selected saved day without contacting Scholar Inbox to collect
a digest, so manual papers can be read independently of a Scholar Inbox session.

The browser uses local static assets and sanitized Markdown. It serves only known paper
assets, blocks raw HTML and remote Markdown images, validates request origin and a session
token for mutations, and does not expose private configuration or arbitrary local files.

### Equations in Markdown

The web reader typesets LaTeX in `$...$` for inline math and `$$...$$` for
display equations, including equations in personal notes and annotations:

```markdown
The policy is $\pi_\theta(a_t \mid s_t)$.

$$
Q(s,a) = r(s,a) + \gamma \max_{a'} Q(s',a')
$$
```

Code spans, fenced code blocks and escaped dollars (`\$`) remain literal.
Malformed or unsupported equations stay visible as their original LaTeX.
Markdown files are unchanged. The app bundles KaTeX 0.19.0 and its fonts locally;
viewing math makes no requests to an external renderer or CDN.

### Favourites

The search bar at the top finds paper and personal-note titles across every
reading day. Type part of a title to see matches, then open a result or one of its
dated readings. Matching ignores case, accents and punctuation. Use the arrow
keys and Enter to open a result, or Escape to close the results.

Use the hollow yellow star beside a daily paper or personal note to add it to
**Favourites**. Its star fills yellow; click it again to remove it. The Favourites
button opens a searchable collection across all dates, with links back to the
original readings and personal notes. Stars also appear in daily summaries and
individual readings.

Favourites are saved locally in `data/favourites.json` and survive browser or app
restarts. The same paper shares one star across dates and linked personal notes.
You can star a personal note before linking a paper; linking then carries that
favourite over to the paper. Starring is available during analysis and does not
download PDFs or send Scholar Inbox feedback. Discarding a paper removes its
favourite. If a source note or digest is removed, the favourite remains listed
with its paper link when available.

### Libraries / paper categories

Use **+ New** under **Libraries** in the left sidebar to create a category.
The **Unclassified** tab below the libraries lists all active digest papers that belong
to no library, once per paper with links to each reading day. Use **Add to library** on
a card to classify it; it leaves this view as soon as a library is assigned. Saved PDFs
and favourites alone do not count as a category. Discarded papers and standalone notes
are excluded.
Open a paper summary and choose **Add to library**, select one or more categories,
then **Save libraries**. Uncheck a category to remove that label. Click a library
in the sidebar to expand it, then **View library** to browse and search its papers across all reading days.
Choose **+ Sublibrary** inside an expanded library to create a nested category,
or select a parent in the **+ New** dialog. Drag a paper title (or a paper card
in the library view) onto another library's heading to move it there, including
from a parent to a sublibrary and back. The **↗** button beside a title offers
the same move with a destination picker. Moving removes only the source
membership; assignments to other libraries are preserved.
Personal notes can also belong to libraries, and linked notes share their paper's
memberships. Categorizing a paper does not download a PDF or send feedback.

Categories and memberships persist in `data/libraries.json`. The app maintains
`Libraries.md` at the top of the configured Obsidian folder (`Scholar inbox`),
with a `##` heading for each top-level category, nested headings for sublibraries,
and relative Markdown links to its paper
notes. Empty categories remain visible. The app refreshes this index when
memberships change, notes are generated, or libraries are refreshed; missing
notes are marked unavailable and discarded papers are removed from categories.
Text outside the generated section of `Libraries.md` is preserved. Manage
categories in the app: edits inside that generated section are replaced on sync.

### Independent Markdown notes

Place your own `.md` files directly in a `YYYY-MM-DD` review folder. The browser finds
them on refresh (or its next automatic refresh), adds an **Independent notes** section
to `Summary.md`, and lists them alongside the day's papers. A day with only personal
notes gets a tab too, including weekends; this does not resume automatic weekend
Scholar Inbox collection. Titles use the first level-one heading or the filename.
Digest excerpts come from your text, without a model call.

Open a personal note and choose **Link arXiv paper**. Paste an abstract/PDF URL or an
arXiv identifier. Linking fetches bibliographic metadata and adds the citation to the
daily summary. **Also save the PDF to my library** is off by default. Alternatively,
use **Save PDF to library** later; an existing local PDF is reused. If a download fails,
the link remains saved and you can retry. A single existing arXiv link in your note is
suggested in the form but is not fetched or linked automatically.

Your original note is never rewritten, replaced by an AI summary, queued for analysis,
or rated on Scholar Inbox by these actions. Associations are stored separately in
`data/personal-note-links.json`, keyed by day and filename. After renaming or moving a
note, relink it if needed; saved PDFs remain in the library. Discarding a shared paper
removes its association and PDF but preserves the independent Markdown note.

Discovery excludes `Summary.md`, assistant-generated notes, hidden files, nested
folders and symlinks. The independent-notes section has its own managed markers in
`Summary.md`; your text outside those markers is preserved.
