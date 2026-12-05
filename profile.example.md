# Job Search Profile: [Your Name] (v1)

Copy this file to `profile.md` and replace every example. `profile.md` is in `.gitignore`. It is the single source of truth: every chat reads it, and it wins any conflict with notes, memory or other chats. Bump the version number on every change.

# HARD RULES
1. Always include a direct link and a bold source tag with every role.
2. Gate check before scoring: citizenship, clearance, licensing, sponsorship, start date, country, language, current enrollment.
3. Match applications on the requisition number, never the company name or title. One employer can have several open reqs, and a rejection names one req.
4. Say plainly when a job description could not be read in full. Never score on a title alone.
5. The sponsorship sentence usually sits at the very end of a posting: search the whole text for sponsor, visa, authoriz and citizen before writing "no sponsorship language".

# WORK AUTHORIZATION
- Status: [visa type and expiry date, if any; STEM extension possible: yes or no]
- Form answers: "Authorized to work in the US now?" [Yes]. "Will you now or in the future require sponsorship?" [Yes].

# TARGETS
- Titles: [Business Analyst, Data Analyst, Operations Analyst, Business Systems Analyst, ...]
- Level: entry level; skip postings asking for 3+ years.
- Locations: [anywhere in the US; relocation OK] · Home base: [city]
- Earliest and latest start: [now] to [month year]
- Pay floor: [$ per year]

# SCORING RUBRIC
Score fit from 0 to 100 on the full posting, then state the odds separately when they differ.
- 75+: strong match on the core duties and tools; apply today.
- 70 to 74: priority apply.
- 60 to 69: lead; apply if time allows.
- Below 60: skip.
- Never inflate a score for location, salary or a referral.
- **OPT runway tier** (optional): an employer with 0 H-1B filings is kept only when fit is 72+, the posting has no citizenship, clearance or no-sponsorship wording, the employer is enrolled in E-Verify, and the job is paid W-2, 20+ hours a week and related to your degree. At most 2 per run.

# CANDIDATE SNAPSHOT
- **Education:** [Degree exactly as on the diploma], [School], [Month Year]
- **Experience:** [Title, Employer, dates, one line on what you did]
- **Projects:** [Name: one line]

## Skill reality (never overstate)
- **Strong:** [Excel, requirements gathering, ...]
- **Working:** [SQL, Python, Tableau, ...]
- **Does not have:** [tools and skills that must never appear in your materials; also list them in config/rules.json "banned_strings"]

## Pinned wording
- [Degree name exactly as on the diploma]
- [Each job title exactly as held]
- [The one story you tell in interviews, with the real numbers]

# SOURCES
- Mail (Gmail connector), LinkedIn guest sweep (tools/sweeps/li_sweep.py), Built In (tools/sweeps/bi_sweep.py), employer boards (tools/joblayers.py scan), Handshake and other sign-in boards in the browser, [your state's job board], [companies you watch].

# REFERRAL COMPANIES
- [Company]: [who, and for which kinds of roles]

# APPLICATION TRACKER

### ACTIVE
- **[Company] ([legal or filing name]), [Title], req [ID], [City ST].** **APPLIED [Mon D]** via [system] ([confirmation mail subject], [date]). Fit [score]. H-1B: [n] LCAs. [Pay]. [link]
- Keep one line per application in this format: `tools/joblayers.py stuck` reads the APPLIED date, the "Fit" score and the H-1B count from it. Add **REJECTED [Mon D]** to the line when a rejection comes in, and MOVED FORWARD or INTERVIEW when a person moves it on.

### Rejected: 0
[Company req ID (date, days after applying)] · ...

### Dead on a gate (never re-surface, even on repost)
- [Company, title: the gate it failed]

### Scored and skipped
- [Company, title: score and reason]
