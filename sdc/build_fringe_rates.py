#!/usr/bin/env python3
"""
build_fringe_rates.py - Each person's benefits (fringe) rate from WRS P3 reports, for the SDC maker.

Reads the latest P3 report ("Detailed Payroll Transactions by Project") for each project in the settings file, or the
P3 files given, and writes one CSV: for each person, their Regular Monthly Pay salary for the fiscal year (paid +
encumbered), the staff benefits charged with it, and the rate (benefits / salary).

  * Only "Regular Monthly Pay" lines count. Bonuses, retro pay, overloads, summer and graduate pay carry no
    benefits or odd ones.
  * A person's lines on one project are summed first: benefits can sit on one of two salary lines.
  * A project where the person's regular pay carries $0 in benefits is left out (their benefits are charged
    elsewhere). If no project carries them, the person gets no rate.
  * Across projects: total benefits / total salary over the projects that carry benefits.
  * A report whose own arithmetic doesn't tie (each line, the section totals, the grand total and the summary
    table) is a FAIL, and nothing is written.

Each row also carries the person's employee ID from the personnel file (matched on the name exactly as the P3 prints
it; blank when it isn't there), so the SDC maker can match a person by ID before name.

Settings come from sdc_defaults.toml beside this script (the SDC maker's settings file), or --settings. Paths are
relative to the settings file, and "" means not set:
  projects      the projects whose latest P3 to read, e.g. ["200999", "300999"]
  p3_folder     where the P3 exports are kept, each named <YYMMDD>_WRS_P3_<project>.xls (YYMMDD is the report's
                As-of date); "" to give the P3 files on the command line instead
  personnel     a CSV with name and employee_id columns (personnel_template.csv); "" for no IDs
  fringe_rates  the CSV to write: the same file the SDC maker reads. --out overrides it. It must be outside this
                script's folder (the run FAILs otherwise), so names and pay never land beside the code

The CSV holds names and pay: keep it private, outside any shared folder or repository. Every rate is an estimate of
future charges from this year's.

A WRS ".xls" export is an HTML table, not an Excel file, so it is read with the standard library's html.parser. No
other package is needed (Python 3.11 or later, for tomllib).

Run:
  python build_fringe_rates.py [P3.xls ...] [--settings FILE] [--out CSV]
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import sys
import tomllib
from dataclasses import dataclass
from datetime import datetime
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
SETTINGS_FILE = os.path.join(HERE, "sdc_defaults.toml")
REGULAR = "Regular Monthly Pay"
COLUMNS = ("name", "employee_id", "home_dept", "salary_fy", "benefits_fy", "rate", "projects", "as_of", "note")
LOW, HIGH = 0.12, 0.55
PROJECT_RE = re.compile(r"\d{6}(?:-\d{5})?")                     # a project, or a project and its phase
FILED_P3_RE = re.compile(r"^(\d{6})_WRS_P3_(\d{6}(?:-\d{5})?)(?:_(\d{4}))?\.xls$")


class BuildError(Exception):
    """A problem that stops the run; main() prints it as a FAIL and writes nothing."""


# ---------------------------------------------------------------------------
# Reading a WRS P3 export
# ---------------------------------------------------------------------------
# A WRS ".xls" is an HTML <table> file. WRS puts non-breaking spaces in cells: make them plain, then strip each
# cell. A token is a number only if it has a decimal point: currency always has two decimals, negatives are in
# parentheses and some carry a "$". Project numbers and account codes stay text.

TOL = 0.005                                  # half a cent: WRS amounts are exact to the cent
P3_OTHER_BENEFITS = "Other Staff Benefits"
P3_FIELDS = ("sal_exp", "sal_enc", "sal_fy", "ben_exp", "ben_enc", "ben_fy", "total")
_NUM_RE = re.compile(r"-?\d+\.\d+")


_ASCII_SPACE = str.maketrans("", "", " \t\n\r\f")


class _Rows(HTMLParser):
    """Every <tr> in document order, as a list of its <td>/<th> cells; a cell's text is all the text inside it.
    Text that is only whitespace between two tags shrinks to one newline (or one space when it holds no newline),
    except inside <pre> or <textarea>, as BeautifulSoup reads it."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self._open_rows, self._open_cells = [], [], []
        self._keep_space = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("pre", "textarea"):
            self._keep_space += 1
        if tag == "tr":
            row = []
            self.rows.append(row)
            self._open_rows.append(row)
        elif tag in ("td", "th"):
            cell = []
            for row in self._open_rows:
                row.append(cell)
            self._open_cells.append(cell)

    def handle_endtag(self, tag):
        if tag in ("pre", "textarea") and self._keep_space:
            self._keep_space -= 1
        if tag == "tr" and self._open_rows:
            self._open_rows.pop()
        elif tag in ("td", "th") and self._open_cells:
            self._open_cells.pop()

    def handle_data(self, data):
        if not self._keep_space and not data.translate(_ASCII_SPACE):
            data = "\n" if "\n" in data else " "
        for cell in self._open_cells:
            cell.append(data)


