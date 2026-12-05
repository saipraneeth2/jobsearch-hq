#!/usr/bin/env python3
"""jobsearch-hq command line tools. Python standard library only; run with python3 -I.

  scan   Sweep employer job boards (Greenhouse, Lever, Ashby, Workday, SmartRecruiters) for new
         postings in the US that match your target titles. Reads each new hit's full posting, flags
         years, sponsorship, citizenship, campus or start-date text and pay, and (optionally) looks up
         H-1B filings. Writes runs/board_scans/<date>_<time>.md.                         (RUN)
  live   Is a posting still open? Was this req or employer already applied to or built?  (RUN, RESUME)
  jd     Fetch the full posting text from the employer's own system or LinkedIn.        (RESUME)
  h1b    H-1B LCA filings on h1bdata.info, cached 30 days.                               (all)
  lint   Rule checks (dashes, banned strings, your own wording rules, hidden characters,
         AI-writing tells) on any file, .docx or live page.                              (MAKE CHANGES)
  clean  Remove invisible characters and odd spaces from .md, .txt, .html and .docx files.
  export Save a finished resume (and cover letter) into a folder named for the job, at a place you
         set in config/rules.json, so you never need the chat app's save dialog.        (RESUME)
  stuck  Applications 21+ days old, fit 70+, no rejection and no reply: a ranked list, a ledger
         and a worklist for polite follow-ups (handoff/rerun/; playbook docs/RERUN.md).  (RERUN)

Personal rules live in config/rules.json (copy config/rules.example.json). Nothing personal is in this file.
Board registry: tools/boards/ ("Employer registry by the career-ops contributors, CC BY 4.0,
https://github.com/career-ops-hq/career-ops"; see tools/boards/ATTRIBUTION.md).
Usage: python3 -I tools/joblayers.py <command> -h
"""
import argparse, ast, filecmp, html, json, math, os, re, shutil, subprocess, sys, threading, time, urllib.error, urllib.parse, urllib.request, zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS = os.path.join(ROOT, "tools")
BOARDS = os.path.join(TOOLS, "boards")
DATA = os.path.join(TOOLS, "data")
SCANS = os.path.join(ROOT, "runs", "board_scans")
PROFILE = os.path.join(ROOT, "profile.md")
OUTCOMES = os.path.join(ROOT, "resume", "outcomes.csv")
BUILDS = os.path.join(ROOT, "resume", "builds")
CONFIG = os.path.join(ROOT, "config", "rules.json")
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
NOW = datetime.now(timezone.utc)
LOCK = threading.Lock()


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def _load_rules():
    """config/rules.json: your personal rules (see config/rules.example.json). Missing file = defaults."""
    try:
        with open(CONFIG) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except Exception as e:
        log("config/rules.json could not be read (%s); using defaults" % e)
        return {}


RULES = _load_rules()
NEEDS_SPONSOR = bool(RULES.get("needs_sponsorship", True))


# ----------------------------------------------------------------------------- HTTP

def http(url, data=None, headers=None, timeout=25, tries=3, accept="application/json, text/html;q=0.9, */*;q=0.8"):
    """Returns (status, bytes). status 0 means a network error. Retries 429 and 5xx with backoff."""
    h = {"User-Agent": UA, "Accept": accept}
    body = None
    if data is not None:
        body = json.dumps(data).encode() if isinstance(data, (dict, list)) else data
        h["Content-Type"] = "application/json"
    if headers:
        h.update(headers)
    delay = 3
    for i in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code in (429, 500, 502, 503, 504) and i < tries - 1:
                ra = e.headers.get("Retry-After") if e.headers else None
                time.sleep(min(int(ra), 30) if ra and ra.isdigit() else delay)
                delay *= 2
                continue
            try:
                b = e.read()
            except Exception:
                b = b""
            return e.code, b
        except Exception as e:
            if i < tries - 1:
                time.sleep(delay)
                delay *= 2
                continue
            return 0, str(e).encode()
    return 0, b""


def curl(url, timeout=60):
    """GET through the system curl (h1bdata.info resets Python's own TLS handshake)."""
    try:
        r = subprocess.run(["curl", "-s", "-L", "-m", str(timeout), "-A", UA, "-w", "\n%{http_code}", url], capture_output=True, timeout=timeout + 10)
        body, _, code = r.stdout.rpartition(b"\n")
        return int(code or 0), body
    except Exception as e:
        return 0, str(e).encode()


def jget(url, data=None, **kw):
    s, b = http(url, data=data, **kw)
    if s != 200:
        return s, None
    try:
        return s, json.loads(b.decode("utf-8", "replace"))
    except Exception:
        return -1, None


# ----------------------------------------------------------------------------- text helpers

def html_text(s):
    if not s:
        return ""
    s = html.unescape(s) if "&lt;" in s else s
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?s)<!--.*?-->", " ", s)
    s = re.sub(r"(?i)<br\s*/?>|</(p|li|div|h[1-6]|tr|ul|ol)>", "\n", s)
    s = re.sub(r"(?i)<li[^>]*>", "\n- ", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s)
    return s.strip()


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def parse_iso(s):
    if not s:
        return None
    if isinstance(s, (int, float)):
        return datetime.fromtimestamp(s / 1000 if s > 1e11 else s, timezone.utc)
    s = str(s).strip().replace("Z", "+00:00")
    s = re.sub(r"\.(\d+)", lambda m: "." + (m.group(1) + "000000")[:6], s)
    for cand in (s, s[:10]):
        try:
            d = datetime.fromisoformat(cand)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def wd_age_days(s):
    s = (s or "").lower()
    if "today" in s:
        return 0
    if "yesterday" in s:
        return 1
    m = re.search(r"(\d+)(\+?)\s*days?\s+ago", s)
    if m:
        return int(m.group(1)) + (1 if m.group(2) else 0)
    return None


# ----------------------------------------------------------------------------- filters
# Defaults target entry-level US analyst roles and skip banks, healthcare providers, staffing and defense.
# Override any of the three in config/rules.json ("title_include", "title_exclude", "company_exclude").

TITLE_IN = re.compile(
    r"\banalyst\b|\bbusiness systems\b|\bproject controls?\b|\bassociate consultant\b|\banalytics (associate|specialist)\b"
    r"|\b(business|strategy|data|revenue|finance|financial|supply chain|procurement|pricing|planning|reporting"
    r"|implementation)\s+(associate|specialist|coordinator|consultant)\b|\bbusiness operations associate\b", re.I)
TITLE_OUT = re.compile(
    r"\b(senior|sr|lead|leader|principal|staff|manager|mgr|director|head|vp|svp|evp|vice president|chief|president|ii|iii|iv"
    r"|intern|interns|internship|co-?op|apprentice|apprenticeship|summer|fellow|fellowship|engineer|engineering|developer"
    r"|scientist|architect|nurse|rn|lpn|clinical|physician|therapist|pharmacist|pharmacy|counsel|attorney|paralegal|recruiter"
    r"|teacher|professor|postdoc|quant|quantitative|cyber|security|clearance|cleared|part[- ]time|temporary|temp|seasonal"
    r"|per diem|2027|2028|bilingual|french|spanish|german|japanese|mandarin|korean|portuguese|bcba|bcaba|rbt|behaviou?r(al)? analyst"
    r"|behaviou?r technician|protection planning|insurance (agent|sales|producer)|financial (advisor|representative)|life insurance"
    r"|warehouse|branch|store|stores|retail|driver|technician|mechanic|cashier|crew|day shift|night shift|threat intelligence"
    r"|signals intelligence|all[- ]source|target digital|network analyst|radio|environmental monitoring|laboratory|lab analyst"
    r"|qc analyst|quality control|chemist|microbiolog\w*)\b"
    r"|\bsr\.|\bts/sci\b"
    r"|\b(analyst|level|grade|associate)\s*[2-5]\b|\s[2-5]\s*$", re.I)
BAD_CO = re.compile(
    r"\b(bank|banking|bancorp|bancshares|banc|credit union|savings|trust company|jpmorgan\w*|goldman sachs|morgan stanley"
    r"|wells fargo|citigroup|citibank|capital one|pnc|truist|td bank|bmo|hsbc|barclays|santander|ally financial|synchrony"
    r"|discover financial|navy federal|hospital|hospitals|health system|health systems|healthcare system|medical center"
    r"|medical group|clinic|clinics|physicians|health network|staffing|recruiting|recruitment|talent solutions"
    r"|consultancy services|cancer center|hospice|home health|behavioral health|advocate health|ascension|commonspirit"
    r"|kaiser permanente|mayo clinic|cleveland clinic|sutter health|providence health|intermountain|atrium health|banner health"
    r"|mount sinai|nyu langone|yale new haven|uchealth|baylor scott|hca healthcare|tenet health|brown brothers harriman"
    r"|booz allen|leidos|lockheed|raytheon|northrop|general dynamics|bae systems|saic|caci|mantech|peraton|anduril)\b"
    r"|american express(?!\s+global business travel)", re.I)

if RULES.get("title_include"):
    TITLE_IN = re.compile(RULES["title_include"], re.I)
if RULES.get("title_exclude"):
    TITLE_OUT = re.compile(RULES["title_exclude"], re.I)
if RULES.get("company_exclude"):
    BAD_CO = re.compile(RULES["company_exclude"], re.I)

STATE_CODES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH "
               "OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
STATE_NAMES = ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut", "delaware", "florida",
               "georgia", "hawaii", "idaho", "illinois", "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine",
               "maryland", "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana", "nebraska",
               "nevada", "new hampshire", "new jersey", "new mexico", "new york", "north carolina", "north dakota", "ohio",
               "oklahoma", "oregon", "pennsylvania", "rhode island", "south carolina", "south dakota", "tennessee", "texas",
               "utah", "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming"]
US_CITIES = ["nyc", "san francisco", "los angeles", "chicago", "boston", "seattle", "austin", "denver", "atlanta", "dallas",
             "houston", "miami", "philadelphia", "phoenix", "san diego", "san jose", "portland", "minneapolis", "detroit",
             "nashville", "charlotte", "raleigh", "salt lake", "pittsburgh", "columbus", "cincinnati", "cleveland",
             "st. louis", "st louis", "kansas city", "omaha", "boulder", "fort collins", "colorado springs", "palo alto",
             "mountain view", "menlo park", "sunnyvale", "santa clara", "redwood city", "oakland", "irvine", "brooklyn",
             "jersey city", "hoboken", "stamford", "tampa", "orlando", "jacksonville", "indianapolis", "milwaukee",
             "baltimore", "richmond", "sacramento", "las vegas", "albuquerque", "boise", "cheyenne", "wichita", "tulsa",
             "oklahoma city", "memphis", "louisville", "new orleans", "reston", "mclean", "plano", "irving", "fort worth",
             "scottsdale", "tempe", "greenville", "durham", "alpharetta", "bay area", "silicon valley", "lehi", "provo",
             "englewood", "broomfield", "aurora", "lakewood", "greeley"]
