# tools/joblayers.py

One file, Python standard library only, nothing to install. Run every command from the repo root with `python3 -I tools/joblayers.py ...`. Its flags are regex hints: a person (or the chat) still reads the posting and decides.

Personal rules come from `config/rules.json` (copy `config/rules.example.json`). Without it, the defaults target entry-level US analyst roles and assume you need visa sponsorship.

## RUN

1. **Employer board sweep** (start it in the background at the beginning of the run):
   `python3 -I tools/joblayers.py scan -H 24` on weekdays, `-H 48` on weekends.
   - About 8 to 10 minutes. Reads about 17,000 company boards on Greenhouse, Lever, Ashby, Workday and SmartRecruiters, keeps US postings with target titles posted in the window, and drops senior titles, internships, future-year cohorts and the employers in the skip list.
   - For each new hit it reads the full posting, flags years, "no sponsorship" text, citizenship or clearance, campus or start-date text and pay, and looks up h1bdata.info (unless `needs_sponsorship` is false).
   - An employer with 0 H-1B filings and a clean posting is listed under "OPT runway candidates", not skipped. Check E-Verify before treating it as one (docs/RUN.md).
   - Writes `runs/board_scans/<date>_<time>.md` and remembers what it showed (`tools/data/board_seen.tsv`), so each run lists only new postings. Empty or failing boards are rechecked weekly (`-F` reads them now).
   - **Check the "Boards read" line.** Workday sometimes rate-limits (HTTP 429). Reread only those boards, slowly: `python3 -I tools/joblayers.py scan -H 30 -A workday -R -W 3`. After a 429, wait an hour or more.
   - Test on a few boards first: `-L 200` reads at most 200 boards; `-O <regex>` tests one company.
2. **Before listing priorities:** `python3 -I tools/joblayers.py live -f runs/<this run>.md` prints OPEN, CLOSED or UNKNOWN for every link and a `DUPLICATE?` line when a req ID, LinkedIn ID or employer already appears in profile.md, resume/outcomes.csv or resume/builds/.
3. **Carried-forward check:** `live -f runs/<previous run>.md`; `live -a` checks every link in profile.md ACTIVE.

## RESUME

- `python3 -I tools/joblayers.py live <posting url>`: still open? Already applied to or built?
- `python3 -I tools/joblayers.py jd <url> -o resume/builds/<Company>_<ReqID>/jd_source.md`: the full posting text from the employer's own system (Workday, Greenhouse, Lever, Ashby, SmartRecruiters, any page with JobPosting data, or LinkedIn's public page), with flags. Prefer the employer's URL: a LinkedIn copy can be cut short.
- `python3 -I tools/joblayers.py h1b "<employer name>"`: LCA count, filing names, analyst titles and latest year (cached 30 days). Still check parent and subsidiary names by hand.
- `python3 -I tools/joblayers.py export resume/builds/<Company>_<ReqID> -c "<Company>" -r "<Role>"`: run it after the last check passes. It copies `resume.pdf`, and `cover_letter.pdf` if there is one, into the folder set by `resume_export` in config/rules.json (default `~/Desktop/JOBS/<Company> <Role>/`) under your own file names, then compares each copy with the original byte for byte. If a different file with the same name is already there, it is left alone unless you add `-R` (replace), which keeps the old one as "(previous)". `-t` sets another folder for one export; `-q` fills `{req}` if your pattern uses it. The chat still sends the PDF in chat too.

## MAKE CHANGES (and anything you will send)

- `python3 -I tools/joblayers.py lint <file>` (add `-p` for public pages), or `lint <live url>`.
- FAIL: em dashes, double hyphens, your `banned_strings`, your `fail_patterns`, a years-of-experience count (if enabled), OPT or EAD dates on a public page, invisible characters and look-alike letters.
- WARN: en dashes, odd spaces, visa words on a public page, AI-writing tells.
- Exit code 1 on any FAIL.
- `clean <file> [-w]` reports, or with `-w` removes, invisible characters and odd spaces in .md, .txt, .html and .docx files (a .bak copy is kept).

## RERUN (applications that went quiet)

`python3 -I tools/joblayers.py stuck` lists applications applied 21+ days ago with fit 70+, no REJECTED, REQ CANCELLED or FULLY CLOSED tag, and not closed in `handoff/rerun/ledger.csv`. The process around it is in [docs/RERUN.md](../docs/RERUN.md), including the profile.md line format it reads.

- **Where it reads:** every entry in profile.md `### ACTIVE`, plus rows marked `applied` in `resume/outcomes.csv` that ACTIVE does not list. When an entry has no fit score, the outcomes.csv score for the same req or title is used.
- **Rank:** fit, plus 3 if 21 to 45 days old (plus 1 up to 75, minus 2 older), plus 5 for an open posting (minus 4 closed), plus 4 for a known contact, plus 3 / 1 / minus 1 / minus 3 for strong / medium / thin / weak sponsorship (only when `needs_sponsorship` is true), plus 2 when a person already moved it forward.
- **Flags:**
  - `-l` checks every posting link now (the same check as `live`).
  - `-w` adds new candidates to the ledger; with `-l` it also records posting status and date.
  - `-u` lists old applications with no fit score.
  - `-o` rebuilds `handoff/rerun/worklist.md` in four groups: portal check, ready for a follow-up, waiting, closed.
  - `-d` and `-m` change the 21-day and fit-70 limits.
- **Coming up:** fit 70+ applications 14 to 20 days old, with the date each one qualifies.
- It reads only local files and the posting links. Mail, portals and contacts are the RERUN chat's job.

## Known limits

- h1bdata.info refuses Python's own TLS connection, so lookups use the system `curl`. Name matches are loose: read the filing names.
- A location with no country (for example "Remote") is kept and marked "location unclear".
- Sign-in boards (Handshake and similar) report UNKNOWN in `live` and `jd`: read them in the browser.
- Greenhouse boards that answer 404 are skipped for a week; a few hundred registry boards are dead.

## Files

- `tools/joblayers.py`: the tool. `tools/boards/`: registry snapshot (CC BY 4.0, see `tools/boards/ATTRIBUTION.md`). `tools/data/`: seen list, board state and H-1B cache (safe to delete; rebuilt on the next run). `runs/board_scans/`: one report per scan.