def read_grid(path):
    """The report's table rows as lists of cleaned cell strings, in document order."""
    with open(path, encoding="utf-8", errors="replace") as fh:
        parser = _Rows()
        parser.feed(fh.read())
        parser.close()
    grid = [["".join(c).replace("\xa0", " ").strip() for c in row] for row in parser.rows]
    if not grid:
        raise BuildError(f"no table rows in {path}: is it a WRS export?")
    return grid


def cell(grid, r, c):
    """Safe grid accessor: '' when out of range."""
    if 0 <= r < len(grid) and 0 <= c < len(grid[r]):
        return grid[r][c]
    return ""


def to_number(text):
    """Float for a WRS currency token, else None.
        "(1,234.56)" -> -1234.56      "$12.00" -> 12.0      "0.00" -> 0.0      "200999-12345" -> None
    """
    t = (text or "").strip()
    if not t:
        return None
    negative = "(" in t
    cleaned = re.sub(r"[$,()\s]", "", t)
    if not _NUM_RE.fullmatch(cleaned):
        return None
    val = float(cleaned)
    return -val if (negative and val > 0) else val


def close(a, b):
    return abs(a - b) < TOL


@dataclass
class P3Line:
    row: int
    section: str     # salary category, or "Other Staff Benefits"
    home_dept: str
    name: str        # "Surname,First Middle"; for an Other Staff Benefits charge, its label
    line_desc: str
    sal_exp: float   # salary paid this FY
    sal_enc: float   # salary encumbered through the end of the appointment
    sal_fy: float
    ben_exp: float
    ben_enc: float
    ben_fy: float
    total: float     # salary + benefits for the FY

    @property
    def is_person(self):
        return self.section != P3_OTHER_BENEFITS


def _sums(items, names):
    return {n: sum(getattr(i, n) for i in items) for n in names}


def _fields(obj, names):
    return {n: getattr(obj, n) for n in names}