US_RX = re.compile(r"\b(united states|usa|u\.s\.a?\.?|us|america|" + "|".join(map(re.escape, STATE_NAMES + US_CITIES)) + r")\b", re.I)
CODE_RX = re.compile(r"(?:,|\(|-|^)\s*(" + "|".join(STATE_CODES) + r")\b(?!\.\w)")
NON_US = re.compile(
    r"\b(canada|toronto|vancouver|montreal|ontario|quebec|calgary|ottawa|british columbia|alberta|manitoba|saskatchewan|nova scotia|new brunswick|newfoundland|surrey|edmonton|winnipeg|mississauga|mexico|brazil|argentina|colombia|chile|peru|costa rica"
    r"|uk|united kingdom|england|scotland|london|manchester|edinburgh|ireland|dublin|germany|berlin|munich|hamburg|france|paris"
    r"|spain|madrid|barcelona|portugal|lisbon|italy|milan|netherlands|amsterdam|belgium|brussels|switzerland|zurich|austria"
    r"|vienna|poland|warsaw|krakow|czech|prague|romania|bucharest|hungary|budapest|serbia|belgrade|greece|athens|sweden"
    r"|stockholm|norway|oslo|denmark|copenhagen|finland|helsinki|estonia|tallinn|lithuania|latvia|ukraine|israel|tel aviv"
    r"|india|bangalore|bengaluru|hyderabad|pune|mumbai|delhi|gurgaon|gurugram|chennai|noida|kolkata|singapore|japan|tokyo"
    r"|china|shanghai|beijing|shenzhen|hong kong|taiwan|taipei|korea|seoul|philippines|manila|vietnam|thailand|bangkok"
    r"|malaysia|kuala lumpur|indonesia|jakarta|australia|sydney|melbourne|brisbane|new zealand|auckland|south africa"
    r"|cape town|johannesburg|nigeria|lagos|kenya|nairobi|egypt|cairo|uae|dubai|abu dhabi|saudi|riyadh|qatar|turkey"
    r"|istanbul|pakistan|bangladesh|sri lanka|emea|apac|latam|europe|asia|panama|bulgaria|sofia|slovakia|bratislava|croatia"
    r"|slovenia|cyprus|malta|luxembourg|morocco|tunisia|ghana|uruguay|ecuador|guatemala|el salvador|dominican republic"
    r"|provence|occitanie|nouvelle-aquitaine|auvergne|bretagne|normandie|hauts-de-france|grand est|lyon|marseille|toulouse"
    r"|nantes|lille|bordeaux|bavaria|bayern|frankfurt|cologne|stuttgart|valencia|sevilla|bilbao|santiago|bogota|lima|sao paulo"
    r"|krakow|wroclaw|gdansk|cluj|kyiv|riga|vilnius)\b", re.I)


def us_status(*locs):
    """'us', 'no' or 'unsure'."""
    text = " | ".join(l for l in locs if l)
    if not text.strip():
        return "unsure"
    if US_RX.search(text):
        return "us"
    if NON_US.search(text):
        return "no"
    if CODE_RX.search(text):  # a bare state code is weaker: "IN" is also India, "GA" also Georgia
        return "us"
    return "unsure"


# ----------------------------------------------------------------------------- posting analysis

NEG_SPONSOR = re.compile(
    r"((not|unable to|cannot|can't|won't|will not|does not|do not|no longer|isn't|is not)\s+(be\s+)?(able\s+to\s+)?(offer|provide|"
    r"sponsor|support|consider)[^.]{0,60}(sponsor|visa|h-?1b|work authori))|(without (the need for |requiring )?(current or future |"
    r"future |any )?(employer |visa |immigration )?sponsorship)|(no (visa |immigration )?sponsorship)|(sponsorship (is |will )?not "
    r"(be )?(available|offered|provided))|(not (eligible|open) (for|to) (visa )?sponsorship)|(f-?1|opt|cpt)[^.]{0,40}(not eligible|"
    r"cannot|will not)"
    r"|(unrestricted (u\.?s\.? )?work authori[sz]ation)"
    r"|((temporary visas?|f-?1|stem opt|h-?1b)[^.]{0,160}?(not eligible|ineligible|will not be considered|cannot be considered|are not able))"
    r"|((require|requiring|need)\w*\s+(visa |immigration |employment )?sponsorship[^.]{0,80}?(not eligible|ineligible|will not be considered|cannot|unable|not able))"
    r"|(unable to (consider|accept)[^.]{0,80}sponsor)"
    r"|(authori[sz]ed to work permanently)|(without (the )?need for (work |visa |employer |immigration )?sponsorship)"
    r"|(not (currently )?sponsoring)|(authori[sz]ed to work for any employer)"
    r"|((unable|not able) to (accept|consider) (applicants|candidates)[^.]{0,40}(temporary|work) (work )?visas?)"
    r"|(does not anticipate (providing|offering) (visa |employment |immigration )?sponsorship)"
    r"|(sponsorship[^.]{0,40}\b(is|are|will) not (be )?(available|offered|provided))"
    r"|(unable to\s+(\w+\s+)?sponsor)"
    r"|(not,? now or in the future,? requir\w*[^.]{0,30}sponsorship)"
    r"|(does not [\w\- ]{0,40}\b(or|nor) sponsor (any )?(visa|h-?1b|work|employment|immigration))"
    r"|((does not|do not|will not|won't|cannot|unable to|not able to)\s+(offer|support|accept|provide|participate in|sign)[^.]{0,30}\bstem[- ]?opt)"
    r"|(not an? (visa|h-?1b|immigration)[- ]?sponsored (position|role|job|opportunity))|(visa sponsored position:?\s*no\b)"
    r"|(without [\w\- ]{0,30}\bsponsorship)", re.I)
POS_SPONSOR = re.compile(r"((will|can|able to|happy to|may) sponsor)|(sponsorship (is )?(available|offered|provided))|(visa sponsorship"
                         r" (available|offered|provided))|(open to (candidates (with|on) )?opt)|(new h-?1b)", re.I)
SPONSOR_ANY = re.compile(r"sponsor|visa|h-?1b|work authori[sz]|authori[sz]ed to work|immigration", re.I)
CITIZEN = re.compile(r"u\.?s\.? citizen(ship)?|security clearance|clearance (is )?required|active (secret|ts)|green card|permanent "
                     r"resident|\bitar\b|export control|u\.?s\.? persons?\b|public trust", re.I)
CAMPUS = re.compile(r"campus|class of 20\d\d|graduat\w*\s+(in|by|between|from)\s+\w+|offers? (are |being )?made for|start date|"
                    r"cohort|20(27|28)|recent (college )?grad|new[- ]grad|early[- ]career program|rotational|development program", re.I)
YEARS = re.compile(r"(\d{1,2})\s*\+?\s*(?:(?:-|–|to)\s*(\d{1,2})\s*\+?\s*)?(?:years?|yrs?)\b[^.\n]{0,70}?(experience|exp\b)", re.I)
MONTHS = re.compile(r"(\d{1,2})\s*\+?\s*months?\b[^.\n]{0,70}?(experience|exp\b|work)", re.I)
PAY = re.compile(r"\$\s?\d{2,3}(?:,\d{3})+(?:\.\d+)?(?:\s*(?:-|–|to)\s*\$?\s?\d{2,3}(?:,\d{3})+(?:\.\d+)?)?"
                 r"|\$\s?\d{2,3}(?:\.\d{2})?\s*(?:-|–|to)\s*\$?\s?\d{2,3}(?:\.\d{2})?\s*(?:/|per|an)\s*h(?:ou)?r", re.I)


