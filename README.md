# Wolfpack-Admin

Small, self-contained command-line tools for working with NC State's public web
services. **Unofficial** — not an NC State product or service. MIT-licensed.

⚠️ Vibe coded for your agentic use

**Built for coding agents.** These tools are developed primarily for use by AI
coding agents (Claude Code, Codex, and similar) — and work equally well run by a
human at a terminal. Each is a single stdlib-only Python file with a documented,
importable API, so an agent can read it, invoke it, and compose it with no setup
and no third-party dependencies.

| Tool | What it answers |
|------|-----------------|
| [`class_search.py`](class_search.py) | What sections are offered this term, and how full are they *right now*? |
| [`course_catalog.py`](course_catalog.py) | What does a course require, what does it cover, and when is it usually offered? |
| [`postgrad_outcomes.py`](postgrad_outcomes.py) | Where do a program's graduates end up — salaries, employers, job titles? |
| [`sdc/`](sdc/README.md) | The SDC maker: a College of Engineering Salary Distribution Change form, filled and ready to sign, from a short text file (see [below](#sdc-the-sdc-maker)) |

## Requirements & getting started

**Python 3.8 or newer. Nothing else.** No `pip install`, no dependencies, no API
key, no account. Check what you have:

```
python --version
```

**Getting the files — cloning is recommended:**

```
git clone https://github.com/bmmcconn/Wolfpack-Admin.git
cd Wolfpack-Admin
python class_search.py EM --term "Fall 2026"
```

Then `git pull` now and again. **This matters more than it usually does** — see
below.

*No git installed?* Open the file you want, click **Raw**, and save it; each tool
is one self-contained file and will run from anywhere. Just know that a saved
copy is frozen at the moment you downloaded it.

### Keeping current

These tools read NC State's public web pages and parse what comes back. **When
those pages change, a tool breaks** — sometimes loudly with an error, sometimes
quietly by returning numbers that look reasonable and aren't. Fixes land here as
that happens.

A cloned copy picks them up with `git pull`. A file saved from Raw never will,
and gives you no signal that it has gone stale. There are deliberately no
tagged releases for this reason: with a tool that depends on someone else's
markup, a pinned version is a liability rather than a safeguard.

**[CHANGELOG.md](CHANGELOG.md) records what changed and when**, and flags the
changes that alter the numbers a tool returns. Worth a glance after a `git pull`
if you have saved output from an earlier run.

**Windows note.** If `python --version` opens the Microsoft Store or prints
nothing useful, you have Windows' placeholder rather than a real Python. Install
from [python.org](https://www.python.org/downloads/) (tick **"Add python.exe to
PATH"** during setup), then use the bundled launcher, which sidesteps the
placeholder entirely:

```
py class_search.py EM --term "Fall 2026"
```

If a plain `python` still misbehaves after installing, turn off the aliases at
**Settings → Apps → Advanced app settings → App execution aliases** (switch off
the `python.exe` and `python3.exe` entries).

**These tools read live public web pages** and write nothing anywhere. Re-run
them any time; there is no state to manage and nothing to uninstall.

## class_search.py

Query NC State **Class Search** (go.ncsu.edu/class_search) for term-specific
sections with **live availability** (seats available/capacity, plus derived
enrolled), meeting times, instructor, mode (on-campus vs. online), published-syllabus
status, and cross-listings. Pure Python standard library — no third-party
dependencies, no API key.

### Quick start

```
python class_search.py EM --term "Fall 2026"
python class_search.py EM 501 --term 2271         # one course (EM501, EM-501 work too)
python class_search.py "EM 501, ISE 543" EGR --term 2271    # codes and whole subjects
python class_search.py EM ISE --term "Fall 2026, Spring 2027"   # several, run at once
python class_search.py EM --term 2268 --summary --with-crosslists   # whole-class totals
python class_search.py EM --term 2268 --open-only
python class_search.py MAE --term 2268 --mode online
python class_search.py ISE --term 2268 --distance-ed             # all DE-coded sections
python class_search.py ISE --term 2268 --distance-ed --mode in-person   # synchronous DE
python class_search.py EM --term 2268 --json      # structured JSON (stamps pulled_at)
python class_search.py EM --term 2268 --csv       # one row per section (spreadsheet-ready)
python class_search.py EM --term 2268 --summary   # per-course: on-campus vs. online
python class_search.py --list-terms
python class_search.py --list-subjects --term 2268
```

A subject is required — Class Search will not return an entire term at once.
Give several subjects, course codes, or terms (comma-separated or repeated
`--term`) and the tool runs the queries concurrently, at most four at a time. A
subject or course with no sections in a term is a note, and the rest still
print. Without `--term`, the tool uses the term Class Search itself opens on
(`--list-terms` marks it `(default)`), and says so on stderr.

**Unpublished terms.** Class Search answers for terms its own term list doesn't
offer yet, and those sections are the registrar's draft (in November 2026, the
following Fall returned a full slate of courses with 0 enrolled). The tool checks
every term against the published list. For a term that isn't on it, the tool
warns on stderr, marks the output `!! UNPUBLISHED TERM`, and sets
`term_published` to false in `--json` and `--csv`.

### Term codes

A term code (`strm`) is `2` + the two-digit year + a season digit:

| Season   | Digit | Example (2026) |
|----------|-------|----------------|
| Spring   | 1     | 2261           |
| Summer 1 | 6     | 2266           |
| Summer 2 | 7     | 2267           |
| Fall     | 8     | 2268           |

Pass either the code (`--term 2268`) or a friendly string (`--term "Fall 2026"`).
A bare calendar year (`--term 2026`) is rejected as ambiguous.

### Reading the numbers

- Availability is **seats available / capacity** — seats *open*, not enrolled.
  `27/30` means 27 seats open, so 3 enrolled (enrolled = capacity - available).
- Counts are **live** and move daily until the term settles, so a saved pull is a
  point-in-time snapshot. `--json` stamps `pulled_at` and `--csv` stamps a
  `pulled` column, so repeated CSV pulls concatenate cleanly for tracking over time.
- **Cross-listed** listings are separate classes, each with its own class number
  and enrollment, so a per-subject total counts only the students enrolled under
  that prefix. A course's real size is the sum across every code in
  `also_listed_as` (one Fall 2026 course: 37 under one prefix + 4 under the
  other = 41). Earlier copies of this README said the opposite.
  `--with-crosslists` fetches the other listings and does that sum: the text
  output adds a "whole class" line, `--summary` gives one row per class, and
  `--json` adds `class_total` (added listings carry `crosslist_of`).
- Once a term ends, Class Search stops publishing seat counts. The tool then
  reports enrollment as not published (`null` in `--json`), never as 0/0.

### Online vs. distance ed — two different questions

A section can **meet in a room and still be distance-ed coded** (a synchronous DE
section: it meets at a scheduled time and remote students join). So the tool
reports both, and they don't always agree:

| Field | Means | Filter |
|-------|-------|--------|
| `mode` | how it *physically meets* — `online` / `in-person` | `--mode online` |
| `distance_ed` | how it is *coded* — DE tuition and reporting | `--distance-ed` |

`--summary` splits on `distance_ed`, because for enrollment reporting that's the
line that matters — a DE section meeting in a room belongs on the DE side of it.
`--distance-ed --mode in-person` isolates exactly those synchronous sections.

⚠️ **If you have used an earlier copy of this tool, re-check any on-campus vs.
online split you produced.** Mode was previously inferred from the location cell
alone, which classified synchronous DE sections as on-campus. In one department
that understated distance-ed enrollment by half. Departments whose DE sections
are all fully online were unaffected.

### Syllabus status (`SYL` / `NO-SYL`)

Class Search emits a syllabus link only for sections that actually have one
published, so the link's presence is a usable signal — but **only while a term
is in session**. Class Search shows no syllabus links at all before a term
starts or after it ends, so outside a session the flag is blank (`null` in
`--json`) rather than `NO-SYL`. ⚠️ **Cross-listed sections
are tracked separately**: a syllabus posted under one subject code does *not* mark
the other code's listing as having one. Check every prefix a course carries — see
the `also_listed_as` field.

### PowerShell note

Quote inequality arguments so the shell does not treat them as redirection:
`--ineq "<="`.

## course_catalog.py

Query NC State's **Course Catalog** (go.ncsu.edu/course_catalog), the
registrar's directory of courses, which doesn't change with the term: title,
credit hours, requisite text, the terms a course is typically offered, GEP
categories, cross- and dual-listings, the terms with sections currently
scheduled, and the description. It complements `class_search.py`, which lists
one term's sections and enrollment. Pure Python standard library — no
third-party dependencies, no API key.

### Quick start

```
python course_catalog.py NE 504                          # one course
python course_catalog.py NE 501 504 MAE 308              # several, across subjects
python course_catalog.py NE --career graduate --number 500-599 --brief
python course_catalog.py NE --number 520 --ineq "<="     # NE courses up to 520
python course_catalog.py --keyword "nuclear reactor"     # a phrase in descriptions
python course_catalog.py --keyword "reactor safety" --any
python course_catalog.py --gep HUM --brief               # a GEP category
python course_catalog.py NE 504 --descr                  # add the description
python course_catalog.py NE --json      # structured JSON (stamps pulled_at)
python course_catalog.py NE --csv       # one row per course (spreadsheet-ready)
python course_catalog.py --list-subjects
python course_catalog.py --list-geps
```

Course codes can be typed as they come: `NE 504`, `NE504`, `NE-504`, or a
pasted `"NE 504, MAE 308"`. A code the catalog doesn't have is reported, and the
rest still print.

### Reading the results

- ⚠️ **NC State's two catalogs can disagree on requisites.** The University
  Catalog (catalog.ncsu.edu) prints a dual-listed 400/500 course under both
  numbers with one shared requisite text, usually the 400-level offering's. This
  directory gives each offering its own: NE 501 here requires "NE 520, MA 401,
  and CSC 112", while the University Catalog's NE 501 entry shows "MA 401 and C-
  or better in NE 301". Say which source you quote.
- `requisites` is the registrar's text, verbatim, not a parsed rule.
- **Keyword search looks for one phrase, in course descriptions only**, whatever
  the registrar's page calls it. Titles aren't searched ("reactor" misses NE 502
  *Reactor Engineering*), and "reactor safety" finds nothing although ten
  descriptions contain both words. `--any` finds descriptions with any of the
  words.
- `same_course_as` names the other number of a dual-listed course (NE 401 for
  NE 501), which the registrar doesn't list as a cross-listing. A subject search
  finds it, even with `--career`; a keyword or GEP search can miss it.
- `scheduled_terms` lists the terms with sections on the schedule now. An empty
  list means none are scheduled yet, not that the course is gone.

### PowerShell note

Quote inequality arguments (`--ineq "<="`); a range (`--number 500-599`) needs
no quotes.

## postgrad_outcomes.py

Query NC State **Post-Graduate Employment** outcomes (University Data and
Analytics' Future Plans Survey / Survey of Recent Graduates) for one or more
academic programs: graduates, respondents, response rate, grad-school vs.
full-time-job counts, average and median starting salary, and — optionally — the
employers and job titles respondents reported. Public source, no login.

Everything it returns is **aggregate institutional data already published by the
university**; there are no student-level records.

### Quick start

```
python postgrad_outcomes.py -p "Engineering Management"          # one program
python postgrad_outcomes.py -p 14SCEMMR                          # by plan code
python postgrad_outcomes.py -p "Industrial Engineering"          # substring: pulls every match
python postgrad_outcomes.py --college 14 --all                   # every plan in a college
python postgrad_outcomes.py -p 14SCEMMR --titles                 # employers + job titles
python postgrad_outcomes.py -p 14SCEMMR --titles --csv           # ...spreadsheet-ready
python postgrad_outcomes.py -p 14SCEMMR --with-college           # + college total row
python postgrad_outcomes.py --list --college 14                  # plan codes and names
python postgrad_outcomes.py --list-colleges
```

`--level` selects `Seniors` (bachelor's), `Masters` (default), or `Doctoral`.

### Job titles

`--titles` returns one row per employed respondent — plan code, program, company,
job title — in long format, so it survives `--csv`/`--json` and concatenates
cleanly across programs. The source publishes exactly two fields here, company and
job title; there is no location, industry, or degree-relatedness data to be had.
Titles are respondent-entered and uncleaned (`Sr. Manager`, `Program Manager 2`),
so normalize before counting by category.

`--detail` additionally prints further-education rows, but only to the terminal —
use `--titles` when you need the data in a file.

### Reading the numbers

- **`Reporting Salary` is a count of respondents, not a dollar figure.** It is how
  many people reported a salary, which is usually smaller than the number employed.
- Salary cells read `*Data Unavailable` when too few responses exist to publish;
  those come back as empty, never `0`.
- **Check the base before quoting a median.** Response rates run near 50%, and for
  smaller programs a published median can rest on a handful of salaries. The
  respondent count is right there in the table — use it.
- **Duplicate plan names are real.** Several distinct plan codes share a name, and
  some names appear in more than one college, so a name substring can legitimately
  resolve to several rows. The tool pulls all matches and says so; use a plan code
  when you need exactly one.
- Job-title row counts should equal the summary's `Full Time Job` column — a free
  sanity check on any pull.

### When something goes wrong

- Columns are read by their header names, so a column the site adds can't shift
  the numbers; the tool names it in a note. If a column it needs disappears or is
  renamed, that program fails rather than printing blanks.
- A program that fails (a network error, a timeout, a changed layout, an error
  from the job-title endpoint) is named at the end and the run exits with code 1,
  so a partial pull never passes for a complete one. In `--json` a failed program
  appears with `"data": null` and an `"error"`.
- Each reply gets 10 s (`--timeout` changes it), with two retries for timeouts
  and server errors. If two programs in a row fail on network errors, the run
  stops and names the programs it didn't try.
- `--csv` output begins with a UTF-8 byte-order mark, so Excel shows dashes and
  accented characters correctly. In Python, read it with `encoding="utf-8-sig"`.

## sdc/: the SDC maker

For College of Engineering departments that file the Office of Research Administration's **Salary Distribution
Change (SDC)** form. Give it a person's salary, the amount to move onto a project over a window of whole months, and
their current funding lines; it works out the whole-dollar monthly split and fills the start and return-to-base forms
into one PDF, ready to sign. It also makes permanent moves, by amount or percent, and changes that set every line at
once. A companion reads WRS P3 payroll
reports to estimate each person's benefits rate.

Unlike the tools above, it lives in its own folder, works on your own files rather than public web pages, and needs
**Windows with Microsoft Word** (for the PDF) and **Python 3.11 or newer**. Its inputs and outputs hold salaries and
employee IDs: keep them outside your clone. Everything else is in [`sdc/README.md`](sdc/README.md).

## External tools

Related tools built by others. Each lives in its own repository and isn't held to
this repo's conventions (one file, standard library only, no account).

- **[Captioner](https://jbenhart44.github.io/captioner/)** (Jake Benhart): a Claude
  Code skill that adds a short caption under each picture in a PowerPoint deck and
  can draft screen-reader alt text, saving a new copy of the deck. Unlike the tools
  above, it needs Claude Code and sends slide images to Anthropic for processing, so
  read its "Where your data goes" notes before running it on decks with student work
  or other restricted content. Review the wording it writes; it doesn't certify
  accessibility conformance.

## License

MIT — see [LICENSE](LICENSE). Questions or issues: open an issue on this repo, or
reach me through my GitHub profile, [@bmmcconn](https://github.com/bmmcconn).