class P3Report:
    """A WRS P3, Detailed Payroll Transactions by Project.

    Columns 3-9: salary paid, encumbered, FY; benefits paid, encumbered, FY; FY total. Rows come in sections (a
    header row naming the salary category, its lines, a 'Total <category>' row), then a grand 'Total' row and the
    'Summary of HR Payroll Transactions' table, whose 'Staff Benefits' row covers every section. The report's own
    arithmetic is checked and recorded in .checks as (description, passed, detail); a failed check doesn't raise.
    """

    def __init__(self, path):
        self.path = path
        self.grid = read_grid(path)
        self.as_of = self._as_of()
        self.project = self._project()
        self.checks = []
        hdr = self._header_row("Home Dept")
        layout = (cell(self.grid, hdr, 1), cell(self.grid, hdr, 2), cell(self.grid, hdr, 9))
        if layout != ("Name", "Line Description", "Total"):
            raise BuildError(f"P3: unexpected column layout {layout} in {path}")
        self.lines, self.section_totals, self.summary, self.grand = [], {}, {}, None
        section, r = None, hdr + 1
        while r < len(self.grid):
            c0, c1, c2 = (cell(self.grid, r, k) for k in range(3))
            if c0 == "Summary of HR Payroll Transactions":
                break
            raw = [to_number(cell(self.grid, r, k)) for k in range(3, 10)]
            has_nums = any(v is not None for v in raw)
            vals = [0.0 if v is None else v for v in raw]
            if not has_nums and not c0 and not c1 and c2:
                section = c2
            elif c1 == "Total" and has_nums:
                self.grand = P3Line(r, "", "", c1, "", *vals)
            elif c1.startswith("Total ") and has_nums:
                name = c1[len("Total "):]
                self.section_totals[name] = P3Line(r, name, "", c1, "", *vals)
            elif has_nums:
                if section is None:
                    raise BuildError(f"P3: payroll line before any section header (row {r + 1}) in {path}")
                self.lines.append(P3Line(r, section, c0, c1, c2, *vals))
            elif c0 or c1 or c2:
                raise BuildError(f"P3: unrecognized row {r + 1} in {path}: {self.grid[r]!r}")
            r += 1
        if self.grand is None:
            raise BuildError(f"P3: no grand Total row in {path}")
        for r in range(r + 1, len(self.grid)):
            c0 = cell(self.grid, r, 0)
            vals = [to_number(cell(self.grid, r, k)) for k in (1, 2, 3)]
            if c0 and all(v is not None for v in vals):
                self.summary[c0] = (*vals, r)
                if c0 == "Total":
                    break
        self._validate()

    def _as_of(self):
        for row in self.grid[:4]:
            for val in row:
                m = re.search(r"As of\s+([A-Za-z]+ \d{1,2}, \d{4})", val)
                if m:
                    try:
                        return datetime.strptime(m.group(1), "%B %d, %Y").date()
                    except ValueError:
                        raise BuildError(f"can't read the date {m.group(1)!r} in {self.path}") from None
        raise BuildError(f"no 'As of <Month D, YYYY>' line in {self.path}")

    def _project(self):
        for row in self.grid[:6]:
            for val in row:
                m = re.search(r"(?:Project/Project Reference|Project ID):\s*(.+)", val)
                if m:
                    return m.group(1).strip()
        return ""

    def _header_row(self, first_cell):
        for r, row in enumerate(self.grid):
            if row and row[0] == first_cell:
                return r
        raise BuildError(f"P3: no column-header row starting {first_cell!r} in {self.path}")

    def check(self, description, passed, detail=""):
        self.checks.append((f"P3 {self.as_of:%d %b %Y}: {description}", bool(passed), detail))

    def tie(self, description, left, right):
        """Check two {field: amount} dicts agree field by field."""
        bad = [f"{k} {left[k]:,.2f} vs {right[k]:,.2f}" for k in left if not close(left[k], right[k])]
        self.check(description, not bad, "; ".join(bad))

    @property
    def sections(self):
        """Section names in report order."""
        return list(dict.fromkeys(ln.section for ln in self.lines))

    def payees(self):
        """{payee name: [lines]} for people (not Other Staff Benefits charges), in report order."""
        out = {}
        for ln in self.lines:
            if ln.is_person:
                out.setdefault(ln.name, []).append(ln)
        return out

    def _validate(self):
        bad = [ln.name for ln in self.lines
               if not (close(ln.sal_exp + ln.sal_enc, ln.sal_fy) and close(ln.ben_exp + ln.ben_enc, ln.ben_fy)
                       and close(ln.sal_fy + ln.ben_fy, ln.total))]
        self.check("each line: paid + encumbered = FY; salary + benefits = total", not bad, ", ".join(bad))
        for section in self.sections:
            tot = self.section_totals.get(section)
            if tot is None:
                self.check(f"{section}: total row present", False)
                continue
            self.tie(f"{section} lines sum to their total row",
                     _sums([ln for ln in self.lines if ln.section == section], P3_FIELDS), _fields(tot, P3_FIELDS))
        empty = [s for s, t in self.section_totals.items()
                 if s not in self.sections and any(abs(getattr(t, f)) >= TOL for f in P3_FIELDS)]
        self.check("no total row without its lines", not empty, ", ".join(empty))
        self.tie("section totals sum to the grand Total",
                 _sums(self.section_totals.values(), P3_FIELDS), _fields(self.grand, P3_FIELDS))
        # The summary table: one row per salary category, one for all benefits, and a total.
        ben = _sums(self.lines, ("ben_exp", "ben_enc", "ben_fy"))
        want = {s: (t.sal_exp, t.sal_enc, t.sal_fy)
                for s, t in self.section_totals.items() if s != P3_OTHER_BENEFITS}
        want["Staff Benefits"] = (ben["ben_exp"], ben["ben_enc"], ben["ben_fy"])
        g = self.grand
        want["Total"] = (g.sal_exp + g.ben_exp, g.sal_enc + g.ben_enc, g.total)
        bad = []
        for category, (exp, enc, total, _row) in self.summary.items():
            w = want.get(category, (0.0, 0.0, 0.0))
            if not all(close(a, b) for a, b in zip((exp, enc, total), w)):
                bad.append(f"{category} {exp:,.2f}/{enc:,.2f}/{total:,.2f} vs {w[0]:,.2f}/{w[1]:,.2f}/{w[2]:,.2f}")
        missing = [c for c in want if c not in self.summary]
        self.check("the summary table matches the detail", not bad and not missing,
                   "; ".join(bad + [f"{c} missing" for c in missing]))