def snips(rx, text, n=2, w=90):
    out = []
    for m in rx.finditer(text):
        a, b = max(0, m.start() - w // 2), min(len(text), m.end() + w // 2)
        out.append(" ".join(text[a:b].split()))
        if len(out) >= n:
            break
    return out


def analyze(text):
    t = text or ""
    yrs = [int(m.group(1)) for m in YEARS.finditer(t) if int(m.group(1)) <= 15]
    mos = [int(m.group(1)) for m in MONTHS.finditer(t) if int(m.group(1)) <= 60]
    if mos:
        yrs.append(min(mos) // 12)
    r = {
        "years_min": min(yrs) if yrs else None,
        "years": snips(YEARS, t, 2) + snips(MONTHS, t, 1),
        "sponsor_no": snips(NEG_SPONSOR, t, 2),
        "sponsor_yes": snips(POS_SPONSOR, t, 1),
        "sponsor_any": snips(SPONSOR_ANY, t, 2),
        "citizen": snips(CITIZEN, t, 2),
        "campus": snips(CAMPUS, t, 2),
        "pay": [" ".join(m.group(0).split()) for m in PAY.finditer(t)][:2],
        "top": " ".join(t[:300].split()),
    }
    return r


def verdict(a, lca=None):
    if a.get("sponsor_no") and NEEDS_SPONSOR:
        return "skip", "says no sponsorship"
    if a.get("citizen"):
        return "skip?", "citizenship, clearance or export-control text"
    if a.get("years_min") is not None and a["years_min"] >= 3:
        return "skip", "%d+ years" % a["years_min"]
    if NEEDS_SPONSOR and lca is not None and lca == 0:
        # Optional OPT runway tier (docs/RUN.md): no H-1B history is not an automatic skip when the posting is clean
        return "opt?", ("0 LCAs under this name: check parent or subsidiary names; OPT runway only if the fit is strong, "
                        "the employer is in E-Verify and the job is paid W-2 and related to your degree (docs/RUN.md)")
    if a.get("campus"):
        return "check", "campus, cohort or start-date text: read the top of the posting (start-date rule)"
    return "check", ""


# ----------------------------------------------------------------------------- h1bdata.info

H1B_CACHE = os.path.join(DATA, "h1b_cache.json")


def _load(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def _save(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=0, sort_keys=True)
    os.replace(tmp, path)


def h1b_lookup(name, cache=None, max_age_days=30):
    """{'n': rows, 'names': {employer: count}, 'analyst': n, 'latest': 'YYYY', 'sample': [...]}, cached."""
    key = name.strip().lower()
    own = cache is None
    if own:
        cache = _load(H1B_CACHE, {})
    hit = cache.get(key)
    if hit and (NOW - parse_iso(hit["t"])).days < max_age_days:
        return hit
    url = "https://h1bdata.info/index.php?" + urllib.parse.urlencode({"em": name, "job": "", "city": "", "year": "All Years"})
    s, b = curl(url)
    if s != 200:
        s, b = http(url, accept="text/html", timeout=40)
    if s != 200:
        return {"n": None, "err": s}
    page = b.decode("utf-8", "replace")
    rows = []
    for tr in re.findall(r"(?is)<tr[^>]*>(.*?)</tr>", page):
        cells = [html_text(c) for c in re.findall(r"(?is)<td[^>]*>(.*?)</td>", tr)]
        if len(cells) >= 5:
            rows.append(cells)
    names = {}
    for c in rows:
        names[c[0]] = names.get(c[0], 0) + 1
    years = sorted({m.group(0) for c in rows for m in re.finditer(r"20\d\d", " ".join(c[4:6]))})
    res = {"n": len(rows), "names": dict(sorted(names.items(), key=lambda kv: -kv[1])[:4]),
           "analyst": sum(1 for c in rows if "ANALYST" in c[1].upper()), "latest": years[-1] if years else None,
           "sample": [" | ".join(c[:5]) for c in rows if "ANALYST" in c[1].upper()][:3], "t": NOW.isoformat()}
    with LOCK:
        cache[key] = res
    if own:
        _save(H1B_CACHE, cache)
    return res


def h1b_line(r):
    if not r or r.get("n") is None:
        return "H-1B lookup failed (check h1bdata.info by hand)"
    if r["n"] == 0:
        return "0 LCAs under this name"
    names = ", ".join("%s %d" % kv for kv in r["names"].items())
    return "%d LCAs (%s; %d analyst titles; latest %s)" % (r["n"], names, r["analyst"], r["latest"])


# ----------------------------------------------------------------------------- board readers (scan)

def load_registry(ats_list):
    rows = []
    for ats in ats_list:
        d = os.path.join(BOARDS, ats)
        if not os.path.isdir(d):
            continue
        for fn in sorted(os.listdir(d)):
            if not fn.endswith(".ndjson"):
                continue
            with open(os.path.join(d, fn)) as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    if r.get("retired") or r.get("region") == "eu":
                        continue
                    rows.append(r)
    return rows


def wd_parts(board, host):
    tenant, shard, site = board.split("/", 2)
    if host == "site":
        base = "https://%s.myworkdaysite.com" % shard
        return base + "/wday/cxs/%s/%s" % (tenant, site), base + "/recruiting/%s/%s" % (tenant, site)
    base = "https://%s.%s.myworkdayjobs.com" % (tenant.lower(), shard)
    return base + "/wday/cxs/%s/%s" % (tenant, site), base + "/" + site


def read_board(r, hours):
    """Returns (status, total_jobs, [posting dicts within the window])."""
    ats, board, name = r["ats"], r["board"], r.get("name", r["board"])
    cut = NOW - timedelta(hours=hours)
    out = []

    def add(title, loc, url, posted, ident, extra=None, locs=()):
        out.append({"ats": ats, "board": board, "company": name, "title": (title or "").strip(), "loc": (loc or "").strip(),
                    "locs": [l for l in locs if l], "url": url, "posted": posted, "id": str(ident), "extra": extra or {}})

    if ats == "greenhouse":
        s, j = jget("https://boards-api.greenhouse.io/v1/boards/%s/jobs" % urllib.parse.quote(board))
        if j is None:
            return s, 0, []
        jobs = j.get("jobs") or []
        for x in jobs:
            p = parse_iso(x.get("first_published") or x.get("updated_at"))
            if p and p >= cut:
                add(x.get("title"), (x.get("location") or {}).get("name"), x.get("absolute_url"), p, x.get("id"),
                    {"req": x.get("requisition_id")})
        return 200, len(jobs), out
    if ats == "lever":
        s, j = jget("https://api.lever.co/v0/postings/%s?mode=json" % urllib.parse.quote(board))
        if j is None or not isinstance(j, list):
            return s, 0, []
        for x in j:
            p = parse_iso(x.get("createdAt"))
            if p and p >= cut:
                c = x.get("categories") or {}
                add(x.get("text"), c.get("location"), x.get("hostedUrl"), p, x.get("id"), {"item": x},
                    locs=(x.get("country"), ", ".join(c.get("allLocations") or [])))
        return 200, len(j), out
    if ats == "ashby":
        s, j = jget("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=true" % urllib.parse.quote(board), timeout=35)
        if j is None:
            return s, 0, []
        jobs = j.get("jobs") or []
        for x in jobs:
            if x.get("isListed") is False:
                continue
            p = parse_iso(x.get("publishedAt"))
            if p and p >= cut:
                addr = ((x.get("address") or {}).get("postalAddress") or {})
                sec = ", ".join((l or {}).get("location", "") for l in (x.get("secondaryLocations") or []))
                add(x.get("title"), x.get("location"), x.get("jobUrl"), p, x.get("id"), {"item": x},
                    locs=(addr.get("addressCountry"), addr.get("addressRegion"), sec))
        return 200, len(jobs), out
    if ats == "workday":
        cxs, public = wd_parts(board, r.get("workday_host", "jobs"))
        maxd = max(1, math.ceil(hours / 24.0))
        total, off = 0, 0
        while off < 200:
            s, j = jget(cxs + "/jobs", data={"limit": 20, "offset": off, "searchText": "", "appliedFacets": {}})
            if j is None:
                return (s if off == 0 else 200), total, out
            total = j.get("total") or total
            posts = j.get("jobPostings") or []
            old = 0
            for x in posts:
                d = wd_age_days(x.get("postedOn"))
                if d is not None and d <= maxd:
                    path = x.get("externalPath") or ""
                    add(x.get("title"), x.get("locationsText"), public + path, NOW - timedelta(days=d), path,
                        {"cxs": cxs + path, "req": (x.get("bulletFields") or [None])[0], "postedOn": x.get("postedOn")})
                elif d is not None:
                    old += 1
            if len(posts) < 20 or old == len(posts):
                break
            off += 20
        return 200, total, out
    if ats == "smartrecruiters":
        total, off = 0, 0
        while off < 500:
            s, j = jget("https://api.smartrecruiters.com/v1/companies/%s/postings?limit=100&offset=%d&status=PUBLIC" % (urllib.parse.quote(board), off))
            if j is None:
                return (s if off == 0 else 200), total, out
            total = j.get("totalFound") or 0
            posts = j.get("content") or []
            for x in posts:
                p = parse_iso(x.get("releasedDate"))
                if p and p >= cut:
                    loc = x.get("location") or {}
                    cid = (x.get("company") or {}).get("identifier") or board
                    add(x.get("name"), ", ".join(v for v in (loc.get("city"), loc.get("region")) if v),
                        "https://jobs.smartrecruiters.com/%s/%s" % (cid, x.get("id")), p, x.get("id"),
                        {"ref": x.get("ref"), "country": loc.get("country")}, locs=(loc.get("country"),))
            if len(posts) < 100:
                break
            off += 100
        return 200, total, out
    return 0, 0, []


def posting_text(p):
    """Full posting text for a scan hit. Returns (text, extra_locs)."""
    ats, x = p["ats"], p["extra"]
    if ats == "greenhouse":
        s, j = jget("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % (urllib.parse.quote(p["board"]), p["id"]))
        return (html_text((j or {}).get("content", "")), [])
    if ats == "lever":
        it = x.get("item") or {}
        parts = [it.get("descriptionPlain") or ""]
        for l in it.get("lists") or []:
            parts.append((l.get("text") or "") + "\n" + html_text(l.get("content") or ""))
        parts.append(it.get("additionalPlain") or "")
        sal = it.get("salaryRange") or {}
        if sal.get("min"):
            parts.append("Pay: $%s to $%s %s" % (format(sal.get("min"), ","), format(sal.get("max") or 0, ","), sal.get("interval") or ""))
        return ("\n".join(parts), [])
    if ats == "ashby":
        it = x.get("item") or {}
        comp = (it.get("compensation") or {}).get("compensationTierSummary") or ""
        return ((it.get("descriptionPlain") or html_text(it.get("descriptionHtml") or "")) + ("\nPay: " + comp if comp else ""), [])
    if ats == "workday":
        s, j = jget(x["cxs"])
        info = (j or {}).get("jobPostingInfo") or {}
        locs = [(info.get("country") or {}).get("descriptor"), info.get("location")]
        if info.get("jobReqId"):
            x["req"] = info["jobReqId"]
        return (html_text(info.get("jobDescription", "")), locs)
    if ats == "smartrecruiters":
        s, j = jget(x.get("ref") or "")
        secs = ((j or {}).get("jobAd") or {}).get("sections") or {}
        return ("\n".join(html_text((v or {}).get("text", "")) for v in secs.values()), [])
    return ("", [])


SEEN = os.path.join(DATA, "board_seen.tsv")
STATE = os.path.join(DATA, "board_state.json")
WORKERS = {"greenhouse": 16, "lever": 12, "ashby": 6, "workday": 4, "smartrecruiters": 8}  # Workday kept at 4: Cloudflare rate-limits (HTTP 429) above that


def cmd_scan(a):
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(SCANS, exist_ok=True)
    ats_list = [s.strip() for s in a.ats.split(",") if s.strip()]
    reg = load_registry(ats_list)
    if a.only:
        rx = re.compile(a.only, re.I)
        reg = [r for r in reg if rx.search(r.get("name", "")) or rx.search(r["board"])]
    state = _load(STATE, {})
    seen = set()
    if os.path.exists(SEEN):
        with open(SEEN) as f:
            seen = {l.split("\t", 1)[0] for l in f if l.strip()}
    todo, skipped = [], 0
    for r in reg:
        st = state.get(r["careers_url"])
        if getattr(a, "retry", False):
            # only boards the last scans could not read because of rate limits or network errors
            last = parse_iso((st or {}).get("t"))
            if st and st.get("s") in (429, 0) and last and (NOW - last).total_seconds() < 86400:
                todo.append(r)
            continue
        if st and not a.full:
            recent = parse_iso(st.get("t")) and (NOW - parse_iso(st["t"])).days < 7
            if recent and (st.get("f", 0) >= 3 or st.get("z", 0) >= 2):
                skipped += 1
                continue
        todo.append(r)
    if a.limit:
        todo = todo[: a.limit]
    log("scan: %d boards to read (%d skipped as empty or failing this week), window %dh" % (len(todo), skipped, a.hours))
    stats = {k: {"boards": 0, "ok": 0, "fail": 0, "jobs": 0, "recent": 0} for k in ats_list}
    found = []
    t0 = time.time()

    def work(r):
        try:
            s, n, posts = read_board(r, a.hours)
        except Exception as e:
            s, n, posts = 0, 0, []
        with LOCK:
            st = stats[r["ats"]]
            st["boards"] += 1
            prev = state.get(r["careers_url"], {})
            if s == 200:
                st["ok"] += 1
                st["jobs"] += n
                st["recent"] += len(posts)
                state[r["careers_url"]] = {"n": n, "z": (prev.get("z", 0) + 1) if n == 0 else 0, "f": 0, "t": NOW.isoformat()}
                found.extend(posts)
            else:
                st["fail"] += 1
                # a 429 is the ATS limiting us, not a broken board: it does not count toward the weekly skip
                f = 3 if s == 404 else prev.get("f", 0) if s == 429 else prev.get("f", 0) + 1
                state[r["careers_url"]] = {"n": prev.get("n", 0), "z": prev.get("z", 0), "f": f, "t": NOW.isoformat(), "s": s}
            done = sum(v["boards"] for v in stats.values())
            if done % 500 == 0:
                log("  %d/%d boards read, %d recent postings, %.0fs" % (done, len(todo), len(found), time.time() - t0))

    by_ats = {}
    for r in todo:
        by_ats.setdefault(r["ats"], []).append(r)
    pools = [ThreadPoolExecutor(getattr(a, "workers", 0) or WORKERS.get(k, 8)) for k in by_ats]
    futs = [pool.submit(work, r) for pool, (k, rs) in zip(pools, by_ats.items()) for r in rs]
    for f in futs:
        f.result()
    for pool in pools:
        pool.shutdown()
    _save(STATE, state)
    log("boards read in %.0fs; %d postings inside the window" % (time.time() - t0, len(found)))

    # title, company and location filters
    cands, drop = [], {"title": 0, "company": 0, "location": 0, "seen": 0}
    for p in found:
        if not TITLE_IN.search(p["title"]) or TITLE_OUT.search(p["title"]):
            drop["title"] += 1
            continue
        if BAD_CO.search(p["company"]):
            drop["company"] += 1
            continue
        us = us_status(p["loc"], *p["locs"])
        if p["ats"] == "smartrecruiters" and p["extra"].get("country"):
            us = "us" if p["extra"]["country"].lower() == "us" else "no"
        if us == "no":
            drop["location"] += 1
            continue
        p["us"] = us
        key = (p["url"] or "").split("?")[0]
        if key in seen and not a.all:
            drop["seen"] += 1
            continue
        p["key"] = key
        cands.append(p)
    log("after filters: %d new candidates (dropped: %s)" % (len(cands), drop))

    # full posting text and analysis
    def detail(p):
        try:
            text, locs = posting_text(p)
        except Exception:
            text, locs = "", []
        p["text_len"] = len(text)
        p["a"] = analyze(text)
        if p["ats"] == "workday" and locs and locs[0]:
            p["us"] = "us" if "united states" in locs[0].lower() else "no"
        elif p["us"] == "unsure" and locs:
            p["us"] = us_status(*[l for l in locs if l]) or "unsure"
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(detail, cands))
    cands = [p for p in cands if p["us"] != "no"]

    # H-1B lookups for the ones still alive
    cache = _load(H1B_CACHE, {})
    names = sorted({p["company"] for p in cands if verdict(p["a"])[0] == "check"})
    if not a.no_h1b and names:
        log("h1bdata: looking up %d employers" % len(names))
        for nm in names:
            if nm.strip().lower() not in cache:
                time.sleep(1.5)
            h1b_lookup(nm, cache)
        _save(H1B_CACHE, cache)
    for p in cands:
        h = cache.get(p["company"].strip().lower())
        p["h1b"] = h
        p["v"], p["why"] = verdict(p["a"], h.get("n") if h else None)

    # remember everything we showed
    with open(SEEN, "a") as f:
        for p in cands:
            f.write("%s\t%s\t%s\t%s\n" % (p["key"], NOW.date().isoformat(), p["company"].replace("\t", " "), p["title"].replace("\t", " ")))

    order = {"check": 0, "opt?": 1, "skip?": 2, "skip": 3}
    cands.sort(key=lambda p: (order.get(p["v"], 3), -((p.get("h1b") or {}).get("n") or 0)))
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    path = os.path.join(SCANS, stamp + ".md")
    lines = ["# Employer board scan %s (last %d hours)" % (stamp.replace("_", " "), a.hours), "",
             "Boards read: " + "; ".join("%s %d (%d failed)" % (k, v["boards"], v["fail"]) for k, v in stats.items()) +
             ". Skipped as empty or failing this week: %d." % skipped,
             "Postings in the window: %d. New candidates after title, company and location filters: %d. Dropped: %s." % (len(found), len(cands), drop),
             "", "Every line still needs the normal gate: read the full posting, check the employer on h1bdata.info (and parent or subsidiary names), score with the rubric.", ""]
    for label, keyv in (("Check these", "check"), ("OPT runway candidates (0 H-1B filings; check E-Verify)", "opt?"),
                        ("Probably skip (read the flag)", "skip?"), ("Skip", "skip")):
        group, by = [], {}
        for p in cands:  # one line per employer and title; other cities listed on it
            if p["v"] != keyv:
                continue
            k = (norm(p["company"]), norm(p["title"]))
            if k in by:
                by[k]["more"].append(p)
            else:
                p["more"] = []
                by[k] = p
                group.append(p)
        if not group:
            continue
        lines += ["## %s (%d roles, %d postings)" % (label, len(group), sum(1 + len(p["more"]) for p in group)), ""]
        for p in group:
            an = p["a"]
            if p["more"]:
                p["loc"] = "%s (also %s)" % (p["loc"] or "location not given", "; ".join(sorted({q["loc"] for q in p["more"] if q["loc"]}))[:160])
            bits = ["posted %s" % (p["extra"].get("postedOn") or p["posted"].strftime("%b %d %H:%M UTC"))]
            bits.append("years: %s" % (an["years_min"] if an["years_min"] is not None else "none stated"))
            if an["pay"]:
                bits.append("pay: " + "; ".join(an["pay"]))
            bits.append("H-1B: " + h1b_line(p.get("h1b")) if p.get("h1b") else "H-1B: not looked up")
            if p["us"] == "unsure":
                bits.append("location unclear")
            if p["extra"].get("req"):
                bits.append("req " + str(p["extra"]["req"]))
            if p["why"]:
                bits.append("flag: " + p["why"])
            lines.append("- **[Company site] %s, %s, %s.** %s. %s" % (p["company"], p["title"], p["loc"] or "location not given", "; ".join(bits), p["url"]))
            for k, lab in (("sponsor_no", "sponsorship"), ("citizen", "citizenship"), ("campus", "campus/start"), ("years", "years text")):
                if an.get(k):
                    lines.append("  - %s: \"%s\"" % (lab, an[k][0]))
            if not an.get("sponsor_no") and an.get("sponsor_any"):
                lines.append("  - visa text: \"%s\"" % an["sponsor_any"][0])
            if p["text_len"] < 400:
                lines.append("  - full posting text not read (%d characters); open the link" % p["text_len"])
        lines.append("")
    with open(path, "w") as f:
        f.write("\n".join(lines) + "\n")
    print(path)
    print("\n".join(l for l in lines if l.startswith("- **"))[:6000])


# ----------------------------------------------------------------------------- jd

def fetch_posting(url):
    """Returns dict(title, company, location, text, req, status, open, applicants, posted, source)."""
    u = urllib.parse.urlparse(url)
    host, path = u.netloc.lower(), u.path
    r = {"url": url, "title": "", "company": "", "location": "", "text": "", "req": "", "open": None, "status": None,
         "applicants": "", "posted": "", "source": host}
    m = re.search(r"linkedin\.com/jobs/view/(?:[^/]*?-)?(\d{8,})", url)
    if m:
        jid = m.group(1)
        r["req"] = jid
        s, b = http("https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/" + jid, accept="text/html", tries=4)
        r["status"] = s
        if s == 404:
            r["open"] = False
            return r
        if s != 200:
            return r
        pg = b.decode("utf-8", "replace")
        g = lambda rx: html_text((re.search(rx, pg, re.S) or [None, ""])[1])
        r["title"] = g(r"top-card-layout__title[^>]*>(.*?)</h2>")
        r["company"] = g(r"topcard__org-name-link[^>]*>(.*?)</a>")
        r["slug"] = (re.search(r"linkedin\.com/company/([^?\"/]+)", pg) or [None, ""])[1]
        r["location"] = g(r"topcard__flavor--bullet[^>]*>(.*?)</span>")
        r["text"] = g(r"show-more-less-html__markup[^>]*>(.*?)</div>")
        r["applicants"] = (re.search(r"(Over \d+ applicants|\d[\d,]* applicants|Be among the first \d+ applicants)", pg) or [""])[0]
        r["posted"] = g(r"posted-time-ago__text[^>]*>(.*?)</span>")
        r["open"] = "No longer accepting applications" not in pg
        return r
    m = re.match(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io$", host)
    if m:
        mm = re.match(r"^/([^/]+)/jobs/(\d+)", path)
        if mm:
            s, j = jget("https://boards-api.greenhouse.io/v1/boards/%s/jobs/%s" % mm.groups())
            r["status"] = s
            r["open"] = True if j else (False if s == 404 else None)
            if j:
                r.update(title=j.get("title", ""), company=j.get("company_name", ""), location=(j.get("location") or {}).get("name", ""),
                         text=html_text(j.get("content", "")), req=j.get("requisition_id") or "", posted=j.get("first_published", ""))
            return r
    q = urllib.parse.parse_qs(u.query)
    if q.get("gh_jid"):
        r["note"] = "Greenhouse id on the employer's own page; reading the page"
    if host.endswith("lever.co") and host.startswith("jobs."):
        mm = re.match(r"^/([^/]+)/([0-9a-f-]{36})", path)
        if mm:
            s, j = jget("https://api.%s/v0/postings/%s/%s" % (host[5:], mm.group(1), mm.group(2)))
            r["status"] = s
            if j:
                c = j.get("categories") or {}
                parts = [j.get("descriptionPlain") or ""] + [(l.get("text") or "") + "\n" + html_text(l.get("content") or "") for l in j.get("lists") or []]
                parts.append(j.get("additionalPlain") or "")
                r.update(open=True, title=j.get("text", ""), company=mm.group(1), location=c.get("location", ""), text="\n".join(parts),
                         posted=str(parse_iso(j.get("createdAt")) or ""))
                return r
            s2, _ = http(url, accept="text/html")
            r["open"] = False if s2 == 404 else None
            return r
    if host == "jobs.ashbyhq.com":
        mm = re.match(r"^/([^/]+)/([0-9a-f-]{36})", path)
        if mm:
            s, j = jget("https://api.ashbyhq.com/posting-api/job-board/%s?includeCompensation=true" % mm.group(1), timeout=35)
            r["status"] = s
            if j:
                hit = [x for x in j.get("jobs") or [] if x.get("id") == mm.group(2)]
                r["open"] = bool(hit)
                if hit:
                    x = hit[0]
                    r.update(title=x.get("title", ""), company=mm.group(1), location=x.get("location", ""), posted=x.get("publishedAt", ""),
                             text=(x.get("descriptionPlain") or "") + "\nPay: " + ((x.get("compensation") or {}).get("compensationTierSummary") or ""))
            return r
    mw = re.match(r"^([\w-]+)\.(wd[\w-]*)\.myworkdayjobs\.com$", host)
    ms = re.match(r"^(wd[\w-]*)\.myworkdaysite\.com$", host)
    if mw or ms:
        p = re.sub(r"^/[a-z]{2}-[A-Z]{2}(?=/)", "", path)
        if mw:
            mm = re.match(r"^/([^/]+)(/job/.+?)/?$", p)
            api = mm and "https://%s/wday/cxs/%s/%s%s" % (host, mw.group(1), mm.group(1), mm.group(2))
        else:
            mm = re.match(r"^/recruiting/([^/]+)/([^/]+)(/job/.+?)/?$", p)
            api = mm and "https://%s/wday/cxs/%s/%s%s" % (host, mm.group(1), mm.group(2), mm.group(3))
        if api:
            s, b = http(api)
            r["status"] = s
            if s == 200:
                info = (json.loads(b.decode("utf-8", "replace")).get("jobPostingInfo") or {})
                r.update(open=info.get("canApply", True) is not False, title=info.get("title", ""), location=info.get("location", ""),
                         text=html_text(info.get("jobDescription", "")), req=info.get("jobReqId", ""), posted=info.get("postedOn", ""),
                         company=(mw.group(1) if mw else mm.group(1)))
            elif s == 404:
                r["open"] = False
            elif s == 403:
                try:
                    jj = json.loads(b.decode("utf-8", "replace"))
                    r["open"] = False if jj.get("errorCode") == "S22" else None
                except Exception:
                    pass
            return r
    if host == "jobs.smartrecruiters.com":
        mm = re.match(r"^/([^/]+)/([0-9a-f-]{36}|\d+)", path)
        if mm:
            s, j = jget("https://api.smartrecruiters.com/v1/companies/%s/postings/%s" % mm.groups())
            r["status"] = s
            if j:
                secs = ((j.get("jobAd") or {}).get("sections") or {})
                loc = j.get("location") or {}
                r.update(open=j.get("active", True) is not False, title=j.get("name", ""), company=(j.get("company") or {}).get("name", ""),
                         location=", ".join(v for v in (loc.get("city"), loc.get("region"), loc.get("country")) if v),
                         text="\n".join(html_text((v or {}).get("text", "")) for v in secs.values()), posted=j.get("releasedDate", ""))
            return r
    if "joinhandshake.com" in host:
        r["note"] = "Handshake needs your sign-in; open it in the browser"
        return r
    # generic page: JSON-LD JobPosting first, then page text
    s, b = http(url, accept="text/html")
    r["status"] = s
    if s in (404, 410):
        r["open"] = False
        return r
    if s != 200:
        return r
    pg = b.decode("utf-8", "replace")
    for blob in re.findall(r'(?is)<script[^>]*application/ld(?:\+|&#x2B;|&#43;|%2B)json[^>]*>(.*?)</script>', pg):
        try:
            d = json.loads(blob.strip())
        except Exception:
            continue
        items = d if isinstance(d, list) else (d.get("@graph") or [d])
        for it in items:
            if isinstance(it, dict) and "JobPosting" in str(it.get("@type")):
                loc = it.get("jobLocation") or {}
                loc = loc[0] if isinstance(loc, list) and loc else loc
                addr = (loc.get("address") if isinstance(loc, dict) else {}) or {}
                vt = parse_iso(it.get("validThrough"))
                r.update(title=it.get("title", ""), company=(it.get("hiringOrganization") or {}).get("name", "") if isinstance(it.get("hiringOrganization"), dict) else "",
                         location=", ".join(v for v in (addr.get("addressLocality"), addr.get("addressRegion")) if isinstance(v, str) and v),
                         text=html_text(it.get("description", "")), posted=it.get("datePosted", ""),
                         req=str((it.get("identifier") or {}).get("value", "")) if isinstance(it.get("identifier"), dict) else "")
                r["open"] = (vt >= NOW) if vt else True
                if vt and vt < NOW:
                    r["note"] = "listing date validThrough %s has passed (soft signal; open the page)" % vt.date()
                if re.search(r"no longer (available|accepting)|position has been filled|job (is )?closed|posting has (expired|closed)", pg, re.I):
                    r["open"] = False
                return r
    txt = html_text(pg)
    r["text"] = txt
    r["title"] = html_text((re.search(r"(?is)<title>(.*?)</title>", pg) or [None, ""])[1])
    if re.search(r"no longer (available|accepting applications)|position has been filled|this job (is )?closed|posting has (expired|closed)", txt, re.I):
        r["open"] = False
    return r


def cmd_jd(a):
    r = fetch_posting(a.url)
    an = analyze(r["text"])
    head = ["# %s" % (r["title"] or "(title not found)"), "",
            "- company: %s" % r["company"], "- location: %s" % r["location"], "- req: %s" % r["req"],
            "- posted: %s" % r["posted"], "- open: %s" % {True: "yes", False: "NO, closed", None: "unknown"}[r["open"]],
            "- source: %s (fetched %s)" % (a.url, datetime.now().strftime("%Y-%m-%d %H:%M"))]
    if r.get("applicants"):
        head.append("- applicants: %s" % r["applicants"])
    if r.get("note"):
        head.append("- note: %s" % r["note"])
    flags = ["", "## Flags (regex; confirm by reading)", "",
             "- years: %s %s" % (an["years_min"] if an["years_min"] is not None else "none stated", ("| " + " | ".join(an["years"])) if an["years"] else ""),
             "- says no sponsorship: %s" % (" | ".join(an["sponsor_no"]) or "no"),
             "- any visa or work-authorization text: %s" % (" | ".join(an["sponsor_any"]) or "none found"),
             "- citizenship, clearance, export control: %s" % (" | ".join(an["citizen"]) or "none"),
             "- campus, cohort or start date: %s" % (" | ".join(an["campus"]) or "none"),
             "- pay: %s" % (" | ".join(an["pay"]) or "not stated"),
             "- characters read: %d" % len(r["text"])]
    out = "\n".join(head + flags + ["", "## Posting", "", r["text"]]) + "\n"
    if a.out:
        if os.path.exists(a.out) and not a.force:
            sys.exit("%s exists; pass -F to replace it" % a.out)
        with open(a.out, "w") as f:
            f.write(out)
        print("wrote %s (%d characters of posting)" % (a.out, len(r["text"])))
        print("\n".join(head[2:] + flags[3:]))
    else:
        print(out)


# ----------------------------------------------------------------------------- live (+ duplicate check)

def active_section():
    try:
        t = open(PROFILE).read()
    except Exception:
        return []
    s = t.find("### ACTIVE")
    e = t.find("\n### ", s + 5) if s >= 0 else -1
    return t[s:e].splitlines() if s >= 0 else []


def dup_hits(r):
    """Earlier applications or builds that match this posting's req ID, LinkedIn id or employer."""
    hits = []
    ids = [x for x in {str(r.get("req") or ""), (re.search(r"_([A-Za-z]*-?\d[\w-]*?)(?:-\d)?$", r["url"]) or [None, ""])[1]} if len(x) >= 5]
    files = []
    for path in (PROFILE, OUTCOMES):
        try:
            files.append((os.path.basename(path), open(path).read().splitlines()))
        except Exception:
            pass
    for name, lines in files:
        for i, line in enumerate(lines):
            for x in ids:
                if re.search(r"(?<![\w-])" + re.escape(x) + r"(?![\w])", line):
                    hits.append("req %s in %s line %d: %s" % (x, name, i + 1, line.strip()[:160]))
    if os.path.isdir(BUILDS):
        for d in os.listdir(BUILDS):
            if any(norm(x) and norm(x) in norm(d) for x in ids):
                hits.append("build folder resume/builds/%s" % d)
    keys = [k for k in {norm(r.get("company")), norm(r.get("slug"))} if len(k) >= 4]
    words = [w for w in re.findall(r"[A-Za-z]+", r.get("company") or "") if w.lower() not in ("inc", "llc", "the", "of", "and", "corp", "co")]
    acr = {"".join(w[0] for w in words[i:j]).upper() for i in range(len(words)) for j in range(i + 3, len(words) + 1)}
    if keys or acr:
        for i, line in enumerate(active_section()):
            m = re.match(r"- \*\*([^,*]+)", line)
            lc = norm(m.group(1)) if m else ""
            tokens = set(re.findall(r"\b[A-Z]{3,}\b", m.group(1))) if m else set()
            if lc and (any(k in lc or (len(lc) >= 4 and lc in k) for k in keys) or (acr & tokens)):
                hits.append("same employer in profile.md ACTIVE: %s" % line.strip()[:170])
    seen, out = set(), []
    for h in hits:
        if h not in seen:
            seen.add(h)
            out.append(h)
    return out[:6]


def cmd_live(a):
    urls = list(a.urls)
    if a.from_file:
        urls += re.findall(r"https?://[^\s)>\]\"']+", open(a.from_file).read())
    if a.active:
        urls += re.findall(r"https?://[^\s)>\]\"']+", "\n".join(active_section()))
    clean, seen = [], set()
    for u in urls:
        u = u.rstrip(".,;")
        if any(x in u for x in ("h1bdata.info", "mail.google", "governmentjobs.com/careers/") ) and "/jobs/" not in u:
            continue
        if u not in seen:
            seen.add(u)
            clean.append(u)
    li_last = [0.0]
    rows = []
    for u in clean:
        if "linkedin.com" in u:
            wait = 2.0 - (time.time() - li_last[0])
            if wait > 0:
                time.sleep(wait)
            li_last[0] = time.time()
        r = fetch_posting(u)
        state = {True: "OPEN", False: "CLOSED", None: "UNKNOWN"}[r["open"]]
        extra = [x for x in (r.get("applicants"), r.get("posted") and "posted " + str(r["posted"])[:25], r.get("note")) if x]
        line = "%-7s %s | %s | %s" % (state, (r["company"] or "?")[:40], (r["title"] or "?")[:60], u)
        if extra:
            line += " | " + "; ".join(extra)
        if r["status"] not in (200, None):
            line += " | http %s" % r["status"]
        print(line, flush=True)
        if not a.active and not a.no_dupes:
            for h in dup_hits(r):
                print("        DUPLICATE? " + h, flush=True)
        rows.append((state, u))
    print("\n%d open, %d closed, %d unknown" % tuple(sum(1 for s, _ in rows if s == k) for k in ("OPEN", "CLOSED", "UNKNOWN")))


# ----------------------------------------------------------------------------- lint (MAKE CHANGES)

def retired_strings():
    """Strings that must never appear in your materials (config/rules.json "banned_strings")."""
    return [str(x) for x in RULES.get("banned_strings", [])]


# Hidden characters (idea from guillaumemeyer/watermarks-remover "Layer A", MIT; own code). Zero-width and
# format characters, bidi controls and Unicode tag characters are invisible in Word and on screen; screeners and
# ATS parsers can see them. Exotic spaces look like spaces but are different bytes.
HIDDEN_CHARS = re.compile("[­͏؜ᅟᅠ឴឵᠋-᠏​-‏‪-‮"
                          "⁠-⁤⁦-⁯ㅤ︀-️﻿ﾠ\U000e0000-\U000e007f]")
ODD_SPACES = re.compile("[   -   　]")
MIXED_SCRIPT = re.compile(r"\b(?=\w*[A-Za-z])(?=\w*[Ͱ-ϿЀ-ӿＡ-ｚ])\w+\b")


def hidden_report(text):
    """Counts of invisible characters, odd spaces and mixed-script words (Latin letters mixed with Greek,
    Cyrillic or fullwidth look-alikes)."""
    out = {}
    h = HIDDEN_CHARS.findall(text)
    if h:
        out["invisible"] = sorted({"U+%04X" % ord(c) for c in h}), len(h)
    s = ODD_SPACES.findall(text)
    if s:
        out["odd spaces"] = sorted({"U+%04X" % ord(c) for c in s}), len(s)
    m = MIXED_SCRIPT.findall(text)
    if m:
        out["look-alike letters"] = sorted(set(m))[:5], len(m)
    return out


def scrub_hidden(text):
    """Remove invisible characters and turn odd spaces into plain spaces. Returns (text, removed, replaced)."""
    t2, removed = HIDDEN_CHARS.subn("", text)
    t3, replaced = ODD_SPACES.subn(" ", t2)
    return t3, removed, replaced


# AI-writing tells, from blader/humanizer SKILL.md v4.0.0 (MIT, Siqi Chen), patterns that a regex can see.
# Section numbers match that file. These are warnings: the humanizer skill does the rewrite, by hand, without
# changing any fact.
AI_TELLS = [
    ("§1 not-X-but-Y", r"\bnot (just|only|merely|simply)\b[^.;:]{0,80}\bbut\b|\bit'?s not [^.;]{1,50}[,;] it'?s\b"),
    ("§3 deep-sounding saying", r"\b(at its core|the real question is|what really matters|the heart of the matter|the deeper issue)\b"),
    ("§4 staged run-up", r"\b(let'?s dive in|let'?s explore|let'?s break (this|it) down|here'?s the thing|here'?s what you need to know|without further ado|real talk)\b"),
    ("§12 stock AI word", r"\b(additionally|align(s|ed)? with|bolster(s|ed|ing)?|crucial|deep dive|delve[sd]?|delving|enduring|garner(s|ed|ing)?|interplay|intricac(y|ies)|intricate|landscape|meticulous(ly)?|pivotal|showcas(e|es|ed|ing)|tapestry|testament|underscor(e|es|ed|ing)|vibrant)\b"),
    ("§12 stock AI word (weak alone)", r"\b(enhanc(e|es|ed|ing)|robust|valuable)\b"),
    ("§13 inflated significance", r"\b(stands as a testament|plays? an? (key|pivotal|crucial|vital) role|marks? a (pivotal|key|crucial) moment|setting the stage for|evolving landscape|indelible mark|reflects a broader)\b"),
    ("§15 shallow -ing tail", r",\s*(highlighting|underscoring|emphasizing|ensuring|reflecting|symbolizing|contributing to|cultivating|fostering|encompassing|showcasing)\b"),
    ("§16 sales language", r"\b(profound|exemplif(y|ies|ied)|commitment to|renowned|diverse array|groundbreaking|breathtaking|nestled|in the heart of)\b"),
    ("§18 avoiding is/has", r"\b(serves as|stands as|functions as|boasts)\b"),
    ("§22 chatbot residue", r"(\bI hope this helps|\bgreat question|\bcertainly!|\bof course!|\bas an AI\b|\bI'?d be happy to help)"),
]


def ai_tells(text):
    flat = re.sub(r"(https?://|www\.)\S+", " ", " ".join(text.split()))  # URLs are not prose
    out = []
    for label, rx in AI_TELLS:
        hits, names = [], set()
        found = list(re.finditer(rx, flat, re.I))
        for m in found:  # a capitalized word mid-sentence is a name (Tapestry), not the word
            if m.group(0)[:1].isupper() and not re.search(r"(^|[.!?:;]\s+)$", flat[max(0, m.start() - 3):m.start()]):
                names.add(m.group(0).lower())
        for m in found:
            w = m.group(0)
            if label.startswith("§12") and w[:1].isupper():
                at_start = re.search(r"(^|[.!?:;]\s+)$", flat[max(0, m.start() - 3):m.start()])
                if not at_start or w.lower() in names or re.match(r"\s+(Inc|LLC|Corp|Co|Group|Company)\b", flat[m.end():]):
                    continue  # humanizer leaves proper names alone
            hits.append(w)
        if hits:
            words = sorted({h.lower().strip(", ") for h in hits})
            out.append("%s x%d (%s)" % (label, len(hits), ", ".join(words[:6])))
    return out


def lint_text(name, text, public, raw=None):
    fails, warns = [], []
    flat = " ".join(text.split())
    hid = hidden_report(raw if raw is not None else text)
    if "invisible" in hid:
        fails.append("invisible characters %s x%d (run: joblayers.py clean <file> -w)" % hid["invisible"])
    if "look-alike letters" in hid:
        fails.append("words mixing Latin with Greek, Cyrillic or fullwidth look-alikes %s x%d" % hid["look-alike letters"])
    if "odd spaces" in hid:
        warns.append("odd spaces %s x%d (look like spaces; clean turns them into plain spaces)" % hid["odd spaces"])
    tells = ai_tells(text)
    if tells:
        warns.append("AI-writing tells (humanizer; rewrite in the writer's voice, facts unchanged): " + "; ".join(tells))
    if "—" in text:
        fails.append("em dashes: %d" % text.count("—"))
    if re.search(r"(?<![<!-])--(?![->])", text):
        fails.append("double hyphens: %d" % len(re.findall(r"(?<![<!-])--(?![->])", text)))
    if "–" in text:
        warns.append("en dashes: %d (runs keep 0)" % text.count("–"))
    ret = [s for s in retired_strings() if s.lower() in flat.lower()]
    if "full-time" in ret and not re.search(r"full-time(?![^.]{0,80}?\b(roles?|positions?|opportunit\w*|jobs?|work)\b)", flat, re.I):
        ret.remove("full-time")  # "open to full-time roles" is fine; the rule is about calling a past job full-time
    if ret:
        fails.append("banned strings (config/rules.json): %s" % ret)
    for rule in RULES.get("fail_patterns", []):  # your own wording rules (config/rules.json)
        try:
            rx = re.compile(rule["pattern"], 0 if rule.get("case_sensitive") else re.I)
        except (KeyError, TypeError, re.error) as e:
            warns.append("bad fail_patterns entry in config/rules.json: %s" % e)
            continue
        if rx.search(flat):
            fails.append("%s: %s" % (rule.get("message", "matches " + rule["pattern"]), snips(rx, flat, 1)))
    yrs = re.compile(r"\b\d+\s*\+?\s*(years?|yrs)\b(\s+of)?\s+(\w+\s+){0,2}experience\b", re.I)
    if RULES.get("ban_years_of_experience_count", False) and yrs.search(flat):
        fails.append("years-of-experience count: %s" % snips(yrs, flat, 1))
    if public and RULES.get("hide_work_authorization_on_public_pages", True):
        v = snips(re.compile(r"\b(OPT|EAD|H-?1B|visa|sponsorship|work authori[sz]ation)\b"), flat, 2, 80)
        if v:
            warns.append("visa or work-authorization text on a public page (never volunteer it): %s" % v)
        if re.search(r"\b(EAD|OPT)\b[^.]{0,40}\b(20\d\d|expires?|valid (to|until|through))\b", flat):
            fails.append("EAD or OPT timing on a public page")
    if os.path.basename(str(name)).lower() == "answers.md":
        # private form notes: numeric form fields and notes on skills you lack are allowed here
        warns += ["answers file: " + f for f in fails if f.startswith(("retired", "years-of-experience"))]
        fails = [f for f in fails if not f.startswith(("retired", "years-of-experience"))]
    print("== %s (%d characters)" % (name, len(text)))
    for f in fails:
        print("FAIL " + f)
    for w in warns:
        print("WARN " + w)
    if not fails and not warns:
        print("PASS all rule checks")
    return not fails


def cmd_lint(a):
    ok = True
    for src in a.targets:
        if re.match(r"https?://", src):
            s, b = http(src, accept="text/html, text/plain")
            if s != 200:
                print("== %s\nFAIL could not fetch (http %s)" % (src, s))
                ok = False
                continue
            raw = b.decode("utf-8", "replace")
            text = html_text(raw) if "<" in raw[:2000] and "</" in raw else raw
            ok &= lint_text(src, text, public=not a.private, raw=raw)
            continue
        if src.lower().endswith(".docx"):
            with zipfile.ZipFile(src) as z:
                xml = z.read("word/document.xml").decode("utf-8", "replace")
            raw = xml.lstrip("\ufeff")
            text = html_text(re.sub(r"</w:p>", "\n", xml))
        elif src.lower().endswith(".pdf"):
            print("== %s\nuse resume/templates/check.py for PDFs" % src)
            continue
        else:
            raw = open(src, encoding="utf-8", errors="replace").read().lstrip("\ufeff")
            text = html_text(raw) if src.lower().endswith((".html", ".htm")) else raw
        ok &= lint_text(src, text, public=a.public, raw=raw)
    sys.exit(0 if ok else 1)


DOCX_TEXT_PARTS = re.compile(r"^word/(document|header\d*|footer\d*|footnotes|endnotes|comments)\.xml$")


def cmd_clean(a):
    """Report (default) or remove invisible characters and odd spaces. Text files are rewritten with a .bak copy;
    .docx files keep every zip entry and only the text parts change. Fonts, layout and wording stay as they are."""
    total = 0
    for src in a.targets:
        low = src.lower()
        if low.endswith(".pdf"):
            print("== %s\nskip: PDFs are exported from the .docx; clean the .docx and export again" % src)
            continue
        if low.endswith(".docx"):
            with zipfile.ZipFile(src) as z:
                items = [(i, z.read(i.filename)) for i in z.infolist()]
            removed = replaced = 0
            new = []
            for info, data in items:
                if DOCX_TEXT_PARTS.match(info.filename):
                    s = data.decode("utf-8")
                    s2, r1, r2 = scrub_hidden(s)
                    removed += r1
                    replaced += r2
                    data = s2.encode("utf-8")
                new.append((info, data))
            print("== %s\n%s invisible %d, odd spaces %d" % (src, "removed" if a.write else "found", removed, replaced))
            total += removed + replaced
            if a.write and (removed or replaced):
                shutil.copy2(src, src + ".bak")
                tmp = src + ".tmp"
                with zipfile.ZipFile(tmp, "w") as z:
                    for info, data in new:
                        z.writestr(info, data, compress_type=info.compress_type)
                os.replace(tmp, src)
                print("wrote %s (backup %s.bak)" % (src, src))
            continue
        raw = open(src, encoding="utf-8", errors="replace").read()
        s2, r1, r2 = scrub_hidden(raw)
        print("== %s\n%s invisible %d, odd spaces %d" % (src, "removed" if a.write else "found", r1, r2))
        total += r1 + r2
        if a.write and (r1 or r2):
            shutil.copy2(src, src + ".bak")
            with open(src, "w", encoding="utf-8") as f:
                f.write(s2)
            print("wrote %s (backup %s.bak)" % (src, src))
    if total and not a.write:
        print("\nnothing changed; add -w to clean")
    sys.exit(1 if total and not a.write else 0)


EXPORT_DEFAULTS = {"folder": "~/Desktop/JOBS/{company} {role}", "resume_name": "Resume.pdf",
                   "letter_name": "Cover_Letter.pdf"}


def _safe_part(v, limit=80):
    """A company, role or req value (trimmed to limit) or a file name made safe for the file system."""
    v = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", " ", v or "")
    v = re.sub(r"\s+", " ", v).strip(" .")
    return v[:limit] if limit else v


def _fill(pattern, fields):
    try:
        out = pattern.format(**fields)
    except KeyError as e:
        raise SystemExit("export: unknown placeholder {%s}; use {company}, {role} or {req}" % e.args[0])
    if "{req}" in pattern and not fields["req"]:
        raise SystemExit("export: the pattern uses {req}; pass it with -q")
    return out


def cmd_export(a):
    """Copy the finished PDFs out of a build folder into <folder>/<name>, check the copies byte for byte,
    and never overwrite a different file unless -R is given (the old one is kept as "(previous)")."""
    cfg = dict(EXPORT_DEFAULTS)
    cfg.update({k: v for k, v in (RULES.get("resume_export") or {}).items() if not k.startswith("_") and v})
    fields = {"company": _safe_part(a.company), "role": _safe_part(a.role), "req": _safe_part(a.req)}
    if not fields["company"] or not fields["role"]:
        raise SystemExit("export: pass the employer with -c and the job title with -r")
    folder = os.path.expanduser(_fill(a.to or cfg["folder"], fields))
    if os.path.isdir(a.source):
        pairs = [(os.path.join(a.source, "resume.pdf"), cfg["resume_name"]),
                 (os.path.join(a.source, "cover_letter.pdf"), cfg["letter_name"])]
        if not os.path.isfile(pairs[0][0]):
            raise SystemExit("export: no resume.pdf in %s; export the PDF first" % a.source)
        pairs = [p for p in pairs if os.path.isfile(p[0])]
    elif os.path.isfile(a.source):
        stem = os.path.splitext(cfg["resume_name"])[0]
        pairs = [(a.source, stem + os.path.splitext(a.source)[1])]
    else:
        raise SystemExit("export: %s not found" % a.source)
    os.makedirs(folder, exist_ok=True)
    bad = 0
    for src, name_pattern in pairs:
        name = _safe_part(_fill(name_pattern, fields), limit=0)
        dst = os.path.join(folder, name)
        if os.path.exists(dst):
            if filecmp.cmp(src, dst, shallow=False):
                print("already saved: %s" % dst)
                continue
            if not a.replace:
                print("NOT SAVED: a different %s is already in %s. If this is a rebuild for the same posting, "
                      "add -R (the old file is kept as \"(previous)\")." % (name, folder))
                bad += 1
                continue
            stem, ext = os.path.splitext(dst)
            os.replace(dst, "%s (previous)%s" % (stem, ext))
        tmp = dst + ".part"
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)
        if filecmp.cmp(src, dst, shallow=False):
            print("saved: %s" % dst)
        else:
            print("FAILED: %s does not match %s" % (dst, src))
            bad += 1
    sys.exit(1 if bad else 0)


def cmd_h1b(a):
    cache = _load(H1B_CACHE, {})
    for nm in a.names:
        if a.refresh:
            cache.pop(nm.strip().lower(), None)
        r = h1b_lookup(nm, cache)
        print("%s: %s" % (nm, h1b_line(r)))
        for s in (r or {}).get("sample", []):
            print("    " + s)
    _save(H1B_CACHE, cache)


# ----------------------------------------------------------------------------- stuck (RERUN)

RERUN_DIR = os.path.join(ROOT, "handoff", "rerun")
LEDGER = os.path.join(RERUN_DIR, "ledger.csv")
WORKLIST = os.path.join(RERUN_DIR, "worklist.md")
LEDGER_COLS = ["key", "company", "role", "req_id", "applied", "fit", "posting_url", "status_link", "posting_status",
               "posting_checked", "mail_checked", "portal_status", "portal_checked", "contact_name", "contact_email",
               "contact_source", "followup1_date", "followup2_date", "outcome", "outcome_date", "notes"]
MON3 = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
MON_RX = r"\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+(\d{1,2})\b"
APPLIED_RX = re.compile(r"\b(?:APPLIED|Applied)\b[^.;]{0,45}?" + MON_RX)
SKIP_TAGS = [("rejected", re.compile(r"\bREJECTED\b")), ("req cancelled", re.compile(r"REQ CANCELLED")),
             ("fully closed", re.compile(r"FULLY CLOSED")), ("not applied", re.compile(r"\bnot (re)?applied\b")),
             ("unconfirmed", re.compile(r"unconfirmed", re.I))]
PROGRESS_RX = re.compile(r"MOVED FORWARD|passed the [\w -]{0,40}screen|INTERVIEW")
PORTALS = [(r"governmentjobs", "governmentjobs.com/Applications/Index (sign in)"),
           (r"myworkdayjobs|\bWorkday\b", "employer's Workday site (Sign In, then Candidate Home)"),
           (r"icims|iCIMS", "employer's iCIMS dashboard (sign in on its careers site)"),
           (r"dayforce|Dayforce", "Dayforce candidate portal (sign in, My Applications)"),
           (r"successfactors|SuccessFactors", "SuccessFactors career site (sign in, My Applications)"),
           (r"oraclecloud|\bOracle\b", "Oracle candidate experience (sign in with the mailed code)"),
           (r"workforcenow|\bADP\b", "ADP Workforce Now recruiting page (sign in)"),
           (r"jobvite|Jobvite", "Jobvite has no candidate page; reply to the confirmation mail"),
           (r"taleo|Taleo", "Taleo (sign in, My Jobpage)"),
           (r"lever\.co|\bLever\b", "Lever has no status page"),
           (r"ashbyhq|\bAshby\b", "Ashby has no candidate page"),
           (r"joinhandshake|Handshake", "Handshake (Applications tab)")]


def profile_lines():
    try:
        return open(PROFILE, encoding="utf-8").read().splitlines()
    except Exception:
        return []


def _mdate(mon, day, today):
    m = MON3.index(mon[:3].title()) + 1
    d = datetime(today.year, m, int(day)).date()
    return datetime(today.year - 1, m, int(day)).date() if d > today + timedelta(days=2) else d


def _company_role(head):
    """'Acme (Acme Holdings, Inc.), Junior Business Analyst' -> (company, role): split at the first comma outside ()."""
    depth = 0
    for i, ch in enumerate(head):
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            return head[:i].strip(), head[i + 1:].strip()
    return head.strip(), ""


def _clean_role(role, req):
    """Drop req, job-number and location pieces: 'Business Analyst I, Store Operations, 2026-123456, Austin TX' -> first two."""
    role = re.sub(r"\s*\((?:job|Job|req|Req|REQ)\b[^)]*\)", "", role)
    if req and len(req) >= 4:
        role = re.sub(r"\s*\b" + re.escape(req) + r"\b", "", role)
    segs, depth, cur = [], 0, ""
    for ch in role:
        depth += ch == "("
        depth -= ch == ")"
        if ch == "," and depth == 0:
            segs.append(cur.strip())
            cur = ""
        else:
            cur += ch
    segs.append(cur.strip())
    keep = segs[:1]
    for s in segs[1:]:
        if (req and req in s) or re.match(r"(?i)(req|job|job id|ref|id)\b", s) or re.search(r"\b[A-Z]{2}\b(\s*\(|$)", s) \
                or re.search(r"(?i)\bremote\b|\bhybrid\b|on ?site|\bonsite\b|office", s) or re.search(r"\d{4,}", s):
            continue
        keep.append(s)
    return ", ".join(x for x in keep if x).strip(" ,")


def _req(head):
    rxs = [r"\b(?:[Rr]eq(?:uisition)?|REQ)\s*#?\s*[-_]?([A-Za-z]{0,4}[-_]?\d[\w-]*)",
           r"\b(?:Job ID|job|Job|Ref)\s*#?\s*(\d[\w-]*)",
           r"\b(J-\d{3,}|JR-?\d{4,}|R[-_]?\d{4,}[\w-]*|WD\d{5,}|REF\d+\w*|\d{4}-\d{3,})\b",
           r"(?<![\w$,.-])(\d{5,})\b"]
    for rx in rxs:
        m = re.search(rx, head)
        if m:
            return m.group(1).strip("-_.,")
    return ""


def _fit(text):
    """Fit score in an ACTIVE entry: the RESUME chat's score first (it read the full posting), then any other."""
    for rx, src in ((r"\bRESUME (?:chat )?scored (?:about )?(\d{2})\b", "RESUME"),
                    (r"built the resume[^(.]{0,60}\((?:fit )?(?:about )?(\d{2})\b", "RESUME"),
                    (r"\b[Ff]it:? (?:about )?(\d{2})\b", "fit"),
                    (r"\b[Ss]core[ds]?:? (?:about )?(\d{2})\b", "scored")):
        m = re.search(rx, text)
        if m:
            return int(m.group(1)), src
    return None, ""


def _sponsor(text, head):
    """Sponsorship strength from the entry's own H-1B line ("H-1B: 120 LCAs"); empty when needs_sponsorship is false."""
    if not NEEDS_SPONSOR:
        return ""
    if re.search(r"\[OPT runway\]|OPT-only|never filed", text):
        return "weak"
    if re.search(r"\bUniversity\b|cap-exempt|National Laboratory", head + " " + text[:400]):
        return "strong"
    n = [int(x.replace(",", "")) for x in re.findall(r"(\d[\d,]*) LCAs?\b", text)]
    if not n:
        return "thin" if re.search(r"[Tt]hin sponsor", text) else "?"
    top = max(n)
    return "strong" if top >= 50 else "medium" if top >= 10 else "thin" if top >= 1 else "weak"


def _portal(text):
    for rx, label in PORTALS:
        if re.search(rx, text):
            return label
    return ""


def _urls(text):
    return [u.rstrip(".,;)") for u in re.findall(r"https?://[^\s)>\]\"'*]+", text) if "h1bdata" not in u]


def active_entries(today):
    """Every application entry in profile.md ACTIVE; lines joined with ' · ' hold several short entries."""
    lines = profile_lines()
    try:
        start = next(i for i, l in enumerate(lines) if l.startswith("### ACTIVE"))
    except StopIteration:
        return []
    out = []
    for i in range(start + 1, len(lines)):
        line = lines[i]
        if line.startswith("### "):
            break
        if not line.startswith("- **"):
            continue
        body = line[2:]
        parts = body.split(" · ") if body.count(" · ") >= 2 and not APPLIED_RX.search(body) else [body]
        for p in parts:
            m = re.match(r"\*\*(.+?)\*\*", p.strip())
            if not m:
                continue
            head = m.group(1).strip().rstrip(".")
            co, role = _company_role(head)
            role = _clean_role(role, _req(head))
            e = {"line": i + 1, "text": p, "head": head, "company": co, "role": role, "req": _req(head),
                 "applied": None, "skip": "", "progress": bool(PROGRESS_RX.search(p)), "source": "ACTIVE"}
            am = APPLIED_RX.search(p)
            if not am and len(parts) > 1:
                am = re.search(r"\(\s*" + MON_RX, p)
            if am:
                e["applied"] = _mdate(am.group(1), am.group(2), today)
            for tag, rx in SKIP_TAGS:
                if rx.search(p):
                    e["skip"] = tag
                    break
            e["fit"], e["fit_src"] = _fit(p)
            rm = re.search(r"\bRUN (?:scored )?(?:about )?(\d{2})\b", p)
            e["run"] = int(rm.group(1)) if rm else None
            e["sponsor"] = _sponsor(p, head)
            urls = _urls(p)
            e["url"] = urls[-1] if urls else ""
            e["portal"] = _portal(p)
            out.append(e)
    return out


def _ckey(s):
    return norm(re.sub(r"\(.*?\)", "", s or ""))[:6]


def _words(s):
    return {w for w in re.findall(r"[a-z]{3,}", (s or "").lower()) if w not in ("analyst", "the", "and", "for", "with")}


def _digits(s):
    d = re.sub(r"\D", "", s or "")
    return d if len(d) >= 3 else ""


OUTCOME_COLS = ["date_applied", "company", "req_id", "title", "score", "sponsor_evidence", "status", "notes"]


def load_outcomes():
    """resume/outcomes.csv (optional). Columns read: date_applied (YYYY-MM-DD), company, req_id, title, score,
    sponsor_evidence, status ("applied" for a sent application) and notes. Missing columns count as empty."""
    try:
        import csv
        with open(OUTCOMES, encoding="utf-8") as f:
            return [dict({c: "" for c in OUTCOME_COLS}, **{k: (v or "") for k, v in r.items() if k}) for r in csv.DictReader(f)]
    except Exception:
        return []


def _tnorm(s):
    return norm(re.sub(r"\(.*?\)", "", s or ""))


def _outcome_match(e, rows):
    best = None
    for r in rows:
        if _ckey(r["company"]) != _ckey(e["company"]):
            continue
        d, ed = _digits(r["req_id"]), _digits(e["req"])
        if d and d in re.sub(r"\D", " ", e["text"]).split():
            return r
        a, b = _tnorm(r["title"]), _tnorm(e["role"] or e["head"])
        same_day = False
        try:
            same_day = bool(e["applied"]) and abs((datetime.strptime(r["date_applied"], "%Y-%m-%d").date() - e["applied"]).days) <= 1
        except (ValueError, TypeError):
            pass
        if d and ed and d != ed:
            if same_day and len(a) >= 6 and (a in b or b in a):
                return r  # same application under another ID (a public job number vs the employer's internal req)
            continue
        if best is None and (len(_words(r["title"]) & _words(e["role"] or e["head"])) >= 2 or (len(a) >= 6 and len(b) >= 6 and (a in b or b in a))
                             or (same_day and (_words(r["title"]) & _words(e["role"] or e["head"]) or not r["title"]))):
            best = r
    return best


def outcomes_only(entries, rows, today):
    """Applications marked 'applied' in resume/outcomes.csv that profile.md ACTIVE does not list."""
    lines = profile_lines()
    text = "\n".join(lines)
    rs, re_ = text.find("### Rejected"), text.find("\n### ", text.find("### Rejected") + 5)
    rejected_sec = text[rs:re_] if rs >= 0 else ""
    out = []
    for r in rows:
        if (r.get("status") or "").strip() != "applied" or not r.get("date_applied"):
            continue
        if any(_outcome_match(e, [r]) for e in entries):
            continue
        co = re.sub(r"\s*\(.*$", "", r["company"]).strip()
        title = r["title"]
        dead = False
        if co and title and re.search(re.escape(co) + r"[^.\n]{0,4}" + re.escape(title.split(",")[0][:25]), rejected_sec, re.I):
            dead = True
        url, ln = "", 0
        for m in re.finditer(re.escape(co), text):
            win = text[m.start(): m.start() + 1200]
            cut = re.search(r" - \*\*| - Skipped|\*\*\[|\*\*APPLIED|\n", win[5:])
            win = win[: cut.start() + 5] if cut else win
            if re.search(r"\bREJECTED\b", win):
                dead = True
            u = _urls(win)
            if u and not url:
                url, ln = u[0], text.count("\n", 0, m.start()) + 1
        try:
            applied = datetime.strptime(r["date_applied"], "%Y-%m-%d").date()
        except ValueError:
            continue
        score = int(r["score"]) if (r.get("score") or "").isdigit() else None
        req = r.get("req_id", "")
        req = "" if re.search(r"(?i)not in|unverified|none|\s", req) else req
        out.append({"line": ln, "text": r.get("notes", ""), "head": "%s, %s" % (co, title), "company": co, "role": title,
                    "req": req, "applied": applied, "skip": "rejected" if dead else "",
                    "progress": False, "fit": score, "fit_src": "outcomes.csv", "run": None,
                    "sponsor": _sponsor(r.get("sponsor_evidence", ""), co), "url": url,
                    "portal": _portal(r.get("notes", "") + " " + url), "source": "outcomes.csv only"})
    return out


def ledger_key(company, req, role):
    co = "-".join(re.findall(r"[a-z0-9]+", re.sub(r"\(.*?\)", "", company).lower())[:4])
    tail = "-".join(re.findall(r"[a-z0-9]+", req.lower())) if req and not re.search(r"\s", req.strip()) else \
        "-".join(re.findall(r"[a-z0-9]+", role.lower())[:3])
    return (co + "-" + tail).strip("-")


def load_ledger():
    import csv
    if not os.path.exists(LEDGER):
        return []
    return [dict({c: "" for c in LEDGER_COLS}, **{k: (v or "") for k, v in r.items() if k}) for r in csv.DictReader(open(LEDGER, encoding="utf-8"))]


def save_ledger(rows):
    import csv
    os.makedirs(RERUN_DIR, exist_ok=True)
    tmp = LEDGER + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_COLS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow(r)
    os.replace(tmp, LEDGER)


def _ledger_row(e, ledger):
    k = ledger_key(e["company"], e["req"], e["role"])
    for r in ledger:
        if r["key"] == k:
            return r
        if r["req_id"] and _digits(r["req_id"]) and _digits(r["req_id"]) == _digits(e["req"]) and _ckey(r["company"]) == _ckey(e["company"]):
            return r
        if _ckey(r["company"]) == _ckey(e["company"]) and norm(r["role"]) and norm(r["role"]) == norm(e["role"]):
            return r
        if _ckey(r["company"]) == _ckey(e["company"]) and e["applied"] and r["applied"] == e["applied"].isoformat() \
                and not (_digits(r["req_id"]) and _digits(e["req"]) and _digits(r["req_id"]) != _digits(e["req"])):
            return r
    return None


def _bdays(a, b):
    """Weekdays after a, up to and including b."""
    n, d = 0, a
    while d < b:
        d += timedelta(days=1)
        n += d.weekday() < 5
    return n


def _d(s):
    try:
        return datetime.strptime((s or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def rank_points(c):
    pts = c["fit"] or 0
    pts += 3 if c["age"] <= 45 else 1 if c["age"] <= 75 else -2
    pts += {"OPEN": 5, "CLOSED": -4}.get(c["posting"], 0)
    pts += 4 if c["contact"] else 0
    pts += {"strong": 3, "medium": 1, "thin": -1, "weak": -3}.get(c["sponsor"], 0)
    pts += 2 if c["progress"] else 0
    return pts


def write_worklist(ledger, today):
    """handoff/rerun/worklist.md from the ledger, in four groups, each sorted by rank."""
    groups = {"portal": [], "followup": [], "waiting": [], "closed": []}
    for r in ledger:
        name = "**%s, %s%s**" % (re.sub(r"\s*\(.*?\)", "", r["company"]), r["role"], " (%s)" % r["req_id"] if r["req_id"] else "")
        applied = _d(r["applied"])
        age = (today - applied).days if applied else 0
        fit = int(r["fit"]) if r["fit"].isdigit() else 0
        has_contact = bool(r["contact_name"] or r["contact_email"])
        pts = rank_points({"fit": fit, "age": age, "posting": r["posting_status"], "contact": has_contact, "sponsor": "", "progress": bool(r["portal_status"])})
        f1, f2 = _d(r["followup1_date"]), _d(r["followup2_date"])
        posting = (r["posting_status"] or "unknown").lower()
        if r["outcome"]:
            groups["closed"].append((0, "%s: %s %s. %s" % (name, r["outcome"], r["outcome_date"], r["notes"][:140])))
            continue
        contact = "%s, %s (%s)" % (r["contact_name"] or "name unknown", r["contact_email"] or "no address", r["contact_source"] or "source not recorded") \
            if has_contact else "none yet"
        if f2:
            left = 14 - (today - f2).days
            groups["waiting"].append((-left, "%s: 2nd follow-up sent %s (%d days ago). %s" % (
                name, r["followup2_date"], (today - f2).days, "Close as ghosted now." if left <= 0 else "Ghosted in %d days if no reply." % left)))
        elif f1:
            bd = _bdays(f1, today)
            groups["waiting" if bd < 10 else "followup"].append((pts, "%s: 1st follow-up sent %s (%d business days ago). %s" % (
                name, r["followup1_date"], bd, "2nd follow-up due." if bd >= 10 else "2nd due after 10 business days.")))
        elif r["portal_status"] and re.search(r"review|submitted|consider|process|screen|received|active|hiring manager", r["portal_status"], re.I):
            groups["followup"].append((pts, "%s: portal says \"%s\" (%s). %d days since applying, fit %s, posting %s. Contact: %s." % (
                name, r["portal_status"], r["portal_checked"] or "date?", age, r["fit"] or "?", posting, contact)))
        elif re.match(r"(?i)(lever|jazzhr|ashby|jobvite)[^.]*no (status|candidate)", r["status_link"]):
            groups["portal"].append((pts - 100, "%s: %d days, fit %s, posting %s. %s. Your call: follow up or drop." % (
                name, age, r["fit"] or "?", posting, r["status_link"].rstrip("."))))
        else:
            groups["portal"].append((pts, "%s: %d days, fit %s, posting %s. Check: %s%s" % (
                name, age, r["fit"] or "?", posting, r["status_link"] or "(no status link yet)",
                (". Last seen: " + r["portal_status"]) if r["portal_status"] else "")))
    titles = [("portal", "Needs your portal check"), ("followup", "Ready for a follow-up"),
              ("waiting", "Waiting on a reply"), ("closed", "Closed")]
    out = ["# RERUN worklist, %s" % today.isoformat(), "",
           "Built by `python3 -I tools/joblayers.py stuck -o` from handoff/rerun/ledger.csv. The ledger is the record; this file is rebuilt every session.", ""]
    for k, ttl in titles:
        items = [x for _, x in sorted(groups[k], key=lambda p: -p[0])]
        out += ["## %s (%d)" % (ttl, len(items)), ""] + (["%d. %s" % (i, x) for i, x in enumerate(items, 1)] or ["None."]) + [""]
    os.makedirs(RERUN_DIR, exist_ok=True)
    with open(WORKLIST, "w", encoding="utf-8") as f:
        f.write("\n".join(out))
    print("wrote %s" % os.path.relpath(WORKLIST, ROOT))


def cmd_stuck(a):
    today = datetime.now().date()
    entries = active_entries(today)
    rows = load_outcomes()
    for e in entries:
        o = _outcome_match(e, rows)
        if o and e["fit"] is None and (o.get("score") or "").isdigit():
            e["fit"], e["fit_src"] = int(o["score"]), "outcomes.csv"
        if o and not e["req"] and o.get("req_id") and not re.search(r"\s|unverified|none|not in", o["req_id"], re.I):
            e["req"] = o["req_id"]
    entries += outcomes_only(entries, rows, today)
    ledger = load_ledger()
    skipped = {}
    cands, soon, unscored = [], [], []
    for e in entries:
        if not e["applied"]:
            continue
        age = (today - e["applied"]).days
        lr = _ledger_row(e, ledger)
        if e["skip"]:
            skipped[e["skip"]] = skipped.get(e["skip"], 0) + 1
            continue
        if lr and lr["outcome"]:
            skipped["closed in ledger"] = skipped.get("closed in ledger", 0) + 1
            continue
        e.update(age=age, ledger=lr, contact=bool(lr and (lr["contact_email"] or lr["contact_name"])),
                 posting=(lr["posting_status"] if lr else "") or "?")
        if e["fit"] is None:
            if age >= a.days:
                unscored.append(e)
            continue
        if e["fit"] < a.min_fit:
            continue
        if age >= a.days:
            cands.append(e)
        elif age >= a.days - 7:
            soon.append(e)
    if a.live:
        li_last = 0.0
        for c in cands:
            url = (c["ledger"] or {}).get("posting_url") or c["url"]
            if not url:
                continue
            if "linkedin.com" in url:
                time.sleep(max(0, 2.0 - (time.time() - li_last)))
                li_last = time.time()
            r = fetch_posting(url)
            c["posting"] = {True: "OPEN", False: "CLOSED", None: "UNKNOWN"}[r["open"]]
            c["live_note"] = "; ".join(x for x in (r.get("applicants"), r.get("note"), "http %s" % r["status"] if r["status"] not in (200, None) else "") if x)
    for c in cands:
        c["points"] = rank_points(c)
    cands.sort(key=lambda c: (-c["points"], -c["age"]))
    print("STUCK as of %s: applied %d+ days ago, fit %d+, no rejection, not closed in the ledger: %d" % (today, a.days, a.min_fit, len(cands)))
    print("rank = fit, +3 if 21 to 45 days (+1 to 75, -2 older), +5 open / -4 closed posting, +4 known contact, "
          + ("+3 strong / +1 medium / -1 thin / -3 weak sponsorship, " if NEEDS_SPONSOR else "")
          + "+2 if a human moved it forward\n")
    print("  # pts fit days posting  sponsor contact ledger | employer | role | req | applied | where")
    for i, c in enumerate(cands, 1):
        where = "profile.md line %d" % c["line"] if c["source"] == "ACTIVE" else "%s%s" % (c["source"], ", profile.md line %d" % c["line"] if c["line"] else "")
        print("%3d %3d %3d %4d %-8s %-7s %-7s %-6s | %s | %s | %s | %s | %s" % (
            i, c["points"], c["fit"], c["age"], c["posting"][:8], c["sponsor"] or "-", "yes" if c["contact"] else "no",
            "in" if c["ledger"] else "NEW", c["company"][:44], (c["role"] or "?")[:56], c["req"] or "-", c["applied"].isoformat(), where))
        url = (c["ledger"] or {}).get("posting_url") or c["url"]
        extra = [x for x in ("posting " + url if url else "no posting link on file", c.get("live_note"),
                             "status: " + ((c["ledger"] or {}).get("status_link") or c["portal"] or "portal unknown"),
                             "moved forward or passed a screen" if c["progress"] else "", "fit from " + c["fit_src"],
                             "RUN %s" % c["run"] if c["run"] and c["run"] != c["fit"] else "") if x]
        print("        " + " | ".join(extra))
    if soon:
        print("\nComing up (fit %d+, %d to %d days old; they qualify on the date shown):" % (a.min_fit, a.days - 7, a.days - 1))
        for e in sorted(soon, key=lambda e: e["applied"]):
            print("    %s %s, %s (%s), fit %d, applied %s" % ((e["applied"] + timedelta(days=a.days)).strftime("%b %d"), e["company"][:40],
                                                         (e["role"] or "?")[:50], e["req"] or "-", e["fit"], e["applied"]))
    if unscored:
        print("\n%d more are %d+ days old with no fit score on file%s" % (len(unscored), a.days, ":" if a.unscored else " (list them with -u)."))
        if a.unscored:
            for e in sorted(unscored, key=lambda e: e["applied"]):
                print("    %s, %s | applied %s | profile.md line %s" % (e["company"][:44], (e["role"] or "?")[:50], e["applied"], e["line"]))
    if skipped:
        print("\nLeft out: " + ", ".join("%s %d" % kv for kv in sorted(skipped.items())))
    if a.write:
        added = 0
        for c in cands:
            lr = c["ledger"]
            if lr is None:
                lr = {k: "" for k in LEDGER_COLS}
                lr.update(key=ledger_key(c["company"], c["req"], c["role"]), company=c["company"], role=c["role"], req_id=c["req"],
                          applied=c["applied"].isoformat(), fit=str(c["fit"]), posting_url=c["url"],
                          status_link=("hint: " + c["portal"]) if c["portal"] else "",
                          notes="added by stuck %s (%s%s%s)" % (today, c["source"], ", line %d" % c["line"] if c["line"] else "",
                                                          "; sponsorship " + c["sponsor"] if c["sponsor"] else ""))
                ledger.append(lr)
                c["ledger"] = lr
                added += 1
            if a.live and c["posting"] in ("OPEN", "CLOSED", "UNKNOWN"):
                lr["posting_status"], lr["posting_checked"] = c["posting"], today.isoformat()
        save_ledger(ledger)
        print("\nledger: %d new row(s) added, %d rows in all (%s)" % (added, len(ledger), os.path.relpath(LEDGER, ROOT)))
    if a.worklist:
        write_worklist(load_ledger() if not a.write else ledger, today)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("scan", help="sweep employer boards for new postings")
    s.add_argument("-H", "--hours", type=int, default=48, help="24 on weekdays, 48 on weekends (default 48)")
    s.add_argument("-A", "--ats", default="greenhouse,lever,ashby,workday,smartrecruiters")
    s.add_argument("-O", "--only", help="regex on employer name or board id (test one company)")
    s.add_argument("-L", "--limit", type=int, default=0, help="read at most N boards (testing)")
    s.add_argument("-F", "--full", action="store_true", help="also read boards skipped as empty or failing this week")
    s.add_argument("-a", "--all", action="store_true", help="show postings already seen in earlier scans")
    s.add_argument("-N", "--no-h1b", action="store_true")
    s.add_argument("-W", "--workers", type=int, default=0, help="parallel requests per ATS (default: built-in; use 2 or 3 after 429s)")
    s.add_argument("-R", "--retry", action="store_true", help="read only boards rate-limited (429) or unreachable in the last 24 hours")
    s.set_defaults(fn=cmd_scan)
    s = sub.add_parser("live", help="open or closed, plus duplicate check")
    s.add_argument("urls", nargs="*")
    s.add_argument("-f", "--from", dest="from_file", help="read every URL in this file (a runs/ report)")
    s.add_argument("-a", "--active", action="store_true", help="check every URL in profile.md ACTIVE")
    s.add_argument("-n", "--no-dupes", action="store_true")
    s.set_defaults(fn=cmd_live)
    s = sub.add_parser("jd", help="fetch the full posting text")
    s.add_argument("url")
    s.add_argument("-o", "--out", help="write to this file (for example resume/builds/<Company>_<Req>/jd_source.md)")
    s.add_argument("-F", "--force", action="store_true")
    s.set_defaults(fn=cmd_jd)
    s = sub.add_parser("h1b", help="H-1B LCA filings on h1bdata.info")
    s.add_argument("names", nargs="+")
    s.add_argument("-r", "--refresh", action="store_true")
    s.set_defaults(fn=cmd_h1b)
    s = sub.add_parser("lint", help="rule checks on files, .docx or live pages")
    s.add_argument("targets", nargs="+")
    s.add_argument("-p", "--public", action="store_true", help="treat local files as public pages (visa checks)")
    s.add_argument("-P", "--private", action="store_true", help="treat URLs as private (skip visa checks)")
    s.set_defaults(fn=cmd_lint)
    s = sub.add_parser("clean", help="find or remove invisible characters and odd spaces (.md, .txt, .html, .docx)")
    s.add_argument("targets", nargs="+")
    s.add_argument("-w", "--write", action="store_true", help="change the files (default: report only)")
    s.set_defaults(fn=cmd_clean)
    s = sub.add_parser("export", help="save a finished resume and cover letter into a folder named for the job")
    s.add_argument("source", help="a build folder (copies resume.pdf and cover_letter.pdf) or one file")
    s.add_argument("-c", "--company", required=True, help="employer name as you want it in the folder name")
    s.add_argument("-r", "--role", required=True, help="job title as you want it in the folder name")
    s.add_argument("-q", "--req", default="", help="requisition or job ID, for patterns that use {req}")
    s.add_argument("-t", "--to", help="folder pattern for this one export (default: resume_export.folder in config/rules.json)")
    s.add_argument("-R", "--replace", action="store_true", help="replace a different file already there (the old one is kept as \"(previous)\")")
    s.set_defaults(fn=cmd_export)
    s = sub.add_parser("stuck", help="RERUN: applications 21+ days old with no reply, ranked for follow-up")
    s.add_argument("-d", "--days", type=int, default=21, help="minimum days since applying (default 21)")
    s.add_argument("-m", "--min-fit", type=int, default=70, help="minimum fit score (default 70)")
    s.add_argument("-l", "--live", action="store_true", help="check each posting link now (open or closed)")
    s.add_argument("-w", "--write", action="store_true", help="add new candidates to handoff/rerun/ledger.csv (with -l, also record posting status)")
    s.add_argument("-u", "--unscored", action="store_true", help="list old applications that have no fit score")
    s.add_argument("-o", "--worklist", action="store_true", help="rebuild handoff/rerun/worklist.md from the ledger")
    s.set_defaults(fn=cmd_stuck)
    a = ap.parse_args()
    if not getattr(a, "fn", None):
        ap.print_help()
        sys.exit(2)
    a.fn(a)


if __name__ == "__main__":
    main()
