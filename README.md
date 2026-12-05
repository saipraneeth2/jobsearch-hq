# jobsearch-hq

A job-search workspace for Claude Code. You keep your own profile and rules in plain files, and Claude runs a daily search for you: it reads your mail, sweeps job boards, reads every posting in full, checks sponsorship history, scores each role against your real skills and writes a short report with direct links.

Visa sponsorship checks are built in. Turn them off with one setting if you don't need them.

**Your data stays on your machine.** `profile.md`, `CLAUDE.md`, `config/rules.json`, `runs/`, `resume/`, `handoff/` and `data/` are all in `.gitignore`. Only the tools and templates are in this repo.

## What a run does

You say "start the run" in a Claude Code chat opened in this folder. The chat follows [docs/RUN.md](docs/RUN.md):

1. Reads your profile, the last report and what your other job chats did since.
2. Starts the employer board scan: about 17,000 company boards on Greenhouse, Lever, Ashby, Workday and SmartRecruiters.
3. Checks mail for confirmations and rejections (with a Gmail connector).
4. Sweeps LinkedIn's public job pages, Built In and any sign-in boards you use in the browser.
5. Gates every candidate: years, start date, citizenship or clearance, "no sponsorship" text, freshness by the employer's own posted date, and H-1B filing history on h1bdata.info.
6. Scores fit against your "Skill reality" and dedupes by requisition ID against what you already applied to.
7. Writes `runs/<date>.md` and gives you a short report: priority applies, leads, what was skipped and why, sources checked.

Nothing is ever sent, submitted or posted without your explicit "yes" in chat.

## Requirements

- macOS or Linux with Python 3.9+ and `curl` (no packages to install).
- [Claude Code](https://claude.com/claude-code) (desktop app or CLI). Optional: a Gmail connector for the mail step, and the built-in browser or Claude in Chrome for sign-in boards.

## Setup

```bash
git clone https://github.com/<you>/jobsearch-hq.git
```

```bash
cd jobsearch-hq
```

```bash
cp CLAUDE.example.md CLAUDE.md && cp profile.example.md profile.md && cp config/rules.example.json config/rules.json
```

Then:

1. Fill in `CLAUDE.md` (who you are, your rules) and `profile.md` (targets, scoring rubric, skill reality, pinned wording). Be honest in "Skill reality": the chats never claim a skill that isn't listed there.
2. Edit `config/rules.json`: set `needs_sponsorship`, your banned strings and wording rules, your LinkedIn searches (keywords and location geoId), and `resume_export` (the folder and file names for finished resumes).
3. Test the board scan on a small slice:

```bash
python3 -I tools/joblayers.py scan -H 48 -L 200
```

4. Open Claude Code in this folder and say "start the run".

## The chats

You can run everything in one chat, but it works best as three, each opened in this folder, plus an optional fourth:

- **RUN:** the daily search. Reads everything, changes only `runs/`, `handoff/` and facts in `profile.md`.
- **RESUME:** builds a tailored resume, cover letter and form answers for one posting in `resume/builds/<Company>_<ReqID>/`, using only facts from `profile.md`. When the PDF passes its checks, the chat saves a copy to a folder named for the job (by default `~/Desktop/JOBS/<Company> <Role>/`), so you don't have to save it from the chat yourself.
- **MAKE CHANGES:** applies the changes RUN queues in `handoff/changes_queue.md` (profile, LinkedIn text, portfolio), only after you say "apply changes".
- **RERUN** (optional): follows up on applications that went quiet. It lists the ones 21+ days old with a good fit score and no reply, checks mail and the posting links, asks you what each status portal shows, finds a recruiter contact and records where it came from, then drafts a short follow-up for each one still under review. Each email goes out only after your yes. Playbook: [docs/RERUN.md](docs/RERUN.md).

`python3 -I tools/recent_chats.py -H 24` lets each chat see what the others did.

## Tools

| Command | What it does |
| :- | :- |
| `tools/joblayers.py scan` | Employer board sweep with full posting reads and flags |
| `tools/joblayers.py live` | Is a posting still open? Already applied to this req? |
| `tools/joblayers.py jd` | Full posting text from the employer's own system |
| `tools/joblayers.py h1b` | H-1B LCA filings for an employer (h1bdata.info) |
| `tools/joblayers.py lint` | Checks your materials against your rules before you send them |
| `tools/joblayers.py clean` | Removes invisible characters from .md, .txt, .html and .docx |
| `tools/joblayers.py export` | Saves a finished resume and cover letter into a folder named for the job |
| `tools/joblayers.py stuck` | Ranks applications that went quiet and keeps the follow-up ledger and worklist |
| `tools/sweeps/li_sweep.py` | LinkedIn public search sweep with full posting reads |
| `tools/sweeps/bi_sweep.py` | Built In sweep |
| `tools/recent_chats.py` | Recent activity from your other job chats |

Details: [tools/LAYERS.md](tools/LAYERS.md).

## Be a good citizen

- The sweeps read public pages slowly (about one request a second) and back off on HTTP 429. Keep it that way, and respect each site's terms.
- H-1B filing history is a signal, not a promise, and nothing here is legal or immigration advice.
- Always read the full posting yourself before you apply.

## Credits

- Employer board registry: the career-ops contributors, CC BY 4.0, https://github.com/career-ops-hq/career-ops (see [tools/boards/ATTRIBUTION.md](tools/boards/ATTRIBUTION.md)).
- AI-writing tell patterns in `lint`: adapted from [blader/humanizer](https://github.com/blader/humanizer) (MIT).
- The invisible-character check follows the idea of "Layer A" in guillaumemeyer/watermarks-remover; the code is original.

## License

Code: MIT (see [LICENSE](LICENSE)). The board registry in `tools/boards/` keeps its own CC BY 4.0 license.