# ---------------------------------------------------------------------------
# Settings, inputs and the rates
# ---------------------------------------------------------------------------

def load_settings(path=SETTINGS_FILE):
    """{projects, p3_folder, personnel, fringe_rates} from the settings file, with paths made absolute relative to
    it and "" when not set. The file's other keys belong to the SDC maker."""
    name = os.path.basename(path)
    if not os.path.exists(path):
        raise BuildError(f"no settings file at {path}")
    try:
        with open(path, "rb") as fh:
            d = tomllib.load(fh)
    except tomllib.TOMLDecodeError as e:
        raise BuildError(f"{name}: {e}") from None
    projects = d.get("projects", [])
    if not isinstance(projects, list) or not all(isinstance(p, str) and PROJECT_RE.fullmatch(p.strip())
                                                 for p in projects):
        raise BuildError(f'{name}: projects should be a list of project numbers in quotes, '
                         f'e.g. projects = ["200999", "300999"]')
    base = os.path.dirname(os.path.abspath(path))
    out = {"projects": [p.strip() for p in projects]}
    for key in ("p3_folder", "personnel", "fringe_rates"):
        v = d.get(key, "")
        if not isinstance(v, str):
            raise BuildError(f'{name}: {key} should be a path in quotes, or "" for none')
        out[key] = os.path.normpath(os.path.join(base, v)) if v.strip() else ""
    return out


def employee_ids(path):
    """{P3 name: employee ID} from the personnel file; {} when none is set. Blank IDs are left out."""
    if not path:
        return {}
    if not os.path.exists(path):
        raise BuildError(f'no personnel file at {path}: fix the personnel path in the settings, or set it to ""')
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in ("name", "employee_id") if c not in (reader.fieldnames or [])]
        if missing:
            raise BuildError(f"{os.path.basename(path)}: no {' or '.join(missing)} column")
        return {r["name"].strip(): r["employee_id"].strip() for r in reader
                if r.get("name") and (r.get("employee_id") or "").strip()}


def latest_p3s(folder, projects):
    """The latest P3 in folder for each project, by the As-of date in its name; a same-day re-pull (_HHMM) comes
    after the first. A phase (200999-00001) is its own project: a search for 200999 never returns it."""
    if not folder:
        raise BuildError("no P3 files given and no p3_folder in the settings: give the P3 files, or set p3_folder")
    if not projects:
        raise BuildError('no projects in the settings (projects = ["200999", ...]): set them, or give the P3 files')
    if not os.path.isdir(folder):
        raise BuildError(f"no P3 folder at {folder}")
    names = os.listdir(folder)
    out = []
    for project in projects:
        found = sorted((m.group(1), m.group(3) or "", n) for n in names
                       if (m := FILED_P3_RE.match(n)) and m.group(2) == project)
        if not found:
            raise BuildError(f"no P3 for {project} in {folder}: save the WRS export there as "
                             f"<YYMMDD>_WRS_P3_{project}.xls (YYMMDD is its As-of date), or give the files")
        out.append(os.path.join(folder, found[-1][2]))
    return out


def rates(paths, ids=None, reader=None):
    """[P3 paths] -> (rows for the CSV, [problems]). A report whose own arithmetic doesn't tie is a problem.
    ids: {P3 name: employee ID} (default: none). reader: the P3 parser (default: P3Report)."""
    ids = ids or {}
    reader = reader or P3Report
    people, problems = {}, []
    for path in paths:
        rep = reader(path)
        bad = [f"{d} ({detail})" for d, ok, detail in rep.checks if not ok]
        if bad:
            problems.append(f"{os.path.basename(path)}: " + "; ".join(bad))
            continue
        project = rep.project.split("/")[0].strip()
        for name, lines in rep.payees().items():
            reg = [ln for ln in lines if ln.line_desc == REGULAR]
            if not reg:
                continue
            sal, ben = sum(ln.sal_fy for ln in reg), sum(ln.ben_fy for ln in reg)
            p = people.setdefault(name, {"home_dept": reg[0].home_dept, "parts": [], "skipped": [],
                                         "as_of": rep.as_of})
            p["as_of"] = max(p["as_of"], rep.as_of)
            if sal > 0 and ben > 0:
                p["parts"].append((project, sal, ben))
            elif sal > 0:
                p["skipped"].append(project)
    rows = []
    for name in sorted(people, key=lambda n: n.lower()):
        p = people[name]
        sal = sum(s for _, s, _ in p["parts"])
        ben = sum(b for _, _, b in p["parts"])
        rate = ben / sal if sal else None
        notes = []
        if p["skipped"]:
            notes.append(f"no benefits with regular pay on {', '.join(p['skipped'])}")
        if rate is not None and rate < LOW:
            notes.append("low: likely Social Security and Medicare only")
        if rate is not None and rate > HIGH:
            notes.append("high: check the P3")
        rows.append({"name": name, "employee_id": ids.get(name, ""), "home_dept": p["home_dept"],
                     "salary_fy": f"{sal:.2f}", "benefits_fy": f"{ben:.2f}",
                     "rate": "" if rate is None else f"{rate:.4f}",
                     "projects": "; ".join(proj for proj, _, _ in p["parts"]), "as_of": f"{p['as_of']:%Y-%m-%d}",
                     "note": "; ".join(notes)})
    return rows, problems


def _inside(path, folder):
    """True if path's real location is folder or anywhere under it."""
    p = os.path.normcase(os.path.realpath(path))
    f = os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([p, f]) == f
    except ValueError:                        # different drives
        return False


def write_csv(path, rows):
    """Write the rates CSV through a temp file, so a failed write leaves the old file whole."""
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, f".{os.path.basename(path)}.tmp")
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Per-person fringe rates from WRS P3 reports, for the SDC maker.")
    ap.add_argument("p3", nargs="*", help="P3 exports (default: the latest P3 for each project in the settings)")
    ap.add_argument("--settings", default=SETTINGS_FILE,
                    help="the settings file (default: sdc_defaults.toml beside this script)")
    ap.add_argument("--out", help="the CSV to write (default: fringe_rates in the settings)")
    a = ap.parse_args(argv)
    try:
        s = load_settings(a.settings)
        out = a.out or s["fringe_rates"]
        if not out:
            raise BuildError("no output file: set fringe_rates in the settings, or give --out")
        if _inside(out, HERE):
            raise BuildError(f"{out} is inside the tool's own folder. The rates file holds names and pay: write "
                             f"it somewhere private (set fringe_rates in the settings, or give --out)")
        paths = a.p3 or latest_p3s(s["p3_folder"], s["projects"])
        ids = employee_ids(s["personnel"])
        rows, problems = rates(paths, ids)
    except (BuildError, OSError) as e:
        print(f"FAIL: {e}")
        print("Nothing written.")
        return 1
    for p in problems:
        print(f"FAIL: {p}")
    if problems:
        print("Nothing written.")
        return 1
    try:
        write_csv(out, rows)
    except OSError as e:
        print(f"FAIL: can't write {out} ({e.strerror or e}): is it open in another program (Excel?)")
        return 1
    with_rate = [r for r in rows if r["rate"]]
    print(f"Read {', '.join(os.path.basename(p) for p in paths)}")
    print(f"Wrote {out}: {len(rows)} people with regular pay, {len(with_rate)} with a rate")
    flagged = [r for r in rows if r["note"]]
    if flagged:
        print(f"{len(flagged)} with a note (see the note column)")
    if s["personnel"]:
        print(f"{sum(1 for r in rows if r['employee_id'])} with an employee ID (from {s['personnel']})")
        unmatched = sorted(set(ids) - {r["name"] for r in rows})
        if unmatched:
            print(f"WARN: {len(unmatched)} personnel row(s) with an ID match no P3 name (renamed?): "
                  f"{'; '.join(unmatched)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
