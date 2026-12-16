#!/usr/bin/env python3
"""Salary Distribution Change (SDC) maker: fills the College of Engineering's SDC form from one TOML file.

Give it a person's annual base salary, the amount to carry on a target project over a window of whole months,
and their current funding lines. It works out the whole-dollar monthly split, fills the start form and the
return-to-base form on ORA's Word form, and has Word render them to one 2-page PDF (or two PDFs). A permanent
(one-way) move (permanent = true, no end) takes the target's new annual amount, or the new lines in full
(requested), and fills one form, a 1-page PDF. A temporary move may also give the new lines in full (requested):
form 1 puts them in place, form 2 restores the current lines. The PDF is ready to sign. Nothing is emailed or
submitted.

The blank form and NC State's logo are pinned by SHA-256 below. When either isn't in form/ beside this file, the
first run downloads it from its official source and checks the hash before saving it; every run checks it again.
Everything specific to a department (Dept Name, OUC, the rates file, the renderer and logo locations) is in
sdc_defaults.toml.

Run:
  python build_sdc.py INPUT.toml [--out DIR] [--work DIR] [--force] [--no-render] [--today YYYY-MM-DD] [--tables]

The PDF goes next to the input file unless --out says otherwise. The filled .docx and the page images stay in
the work folder. Problems are FAIL (nothing written) or WARN (written; read the warning). Fields, checks and
tests: README.md. Standard library only.
"""
import argparse
import csv
import datetime
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import textwrap
import tomllib
import urllib.error
import urllib.request
import zipfile
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO

HERE = os.path.dirname(os.path.abspath(__file__))
FORM_DIR = os.path.join(HERE, "form")         # the downloaded (or pinned) blank form and logo
DEFAULTS_FILE = os.path.join(HERE, "sdc_defaults.toml")
RENDER_PS1 = os.path.join(HERE, "word_render.ps1")    # unless sdc_defaults.toml's renderer says otherwise

# The pins live in the code, not the settings file: a pin a user can edit isn't a pin. A new version of ORA's form
# stops every build at the hash check, because its boxes must be re-mapped (CELLS) before it can be filled.
FORM_FILE = "COEORA-ADA-Salary-Distribution-Change-Form.docx"
FORM_SHA256 = "3079d5636353a01aad303d4512594817d38b0078e84625cad500ff0d64bf9fe4"
FORM_URL = ("https://engr.ncsu.edu/wp-content/uploads/sites/412/2026/03/"
            "COEORA-ADA-Salary-Distribution-Change-Form.docx")
FORM_SOURCE = "https://engr.ncsu.edu/ora/post-award/"
FORM_CHECKED = datetime.date(2026, 12, 8)     # the day the live form last matched FORM_SHA256
# The university's own 2x2 brick ("NC STATE" over "UNIVERSITY"), from the brand site's screen pack
LOGO_FILE = "ncstate-brick-2x2-red-max.png"
LOGO_SHA256 = "2fef4406d855a159feb6e35f68734b8bc9730a4433adf66a59f69b3c027957d1"
LOGO_ZIP_URL = "https://cdn.ncsu.edu/brand-assets/logos/ncstate-logos-screen.zip"
LOGO_MEMBER = "ncstate-logos-screen/ncstate-logos-screen-max/ncstate-brick-2x2-red-max.png"
FORM_MAX_BYTES = 2_000_000        # the form is about 18 KB
ZIP_MAX_BYTES = 50_000_000        # the screen pack is about 6 MB
LOGO_MAX_BYTES = 1_000_000        # the brick is about 10 KB
DOWNLOAD_TIMEOUT = 60
RENDER_TIMEOUT = 180
STALE_DAYS = 180
MAX_LINES = 6                     # funding rows on each side of the form
END_MISSING_MSG = ('end is missing: give the last month of the window, e.g. end = "2027-05" (or set permanent = true '
                   'for a one-way move with no return form)')

INPUT_KEYS = {
    "last_name", "first_name", "employee_id", "job_title", "salary", "amount", "amount_basis", "benefits_rate",
    "start", "end", "permanent", "percent", "files", "appointment", "dept_name", "ouc", "fte", "other_salary_expenses",
    "work_against", "supplement", "comments", "return_comments", "current", "target", "absorbing", "requested",
    "return_requested",
}
LINES_CONFLICT = ("amount", "percent", "amount_basis", "target", "absorbing")   # replaced by requested (lines in full)
PERM_9MONTH = ("9-month appointment, and the move is permanent, so it covers June, July and August every year: base "
               "pay in these months is deferred academic-year pay, and summer work is normally paid as summer salary "
               "(how payroll charges a summer month for 9-month faculty isn't confirmed)")
FRINGE_BUILDER_KEYS = {"projects", "p3_folder", "personnel"}   # read by build_fringe_rates.py, not here
DEFAULT_KEYS = {"dept_name", "ouc", "fte", "benefits_rate", "fringe_rates", "renderer", "logo"} | FRINGE_BUILDER_KEYS
PATH_KEYS = ("fringe_rates", "renderer", "logo")      # relative to the settings file; "" means not set
LINE_KEYS = {"project", "phase", "amount"}
REF_KEYS = {"project", "phase"}
TYPE_NAMES = {"2": "2-account", "3": "lower-level 3-account", "other": "other account type"}
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


class SDCError(Exception):
    """make_sdc's problems, all of them at once."""

    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


class FormError(Exception):
    """The pinned form no longer has the boxes this builder fills."""


class Report:
    def __init__(self):
        self.fails, self.warns, self.notes = [], [], []

    def fail(self, msg):
        self.fails.append(msg)

    def warn(self, msg):
        self.warns.append(msg)

    def note(self, msg):
        self.notes.append(msg)


# --------------------------------------------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------------------------------------------

def cents(d):
    return d.quantize(Decimal("0.01"), ROUND_HALF_UP)


def money(d, sign=False):
    """Whole dollars without decimals, anything else to the cent (rounded to the cent first, so 12,345.0009 is
    12,345 and a -0.0009 gap is +0)."""
    d = cents(Decimal(d)) + 0          # + 0 turns -0.00 into 0.00
    if d == d.to_integral_value():
        return f"{int(d):+,}" if sign else f"{int(d):,}"
    return f"{cents(d):+,.2f}" if sign else f"{cents(d):,.2f}"


def account_type(project):
    """From the project number (Budget Office ranges): "2" (200000 to 249999), "3" (300000 to 349999), "other"."""
    n = int(project)
    if 200000 <= n <= 249999:
        return "2"
    if 300000 <= n <= 349999:
        return "3"
    return "other"


def label(key):
    project, phase = key
    return project + phase


def month_index(ym):
    return ym[0] * 12 + ym[1] - 1


def from_index(i):
    return (i // 12, i % 12 + 1)


def fy_end(ym):
    """The calendar year the fiscal year (July to June) ends in."""
    return ym[0] + 1 if ym[1] >= 7 else ym[0]


def fy_label(ym):
    e = fy_end(ym)
    return f"{(e - 1) % 100:02d}-{e % 100:02d}"


def first_of(ym):
    return f"{ym[1]:02d}/01/{ym[0]}"


def month_name(ym):
    return f"{MONTHS[ym[1] - 1]} {ym[0]}"


def _plain_number(raw):
    return isinstance(raw, (int, float)) and not isinstance(raw, bool)


def _dollars(raw, where, errs, whole=True):
    """A plain positive number; whole dollars unless whole=False. Returns int (whole) or Decimal, or None."""
    if not _plain_number(raw):
        errs.append(f"{where}: {raw!r} isn't a plain number (write 52000, not \"$52,000\")")
        return None
    d = Decimal(str(raw))
    if d <= 0:
        errs.append(f"{where}: {raw} must be more than zero")
        return None
    if whole:
        if d != d.to_integral_value():
            errs.append(f"{where}: {raw} isn't whole dollars")
            return None
        return int(d)
    return d


def _project(raw, where, errs):
    if raw is None or raw == "" or isinstance(raw, bool):
        errs.append(f"{where}: the project ID is missing")
        return None
    s = str(raw).strip() if isinstance(raw, (int, str)) else ""
    if not re.fullmatch(r"\d{6}", s):
        errs.append(f"{where}: project {raw!r} isn't a 6-digit project ID")
        return None
    return s


def _phase(raw, where, errs):
    """"00004" or "-00004" -> "-00004"; missing -> "" (no phase)."""
    if raw is None or raw == "":
        return ""
    if not isinstance(raw, str):
        errs.append(f'{where}: write the phase as text in quotes, e.g. phase = "00004"')
        return None
    m = re.fullmatch(r"-?(\d{5})", raw.strip())
    if not m:
        errs.append(f'{where}: phase {raw!r} should be five digits, e.g. "00004"')
        return None
    return "-" + m.group(1)


def _ref(raw, where, errs):
    """A {project, phase} table -> (project, phase), or None."""
    if not isinstance(raw, dict):
        errs.append(f"{where}: give a table, e.g. {where} = {{ project = \"312345\", phase = \"00001\" }}")
        return None
    extra = set(raw) - REF_KEYS
    if extra:
        errs.append(f"{where}: unknown key(s) {', '.join(sorted(extra))} (allowed: project, phase)")
    project = _project(raw.get("project"), where, errs)
    phase = _phase(raw.get("phase"), where, errs)
    if project is None or phase is None:
        return None
    return (project, phase)


def _month(raw, where, errs):
    if not isinstance(raw, str) or not re.fullmatch(r"\d{4}-\d{2}", raw.strip()):
        errs.append(f'{where}: {raw!r} should be a month in quotes, e.g. {where} = "2027-01"')
        return None
    y, m = int(raw[:4]), int(raw[5:7])
    if not 1 <= m <= 12:
        errs.append(f"{where}: {raw!r} has no month {m}")
        return None
    return (y, m)


def load_defaults(path=DEFAULTS_FILE):
    with open(path, "rb") as fh:
        d = tomllib.load(fh)
    extra = set(d) - DEFAULT_KEYS
    if extra:
        raise SDCError([f"{os.path.basename(path)}: unknown key(s) {', '.join(sorted(extra))}"])
    for k in PATH_KEYS:                # relative to the defaults file
        if d.get(k):
            d[k] = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(path)), d[k]))
    return d


def _rate(rate):
    """A benefits rate as a Decimal fraction; None means the default in sdc_defaults.toml."""
    r = load_defaults()["benefits_rate"] if rate is None else rate
    if not _plain_number(r) and not isinstance(r, Decimal) or not 0 <= r < 1:
        raise SDCError([f"benefits rate {r!r} should be a fraction such as 0.3337"])
    return Decimal(str(r))


def estimate_fringe(salary, rate=None):
    """Benefits (fringe) on a salary amount: (benefits, salary + benefits), unrounded Decimals.

    An estimate: benefits differ by person (FY 24-25 on the 3-account ran 25.9% to 46.1% of salary), so give the
    person's rate when you have it. rate=None uses the default in sdc_defaults.toml.
    """
    s = Decimal(str(salary))
    b = s * _rate(rate)
    return b, s + b


def salary_from_total(total, rate=None):
    """The reverse: the salary inside a salary-plus-benefits total, total / (1 + rate)."""
    return Decimal(str(total)) / (1 + _rate(rate))


def _name_words(text):
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def lookup_rate(first_name, last_name, path, employee_id=""):
    """A person's rate from the fringe rates CSV (build_fringe_rates.py): (rate as Decimal, its row) or
    (None, why not). A row whose employee_id equals the input's is the match. Otherwise a row matches when every
    word of the input's first and last names is in its P3 name (Agner Erlang matches "Erlang,Agner Krarup");
    exactly one row must match, and a row holding a different employee ID isn't the person. The row must have a
    rate."""
    if not path:
        return None, "no fringe rates file is set in sdc_defaults.toml"
    if not os.path.exists(path):
        return None, f"no fringe rates file at {path}"
    want = _name_words(f"{first_name} {last_name}")
    eid = (employee_id or "").strip()
    if not want and not eid:
        return None, "no name to look up"
    with open(path, newline="", encoding="utf-8") as fh:
        table = list(csv.DictReader(fh))
    by_id = [r for r in table if eid and (r.get("employee_id") or "").strip() == eid]
    rows = by_id or [r for r in table if want and want <= _name_words(r.get("name", ""))]
    if not rows:
        return None, f"{first_name} {last_name} isn't in {os.path.basename(path)}"
    if len(rows) > 1:
        return None, (f"{len(rows)} people in {os.path.basename(path)} match {first_name} {last_name} "
                      f"({'; '.join(r['name'] for r in rows)}); give benefits_rate")
    row = rows[0]
    row_id = (row.get("employee_id") or "").strip()
    if not by_id and eid and row_id:
        return None, (f"{row['name']} in {os.path.basename(path)} has a different employee ID from the input's; "
                      f"check the ID or give benefits_rate")
    if not row.get("rate"):
        return None, f"{row['name']} has no rate in {os.path.basename(path)} ({row.get('note') or 'no benefits'})"
    return Decimal(row["rate"]), row


# --------------------------------------------------------------------------------------------------------------
# The calculation
# --------------------------------------------------------------------------------------------------------------

def _lines(raw, name, S, errs):
    """One side's funding lines ("current" or "requested") -> [{"key": (project, phase), "amount": int}]. Every
    problem goes to errs; the lines must sum to the salary S."""
    out = []
    if not isinstance(raw, list) or not raw:
        errs.append(f'{name}: list at least one funding line, e.g. {name} = [{{ project = "212345", '
                    f'amount = 100000 }}]')
        return out
    seen = set()
    for i, line in enumerate(raw, 1):
        where = f"{name} line {i}"
        if not isinstance(line, dict):
            errs.append(f"{where}: give a table with project, phase and amount")
            continue
        extra = set(line) - LINE_KEYS
        if extra:
            errs.append(f"{where}: unknown key(s) {', '.join(sorted(extra))} (allowed: project, phase, amount)")
        project = _project(line.get("project"), where, errs)
        phase = _phase(line.get("phase"), where, errs)
        amt = _dollars(line.get("amount"), f"{where} amount", errs)
        if project is None or phase is None or amt is None:
            continue
        key = (project, phase)
        if key in seen:
            errs.append(f"{where}: {label(key)} is listed twice")
        seen.add(key)
        out.append({"key": key, "amount": amt})
    if len(raw) > MAX_LINES:
        errs.append(f"{name}: {len(raw)} lines; the form has room for {MAX_LINES}")
    if S is not None and len(out) == len(raw) and sum(c["amount"] for c in out) != S:
        errs.append(f"the {name} lines sum to {sum(c['amount'] for c in out):,}, not the annual base salary {S:,}")
    return out


def _benefits_rate(benefits_rate, default_rate, errs):
    """(rate as a Decimal, True when it's the default): the given rate, else default_rate, else sdc_defaults.toml."""
    rate_default = benefits_rate is None
    if rate_default:
        rate = default_rate if default_rate is not None else load_defaults().get("benefits_rate")
    else:
        rate = benefits_rate
    if not _plain_number(rate) or not 0 <= rate < 1:
        errs.append(f"benefits_rate: {rate!r} should be a fraction such as 0.3337")
        rate = Decimal(0)
    return Decimal(str(rate)), rate_default


def _impact_rows(order, cur_amt, req_amt, months, rate):
    """Each line's change in salary over `months` (requested minus current), with benefits on 3-accounts."""
    rows = []
    for key in order:
        d_salary = Decimal(req_amt.get(key, 0) - cur_amt.get(key, 0)) * months / 12
        typ = account_type(key[0])
        benefits = estimate_fringe(d_salary, rate)[0] if typ == "3" else None
        rows.append({"key": key, "type": typ, "salary": d_salary, "benefits": benefits,
                     "total": d_salary + (benefits or 0)})
    return rows


def _window_warns(s_ym, e_ym, r_ym, appointment, warns):
    """A temporary move's WARNs: the window crosses 30 June, or a 9-month appointment's summer months."""
    if fy_end(r_ym) != fy_end(s_ym):
        warns.append(f"the SDC spans the fiscal year end (30 June): it starts in FY {fy_label(s_ym)} and returns on "
                     f"{first_of(r_ym)}. A raise effective 1 July would make the return form's restored dollar "
                     f"figures wrong")
    if appointment == "9-month":
        summer = [month_name(from_index(i)) for i in range(month_index(s_ym), month_index(e_ym) + 1)
                  if from_index(i)[1] in (6, 7, 8)]
        if summer:
            warns.append(f"9-month appointment, and the window includes {', '.join(summer)}: base pay in these "
                         f"months is deferred academic-year pay, and summer work is normally paid as summer "
                         f"salary (how payroll charges a summer month for 9-month faculty isn't confirmed)")


def _impact_segments(order, cur_amt, segments, rate):
    """Each line's change in salary against the current lines, summed over segments [(lines {key: amount}, months),
    ...], with benefits on 3-accounts (on the summed salary)."""
    rows = []
    for key in order:
        d_salary = sum((Decimal(amt.get(key, 0) - cur_amt.get(key, 0)) * months / 12 for amt, months in segments),
                       Decimal(0))
        typ = account_type(key[0])
        benefits = estimate_fringe(d_salary, rate)[0] if typ == "3" else None
        rows.append({"key": key, "type": typ, "salary": d_salary, "benefits": benefits,
                     "total": d_salary + (benefits or 0)})
    return rows


def _make_from_lines(salary, start, end, current, requested, permanent, benefits_rate, appointment, default_rate,
                     conflicts, return_requested=None):
    """A move whose new lines are given in full (requested), for a change no single target and absorbing line can
    describe, e.g. 80/10/10 to 50/50 with one line dropped (added 15 Dec 2026). Both sides must sum to the salary;
    a line left out of requested goes to 0. A line that goes up must be a 2-account or a lower-level 3-account (the
    target rule); a line that goes down or stays may be any type. A permanent move has one form. A temporary move
    (added 16 Dec 2026) has two: the new lines from the 1st of start, and the return to the current lines, exactly,
    on the 1st after end. return_requested (temporary only) gives form 2 other lines to go to instead of the current
    ones, with the same rules (a line that goes up from requested must be a 2- or lower-level 3-account)."""
    errs, warns = [], []
    if return_requested is not None and permanent:
        errs.append("return_requested: a permanent move has no return form; leave it out, or make the move "
                    "temporary (give end)")
    if conflicts:
        errs.append(f"requested gives the new lines in full: leave out {', '.join(conflicts)}")
    S = _dollars(salary, "salary", errs)
    s_ym = _month(start, "start", errs)
    if permanent:
        if end not in (None, ""):
            errs.append("a permanent move has no end month: leave end out, or set permanent = false for a "
                        "temporary move")
        e_ym = None
    elif end is None or end == "":
        errs.append(END_MISSING_MSG)
        e_ym = None
    else:
        e_ym = _month(end, "end", errs)
    if s_ym and e_ym and month_index(s_ym) > month_index(e_ym):
        errs.append(f"start ({month_name(s_ym)}) is after end ({month_name(e_ym)})")
    cur = _lines(current, "current", S, errs)
    req = _lines(requested, "requested", S, errs)
    cur_amt = {c["key"]: c["amount"] for c in cur}
    req_amt = {c["key"]: c["amount"] for c in req}
    if cur and req and cur_amt == req_amt:
        errs.append("requested: the same lines and amounts as current; there is nothing to change")
    for c in req:
        if c["amount"] > cur_amt.get(c["key"], 0) and account_type(c["key"][0]) == "other":
            errs.append(f"requested {label(c['key'])}: it goes up, and only 2-accounts (200000 to 249999) and "
                        f"lower-level 3-accounts (300000 to 349999) can take more salary; other account types are "
                        f"out of scope in v1")
    ret = None
    if return_requested is not None and not permanent:
        ret = _lines(return_requested, "return_requested", S, errs)
        ret_amt = {c["key"]: c["amount"] for c in ret}
        if ret and req and ret_amt == req_amt:
            errs.append("return_requested: the same lines and amounts as requested; form 2 would change nothing")
        for c in ret:
            if c["amount"] > req_amt.get(c["key"], 0) and account_type(c["key"][0]) == "other":
                errs.append(f"return_requested {label(c['key'])}: it goes up, and only 2-accounts (200000 to "
                            f"249999) and lower-level 3-accounts (300000 to 349999) can take more salary; other "
                            f"account types are out of scope in v1")
    rate, rate_default = _benefits_rate(benefits_rate, default_rate, errs)
    if appointment not in (None, "", "9-month", "12-month"):
        errs.append(f'appointment: {appointment!r} should be "9-month" or "12-month"')
    if errs:
        raise SDCError(errs)

    order = [c["key"] for c in req] + [k for k in cur_amt if k not in req_amt]
    if ret:
        order += [c["key"] for c in ret if c["key"] not in order]
    fy_months = month_index((fy_end(s_ym), 6)) - month_index(s_ym) + 1      # start to 30 June
    forms = [{"effective": first_of(s_ym), "current": cur, "requested": req}]
    if permanent:
        n, r_ym = 12, None
    else:                       # the return form: the 1st after end; the sides swapped exactly unless ret is given
        n = month_index(e_ym) - month_index(s_ym) + 1
        r_ym = from_index(month_index(e_ym) + 1)
        forms.append({"effective": first_of(r_ym), "current": req,
                      "requested": [dict(c) for c in (ret or cur)]})
    impact_fy = None
    if permanent:
        impact_fy = _impact_rows(order, cur_amt, req_amt, fy_months, rate)
    elif ret:                   # start's fiscal year: the window's months in it, then the return lines to 30 June
        in_fy = min(n, fy_months)
        impact_fy = _impact_segments(order, cur_amt, [(req_amt, in_fy), (ret_amt, fy_months - in_fy)], rate)
    plan = {
        "salary": S, "amount": None, "basis": None, "rate": rate, "rate_default": rate_default, "n": n,
        "permanent": bool(permanent), "lines_given": True, "fy_months": fy_months, "percent": None,
        "start": s_ym, "end": e_ym, "return": r_ym, "target": None, "target_type": None, "absorbing": None,
        "forms": forms, "return_lines": ret,
        "impact": _impact_rows(order, cur_amt, req_amt, n, rate),
        "impact_fy": impact_fy,
        "impact_after": _impact_rows(order, cur_amt, ret_amt, 12, rate) if ret else None,
        "warnings": warns,
    }
    if rate_default and any(r["type"] == "3" for r in plan["impact"]):
        warns.append(f"benefits on the 3-account line(s) use the default rate ({rate * 100:.2f}%); give "
                     f"benefits_rate for this person's own rate")
    if permanent:
        if appointment == "9-month":
            warns.append(PERM_9MONTH)
    else:
        _window_warns(s_ym, e_ym, r_ym, appointment, warns)
    return plan


def make_sdc(salary, amount, start, end, current, target, absorbing=None, amount_basis=None, benefits_rate=None,
             appointment=None, default_rate=None, permanent=False, percent=None, requested=None,
             return_requested=None):
    """Work out the split and the forms: a temporary move has two (the start and the return to base), a
    permanent one has one.

    salary         annual base salary, whole dollars
    amount         temporary: the total to sit on the target project over the window (not the extra amount moved);
                   permanent: the target's new ANNUAL amount, put on the form as is (whole dollars, no x12 rounding)
    start, end     "YYYY-MM", the first and last month of the window (inclusive); a permanent move has no end
    permanent      True for a one-way move: effective the 1st of start, no return form
    percent        permanent only, in place of amount: the target's new share of the salary (25 = 25%), as dollars
    current        the funding lines now: [{"project": "212345", "phase": "", "amount": 100000}, ...]
    target         {"project": ..., "phase": ...}: where the amount goes
    absorbing      {"project": ..., "phase": ...}: the line that takes the remainder (may be new). Optional
                   when exactly one current line isn't the target
    amount_basis   "salary" or "total" (salary plus benefits). Required for a 3-account target; a 2-account
                   target is salary only
    benefits_rate  a fraction (0.31); None uses default_rate (sdc_defaults.toml when that is None too)
    appointment    "9-month" turns on the summer-month warning
    requested      in place of amount/percent, target, absorbing and amount_basis: the new lines in full, like
                   current (see _make_from_lines); permanent (one form) or temporary (two forms, the second
                   restoring current)
    return_requested  temporary with requested only: the lines form 2 goes to, in place of current

    Returns a plan dict (forms, monthly, impact rows, warnings). Raises SDCError listing every problem.
    """
    if requested is not None:
        given = dict(amount=amount, percent=percent, amount_basis=amount_basis, target=target, absorbing=absorbing)
        return _make_from_lines(salary, start, end, current, requested, permanent, benefits_rate, appointment,
                                default_rate, [k for k in LINES_CONFLICT if given[k] is not None],
                                return_requested)
    if return_requested is not None:
        raise SDCError(["return_requested: only with requested (the new lines in full) on a temporary move"])
    errs, warns = [], []
    S = _dollars(salary, "salary", errs)
    pct = None
    if percent is None:
        A = _dollars(amount, "amount", errs, whole=False)
    else:
        A = None
        if not permanent:
            errs.append("percent: only for a permanent move (permanent = true); a temporary move gives amount")
        if amount is not None:
            errs.append("give amount or percent, not both")
        if not _plain_number(percent) or not 0 < percent <= 100:
            errs.append(f"percent: {percent!r} should be a number above 0 and up to 100 (25 means 25%), no quotes "
                        f"or % sign")
        else:
            pct = Decimal(str(percent))
        if amount_basis == "total":
            errs.append('percent is a share of the salary: leave amount_basis out (or "salary")')
    s_ym = _month(start, "start", errs)
    if permanent:
        if end not in (None, ""):
            errs.append("a permanent move has no end month: leave end out, or set permanent = false for a "
                        "temporary move")
        e_ym = None
    elif end is None or end == "":
        errs.append(END_MISSING_MSG)
        e_ym = None
    else:
        e_ym = _month(end, "end", errs)
    if s_ym and e_ym and month_index(s_ym) > month_index(e_ym):
        errs.append(f"start ({month_name(s_ym)}) is after end ({month_name(e_ym)})")

    cur = _lines(current, "current", S, errs)

    tkey = _ref(target, "target", errs)
    ttype = account_type(tkey[0]) if tkey else None
    if ttype == "other":
        errs.append(f"target {label(tkey)}: only 2-accounts (200000 to 249999) and lower-level 3-accounts "
                    f"(300000 to 349999) can be targets; other account types are out of scope in v1")
    basis = amount_basis
    if percent is not None and basis is None:
        basis = "salary"                      # a percent is a share of the salary
    if basis not in (None, "salary", "total"):
        errs.append(f'amount_basis: {basis!r} should be "salary" or "total"')
    elif ttype == "2" and basis == "total":
        errs.append(f"target {label(tkey)} is a 2-account, which carries salary only: the amount must be salary "
                    f"(amount_basis = \"salary\"), not salary plus benefits")
    elif ttype == "3" and basis is None:
        errs.append(f"target {label(tkey)} is a 3-account: say whether the amount is salary or salary plus "
                    f"benefits (amount_basis = \"salary\" or \"total\")")
    if ttype == "2" and basis is None:
        basis = "salary"

    rate, rate_default = _benefits_rate(benefits_rate, default_rate, errs)

    akey = None
    if absorbing is None:
        others = [c["key"] for c in cur if c["key"] != tkey]
        if len(others) == 1:
            akey = others[0]
        elif cur and tkey:
            errs.append("absorbing: say which line takes the remainder, e.g. absorbing = { project = \"212345\" }")
    else:
        akey = _ref(absorbing, "absorbing", errs)
    if akey and tkey and akey == tkey:
        errs.append(f"absorbing: {label(akey)} is the target; the absorbing line must be a different line")
    if appointment not in (None, "", "9-month", "12-month"):
        errs.append(f'appointment: {appointment!r} should be "9-month" or "12-month"')
    if errs:
        raise SDCError(errs)

    # 1. The salary target and 2. the monthly. Temporary: the whole-dollar monthly over the window, so the form
    # carries 12 x monthly. Permanent (amount is annual, n = 12): the annual amount itself, in whole dollars; there
    # is no window to add up, so no x12 rounding (100% of 100,000 is 100,000, not 12 x 8,333)
    n = 12 if permanent else month_index(e_ym) - month_index(s_ym) + 1
    if pct is not None:
        A = Decimal(S) * pct / 100
    T = A if basis == "salary" else salary_from_total(A, rate)
    window_salary = Decimal(S) * n / 12
    if permanent and T > window_salary:
        errs.append(f"the target ({money(T)} in salary a year) is more than the annual base salary ({S:,})")
    elif T > window_salary:
        errs.append(f"the target ({money(T)} in salary) is more than the salary for the window "
                    f"({money(window_salary)} over {n} month{'s' if n != 1 else ''})")
    if permanent:
        target_annual = int(T.quantize(Decimal(1), ROUND_HALF_UP))   # whole dollars; a half-dollar rounds up
        M = Decimal(target_annual) / 12                               # what payroll charges a month
        if target_annual <= 0:
            errs.append(f"the amount ({money(A)}) rounds to $0 a year")
    else:
        M = int((T / n).quantize(Decimal(1), ROUND_HALF_UP))      # a half-dollar tie rounds up
        target_annual = 12 * M
        if M <= 0:
            errs.append(f"the amount ({money(A)}) rounds to $0 a month over {n} months")

    # 3 and 4. The requested lines: the target at its annual figure, the absorbing line takes the remainder
    req = [dict(c) for c in cur]
    keys = [c["key"] for c in req]
    if tkey in keys:
        req[keys.index(tkey)]["amount"] = target_annual
    else:
        req.append({"key": tkey, "amount": target_annual})
    rest = sum(c["amount"] for c in req if c["key"] != akey)
    keys = [c["key"] for c in req]
    if akey in keys:
        req[keys.index(akey)]["amount"] = S - rest
    else:
        req.append({"key": akey, "amount": S - rest})
    absorbed = S - rest
    if absorbed < 0:
        errs.append(f"the absorbing line {label(akey)} would go negative ({absorbed:,}): the other lines already "
                    f"carry {rest:,} of the {S:,} salary")
    req = [c for c in req if c["amount"] != 0]
    if len(req) > MAX_LINES:
        errs.append(f"the requested side needs {len(req)} lines; the form has room for {MAX_LINES}")
    if errs:
        raise SDCError(errs)

    # 5. The return form (temporary only): the 1st of the month after end, with the two sides swapped
    if permanent:
        r_ym = None
        forms = [{"effective": first_of(s_ym), "current": cur, "requested": req}]
    else:
        r_ym = from_index(month_index(e_ym) + 1)
        forms = [
            {"effective": first_of(s_ym), "current": cur, "requested": req},
            {"effective": first_of(r_ym), "current": req, "requested": [dict(c) for c in cur]},
        ]

    # 6. What the run reports: the impact over the window (a permanent move: a year, and the rest of start's FY)
    cur_amt = {c["key"]: c["amount"] for c in cur}
    req_amt = {c["key"]: c["amount"] for c in req}
    order = [c["key"] for c in req] + [k for k in cur_amt if k not in req_amt]

    def impact_rows(months):
        return _impact_rows(order, cur_amt, req_amt, months, rate)
    fy_months = month_index((fy_end(s_ym), 6)) - month_index(s_ym) + 1      # start to 30 June
    on_target = Decimal(target_annual) if permanent else Decimal(n * M)
    plan = {
        "salary": S, "amount": A, "basis": basis, "rate": rate, "rate_default": rate_default, "n": n,
        "permanent": bool(permanent), "fy_months": fy_months, "percent": pct,
        "start": s_ym, "end": e_ym, "return": r_ym, "target": tkey, "target_type": ttype, "absorbing": akey,
        "salary_target": T, "monthly": M, "target_annual": target_annual, "on_target": on_target,
        "moved": on_target - Decimal(cur_amt.get(tkey, 0)) * n / 12, "gap": on_target - T,
        "total_on_target": estimate_fringe(on_target, rate)[1] if basis == "total" else None,
        "forms": forms, "impact": impact_rows(n), "impact_fy": impact_rows(fy_months) if permanent else None,
        "warnings": warns,
    }
    impact = plan["impact"]

    uses_rate = any(r["type"] == "3" for r in impact)
    if rate_default and uses_rate:
        warns.append(f"benefits on the 3-account line(s) use the default rate ({rate * 100:.2f}%); give "
                     f"benefits_rate for this person's own rate")
    shown_gap = plan["total_on_target"] - A if basis == "total" else plan["gap"]
    if cents(shown_gap) != 0:                 # a gap under half a cent is noise in the amount, not rounding
        why = "the form takes whole dollars" if permanent else "the monthly must be whole dollars"
        asked = f"{pct.normalize():f}% of the salary, {money(A)}" if pct is not None else money(A)
        if basis == "total":
            warns.append(f"rounding: {why}, so the target carries {money(plan['total_on_target'])} with benefits"
                         f"{' a year' if permanent else ''} ({money(plan['total_on_target'] - A, True)} from the "
                         f"{asked} asked)")
        else:
            warns.append(f"rounding: {why}, so the target carries {money(on_target)} in salary"
                         f"{' a year' if permanent else ''} ({money(plan['gap'], True)} from the {asked} asked)")
    if permanent:
        if appointment == "9-month":
            warns.append(PERM_9MONTH)
        return plan
    _window_warns(s_ym, e_ym, r_ym, appointment, warns)
    return plan


# --------------------------------------------------------------------------------------------------------------
# Reading the input file
# --------------------------------------------------------------------------------------------------------------

def _yes_no(raw, key, report):
    if raw is None or raw == "":
        return ""
    if isinstance(raw, bool):
        return "Y" if raw else "N"
    if isinstance(raw, str) and raw.strip().lower() in ("y", "yes", "n", "no"):
        return raw.strip()[0].upper()
    report.fail(f'{key}: {raw!r} should be "Y" or "N" (or left out to leave the box blank)')
    return ""


def _text(raw, key, report, required=False):
    if raw is None or raw == "":
        if required:
            report.fail(f"{key} is missing")
        return ""
    if not isinstance(raw, str):
        report.fail(f'{key}: write it as text in quotes, e.g. {key} = "{raw}"')
        return ""
    return raw.strip()


def fte_text(fte):
    s = f"{Decimal(str(fte)).normalize():f}"
    return s if "." in s else s + ".0"


def read_input(data, defaults, report):
    """The parsed TOML -> (cfg, plan). Problems go to the report; plan is None when anything FAILs."""
    extra = set(data) - INPUT_KEYS
    if extra:
        report.fail(f"unknown key(s): {', '.join(sorted(extra))}")
    permanent = data.get("permanent", False)
    if not isinstance(permanent, bool):
        report.fail(f"permanent: {permanent!r} should be true or false (no quotes)")
        permanent = False
    if permanent and "return_comments" in data:
        report.fail("return_comments: a permanent move has no return form; put any comment in comments")
    cfg = {
        "last_name": _text(data.get("last_name"), "last_name", report, True),
        "first_name": _text(data.get("first_name"), "first_name", report, True),
        "job_title": _text(data.get("job_title"), "job_title", report),
        "comments": _text(data.get("comments"), "comments", report),
        "dept_name": _text(data.get("dept_name", defaults.get("dept_name")), "dept_name", report),
        "other_salary_expenses": _yes_no(data.get("other_salary_expenses"), "other_salary_expenses", report),
        "work_against": _yes_no(data.get("work_against"), "work_against", report),
        "files": data.get("files", "merged"),
    }
    if str(data.get("dept_name", defaults.get("dept_name")) or "").strip() == "":
        report.fail("dept_name is blank: set your department's name (the Dept Name box) in sdc_defaults.toml")
    cfg["return_comments"] = (_text(data.get("return_comments"), "return_comments", report)
                              if "return_comments" in data else cfg["comments"])
    eid = data.get("employee_id")
    if eid is None or eid == "":
        report.fail("employee_id is missing")
        cfg["employee_id"] = ""
    elif not isinstance(eid, str):
        report.fail(f'employee_id: write it in quotes to keep its leading zeros, e.g. employee_id = "{eid:09d}"'
                    if isinstance(eid, int) else f"employee_id: {eid!r} isn't an ID")
        cfg["employee_id"] = ""
    elif not re.fullmatch(r"\d+", eid.strip()):
        report.fail(f"employee_id: {eid!r} should be digits only")
        cfg["employee_id"] = ""
    else:
        cfg["employee_id"] = eid.strip()
    ouc = data.get("ouc", defaults.get("ouc"))
    if ouc in (None, ""):
        report.fail("ouc is blank: set your department's 6-digit OUC in sdc_defaults.toml")
        cfg["ouc"] = ""
    elif isinstance(ouc, (int, str)) and not isinstance(ouc, bool) and re.fullmatch(r"\d{6}", str(ouc).strip()):
        cfg["ouc"] = str(ouc).strip()
    else:
        report.fail(f"ouc: {ouc!r} should be 6 digits")
        cfg["ouc"] = ""
    fte = data.get("fte", defaults.get("fte", 1.0))
    if not _plain_number(fte) or not 0 < fte <= 1:
        report.fail(f"fte: {fte!r} should be a number from 0 to 1, e.g. 1.0")
        cfg["fte"] = ""
    else:
        cfg["fte"] = fte_text(fte)
    sup = data.get("supplement")
    if sup is None or sup == "":
        cfg["supplement"] = ""
    elif _plain_number(sup):
        cfg["supplement"] = money(Decimal(str(sup)))
    elif isinstance(sup, str):
        cfg["supplement"] = sup.strip()
    else:
        report.fail(f"supplement: {sup!r} should be a number or text")
        cfg["supplement"] = ""
    if cfg["files"] not in ("merged", "separate"):
        report.fail(f'files: {cfg["files"]!r} should be "merged" (one 2-page PDF) or "separate" (two PDFs)')
    elif permanent and cfg["files"] == "separate":
        report.warn('files = "separate": a permanent move has one form, so it makes one PDF')
        cfg["files"] = "merged"
    cfg["permanent"] = permanent
    if len(cfg["comments"]) > 180 or len(cfg["return_comments"]) > 180:
        report.warn("the comments run past 180 characters and may not fit the Comments box; check the page image")

    # The benefits rate: the input's, else the person's P3 rate, else the backup default (with a WARN saying why)
    rate, cfg["rate_source"], why_default = data.get("benefits_rate"), "given in the input", ""
    if rate is None:
        found, info = lookup_rate(cfg["first_name"], cfg["last_name"], defaults.get("fringe_rates", ""),
                                  cfg["employee_id"])
        if found is None:
            why_default, cfg["rate_source"] = info, "the backup default"
        else:
            rate = float(found)
            cfg["rate_source"] = (f"P3 rate for {info['name']}, regular pay on {info['projects']}, as of "
                                  f"{info['as_of']}" + (f"; {info['note']}" if info.get("note") else ""))

    plan = None
    try:
        plan = make_sdc(
            data.get("salary"), data.get("amount"), data.get("start"), data.get("end"),
            data.get("current"), data.get("target"), data.get("absorbing"), data.get("amount_basis"),
            rate, data.get("appointment"), default_rate=defaults.get("benefits_rate"), permanent=permanent,
            percent=data.get("percent"), requested=data.get("requested"),
            return_requested=data.get("return_requested"))
    except SDCError as e:
        for p in e.problems:
            if p not in report.fails:
                report.fail(p)
    if report.fails:
        return cfg, None
    for w in plan["warnings"]:
        if why_default and w.startswith("benefits on the 3-account"):
            w += f" ({why_default})"
        report.warn(w)
    cfg["name_tag"] = re.sub(r"[^A-Za-z0-9]", "", cfg["first_name"] + cfg["last_name"])
    cfg["fy"] = fy_label(plan["start"])
    return cfg, plan


# --------------------------------------------------------------------------------------------------------------
# Filling the Word form
# --------------------------------------------------------------------------------------------------------------

# Every box this builder fills, by its position among the form's 101 table cells (document order).
# The funding table starts at cell 26: row r (0 = headings, 1 to 6 = lines, 7 = TOTAL), column c (0 to 3 current:
# Project, Phase, Account Code, Dollar; 4 the gap; 5 to 8 requested).
CELLS = {"effective": 1, "dept_name": 3, "ouc": 5, "sdc": 7, "other_salary_expenses": 9, "work_against": 11,
         "last_name": 13, "first_name": 15, "employee_id": 17, "job_title": 19, "salary": 21, "supplement": 23,
         "fte": 25}
FUND = 26
TOTAL_CURRENT, TOTAL_REQUESTED = FUND + 9 * 7 + 3, FUND + 9 * 7 + 8
N_CELLS = 101
# The labels beside the boxes, so a re-laid-out form stops the build instead of filling the wrong box.
LABELS = {0: "Effective Date*:", 2: "Dept Name:", 4: "OUC:(6 digit)", 12: "Last Name:", 14: "First Name:",
          16: "Employee ID:", 18: "Job Title:", 20: "Annual Base Salary:", 22: "Salary Supplement if applicable:",
          24: "FTE:", FUND: "Project #", FUND + 5: "Project #", FUND + 63: "TOTAL", FUND + 68: "TOTAL",
          TOTAL_CURRENT: "0.000", TOTAL_REQUESTED: "0.000"}
REQUEST_RUN = '<w:r><w:rPr><w:i/><w:sz w:val="22"/><w:u w:val="single"/></w:rPr><w:tab/></w:r>'
COMMENT_SHAPE = re.compile(r'(<wps:wsp><wps:cNvPr id="\d+" name="Graphic 3"/>.*?)(<wps:bodyPr [^>]*>)', re.S)
FIRST_PARA = '<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr>'
# The form sets a 0 top margin but no header distance, so Word falls back to 0.5 in, pushes the whole form down
# about 40 pt and spills the signature table onto a second page. A header and footer distance of 0 still leaves
# an empty header line (13 pt) above the form; a negative top margin (-1 twip) tells Word to measure from the
# page's edge whatever the header, which puts every line where the filed Apr 2026 form has it.
PGMAR = '<w:pgMar w:top="0" w:bottom="280" w:left="0" w:right="0"/>'
PGMAR_FIXED = '<w:pgMar w:top="-1" w:bottom="280" w:left="0" w:right="0" w:header="0" w:footer="0"/>'


def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def cell_spans(xml):
    return [(m.start(), m.end()) for m in re.finditer(r"<w:tc>.*?</w:tc>", xml, re.S)]


def xml_text(fragment):
    return "".join(re.findall(r"<w:t(?:\s[^>]*)?>([^<]*)</w:t>", fragment))


def check_layout(xml):
    spans = cell_spans(xml)
    if len(spans) != N_CELLS:
        raise FormError(f"the form has {len(spans)} table cells, not {N_CELLS}")
    for i, want in LABELS.items():
        got = xml_text(xml[slice(*spans[i])])
        if got.replace(" ", "") != want.replace(" ", ""):
            raise FormError(f"cell {i} should read {want!r} but reads {got!r}")
    if xml.count(REQUEST_RUN) != 2:
        raise FormError("the 'Request ___ of ___' blanks aren't where they were")
    if not COMMENT_SHAPE.search(xml):
        raise FormError("the Comments frame isn't where it was")
    if not xml.split("<w:body>", 1)[1].startswith(FIRST_PARA):
        raise FormError("the form's first paragraph changed")
    if xml.count(PGMAR) != 1:
        raise FormError("the form's page margins changed")
    return spans


def _fill_cell(cell, text):
    m = re.search(r"<w:p>(<w:pPr>.*?</w:pPr>)?</w:p>", cell, re.S)
    if not m:
        raise FormError("a box to fill already holds text")
    ppr = m.group(1) or ""
    rpr = re.search(r"<w:rPr>(.*?)</w:rPr>", ppr, re.S)
    run = f'<w:r><w:rPr>{rpr.group(1) if rpr else ""}</w:rPr><w:t xml:space="preserve">{_esc(text)}</w:t></w:r>'
    return cell[:m.start()] + "<w:p>" + ppr + run + "</w:p>" + cell[m.end():]


def _total_cell(cell, total):
    """The TOTAL boxes hold "0.000" at 15.5 pt. A longer figure steps the size down so it stays on one line
    (a wrapped total makes the table taller and pushes the signatures onto a second page)."""
    size = 31 if len(total) <= 5 else 28 if len(total) <= 7 else 24
    if size != 31:
        cell = cell.replace('<w:sz w:val="31"/>', f'<w:sz w:val="{size}"/>')
        cell = re.sub(r'<w:ind w:left="\d+"/>', '<w:ind w:left="60"/>', cell, count=1)
    return cell.replace("<w:t>0.000</w:t>", f"<w:t>{_esc(total)}</w:t>")


def form_values(cfg, plan, form):
    """{cell index: text} for one form."""
    v = {CELLS["effective"]: form["effective"], CELLS["dept_name"]: cfg["dept_name"], CELLS["ouc"]: cfg["ouc"],
         CELLS["sdc"]: "Y", CELLS["other_salary_expenses"]: cfg["other_salary_expenses"],
         CELLS["work_against"]: cfg["work_against"], CELLS["last_name"]: cfg["last_name"],
         CELLS["first_name"]: cfg["first_name"], CELLS["employee_id"]: cfg["employee_id"],
         CELLS["job_title"]: cfg["job_title"], CELLS["salary"]: f"{plan['salary']:,}",
         CELLS["supplement"]: cfg["supplement"], CELLS["fte"]: cfg["fte"]}
    for side, col in (("current", 0), ("requested", 5)):
        for r, line in enumerate(form[side], 1):
            project, phase = line["key"]
            v[FUND + 9 * r + col] = project
            v[FUND + 9 * r + col + 1] = phase
            v[FUND + 9 * r + col + 3] = f"{line['amount']:,}"
    return {k: t for k, t in v.items() if t}


def fill_form(xml, values, total, k, m, comment):
    """The blank form's document.xml -> one filled form."""
    spans = check_layout(xml)
    out, last = [], 0
    for i, (a, b) in enumerate(spans):
        cell = xml[a:b]
        if i in values:
            cell = _fill_cell(cell, values[i])
        elif i in (TOTAL_CURRENT, TOTAL_REQUESTED):
            cell = _total_cell(cell, total)
        out.append(xml[last:a])
        out.append(cell)
        last = b
    out.append(xml[last:])
    xml = "".join(out).replace(PGMAR, PGMAR_FIXED)
    for n in (k, m):
        filled = REQUEST_RUN.replace("<w:tab/>", f'<w:t xml:space="preserve">  {n}</w:t><w:tab/>')
        xml = xml.replace(REQUEST_RUN, filled, 1)
    if comment:
        def add_text(mo):
            body = mo.group(2).replace('lIns="0"', 'lIns="91440"').replace('rIns="0"', 'rIns="91440"')
            # Black set outright: the frame has a solid black fill, so Word's automatic color would be white
            rpr = '<w:color w:val="000000"/><w:sz w:val="22"/>'
            box = (f'<wps:txbx><w:txbxContent><w:p><w:pPr><w:spacing w:before="99"/><w:rPr>{rpr}</w:rPr></w:pPr>'
                   f'<w:r><w:rPr>{rpr}</w:rPr><w:t xml:space="preserve">{_esc(comment)}</w:t></w:r></w:p>'
                   '</w:txbxContent></wps:txbx>')
            return mo.group(1) + box + body
        xml = COMMENT_SHAPE.sub(add_text, xml, count=1)
    return xml


def merge_forms(xmls):
    """Several filled forms -> one document, each form starting a new page. Drawing ids made unique."""
    head, rest = xmls[0].split("<w:body>", 1)
    tail = "<w:sectPr" + rest.rsplit("<w:sectPr", 1)[1]
    bodies = []
    for i, x in enumerate(xmls):
        body = x.split("<w:body>", 1)[1].rsplit("<w:sectPr", 1)[0]
        if i:
            body = body.replace(FIRST_PARA, '<w:p><w:pPr><w:pStyle w:val="Title"/><w:pageBreakBefore/></w:pPr>', 1)
            body = re.sub(r'(<(?:wp:docPr|pic:cNvPr|wps:cNvPr|wpg:cNvPr) id=")(\d+)"',
                          lambda mo: f'{mo.group(1)}{int(mo.group(2)) + 100 * i}"', body)
            body = re.sub(r'id="(docshape[^"]*)"', lambda mo: f'id="{mo.group(1)}_{i + 1}"', body)
        bodies.append(body)
    return head + "<w:body>" + "".join(bodies) + tail


# ORA's form carries the NC State brick as a 229x120 JPEG that someone squeezed to 84% of its width (1.74:1, not the
# brick's 2.08:1) and clipped at the top. Every build swaps in the university's own brick (LOGO_FILE), drawn at the
# PNG's own proportions: the height and left edge the squeezed brick had, so it widens to the right into empty space.
FORM_LOGO = "media/image1.jpeg"
LOGO_PART = "media/ncstate-brick-2x2-red.png"
LOGO_LEFT = 1045229          # EMU from the page's left edge (1.143 in): where ORA's brick starts
LOGO_HEIGHT = 503682         # EMU (0.551 in): ORA's brick's height


def _download(url, cap):
    """HTTPS GET -> at most cap bytes. Raises SDCError (nothing is saved here; the callers check the hash first)."""
    if not url.startswith("https://"):
        raise SDCError([f"refusing a download that isn't HTTPS: {url}"])
    req = urllib.request.Request(url, headers={"User-Agent": "sdc-maker"})
    try:
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as r:
            if not r.geturl().startswith("https://"):
                raise SDCError([f"{url} redirected to a page that isn't HTTPS ({r.geturl()}); nothing was saved"])
            data = r.read(cap + 1)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise SDCError([f"couldn't download {url} ({getattr(e, 'reason', e)}); check the connection and run again"])
    if len(data) > cap:
        raise SDCError([f"{url} is bigger than {cap:,} bytes, so it isn't the expected file; nothing was saved"])
    return data


def _save(path, data):
    """Write data to path through a temp file in the same folder, so a half-written file is never left behind."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".download_")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except OSError:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise


def fetch_form(path):
    """ORA's blank form -> path, only if its bytes match FORM_SHA256. Raises SDCError."""
    data = _download(FORM_URL, FORM_MAX_BYTES)
    if hashlib.sha256(data).hexdigest() != FORM_SHA256:
        raise SDCError([f"the form at {FORM_URL} isn't the pinned version (its SHA-256 differs), so ORA may have "
                        f"published a new one; see {FORM_SOURCE}. The builder fills only the version its boxes are "
                        f"mapped to. Nothing was saved"])
    _save(path, data)


def fetch_logo(path):
    """The brick from the brand site's screen pack -> path. Only that one member is read, in memory (the pack is
    never unpacked to disk), and it's saved only if its bytes match LOGO_SHA256. Raises SDCError."""
    pack = _download(LOGO_ZIP_URL, ZIP_MAX_BYTES)
    try:
        with zipfile.ZipFile(BytesIO(pack)) as z:
            info = z.getinfo(LOGO_MEMBER)
            if info.file_size > LOGO_MAX_BYTES:
                raise SDCError([f"{LOGO_MEMBER} in {LOGO_ZIP_URL} is too big to be the brick; nothing was saved"])
            with z.open(info) as fh:
                data = fh.read(LOGO_MAX_BYTES + 1)
    except KeyError:
        raise SDCError([f"{LOGO_ZIP_URL} no longer holds {LOGO_MEMBER}; nothing was saved"])
    except zipfile.BadZipFile:
        raise SDCError([f"{LOGO_ZIP_URL} isn't a readable zip file; nothing was saved"])
    if len(data) > LOGO_MAX_BYTES or hashlib.sha256(data).hexdigest() != LOGO_SHA256:
        raise SDCError([f"the brick in {LOGO_ZIP_URL} isn't the pinned one (its SHA-256 differs); nothing was "
                        f"saved"])
    _save(path, data)


def logo_path(defaults):
    """Where the logo is kept: sdc_defaults.toml's logo, or form/ beside this file."""
    return defaults.get("logo") or os.path.join(FORM_DIR, LOGO_FILE)


def read_logo(path=None):
    """The official brick: (PNG bytes, width px, height px). Raises SDCError if it's missing, not a PNG, or not
    the pinned file."""
    path = path or logo_path(load_defaults())
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        raise SDCError([f"the NC State logo isn't at {path} (the build never falls back to the form's squeezed "
                        f"copy)"])
    if data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise SDCError([f"the NC State logo at {path} isn't a PNG"])
    if hashlib.sha256(data).hexdigest() != LOGO_SHA256:
        raise SDCError([f"the logo at {path} isn't NC State's official brick (its SHA-256 differs); replace it "
                        f"with the official file, or delete it to download it again"])
    w, h = struct.unpack(">II", data[16:24])
    return data, w, h


def ensure_logo(defaults, report):
    """The brick, downloaded first if it's missing from form/. A logo path set in sdc_defaults.toml is never
    downloaded: it must already be there. Raises SDCError."""
    path = logo_path(defaults)
    if not os.path.exists(path) and not defaults.get("logo"):
        fetch_logo(path)
        report.note(f"downloaded NC State's official logo from {LOGO_ZIP_URL} to {path}")
    return read_logo(path)


def place_logo(xml, rid, w, h):
    """Each form's logo drawing (the picture embedding rid) -> a w:h frame LOGO_HEIGHT tall at LOGO_LEFT."""
    cx, cy = round(LOGO_HEIGHT * w / h), LOGO_HEIGHT
    subs = ((r'<wp:extent cx="\d+" cy="\d+"/>', f'<wp:extent cx="{cx}" cy="{cy}"/>'),
            (r'<a:ext cx="\d+" cy="\d+"/>', f'<a:ext cx="{cx}" cy="{cy}"/>'),
            (r'(<wp:positionH relativeFrom="page"><wp:posOffset>)-?\d+', rf'\g<1>{LOGO_LEFT}'))

    def fix(mo):
        d = mo.group(0)
        for pat, new in subs:
            d, n = re.subn(pat, new, d, count=1)
            if n != 1:
                raise FormError("the logo's frame isn't what it was")
        return d
    drawing = re.compile(r'<w:drawing>(?:(?!</w:drawing>).)*?r:embed="' + re.escape(rid) + r'".*?</w:drawing>',
                         re.S)
    xml, n = drawing.subn(fix, xml)
    if n != len(cell_spans(xml)) // N_CELLS:
        raise FormError(f"found {n} logo(s) for {len(cell_spans(xml)) // N_CELLS} form(s)")
    return xml


def write_docx(template_path, xml, out, logo=None):
    """The filled document.xml into a copy of the form, with the official brick (logo = read_logo()'s result) in
    place of the form's squeezed one."""
    data, w, h = logo or read_logo()
    with zipfile.ZipFile(template_path) as zin:
        rels = zin.read("word/_rels/document.xml.rels").decode("utf-8")
        m = re.search(r'Id="(rId\d+)"[^>]*Target="' + re.escape(FORM_LOGO) + '"', rels)
        if not m:
            raise FormError("the form's logo isn't where it was")
        types = zin.read("[Content_Types].xml").decode("utf-8")
        if 'Extension="png"' not in types:
            types = types.replace("</Types>", '<Default Extension="png" ContentType="image/png"/></Types>')
        parts = {"word/document.xml": place_logo(xml, m.group(1), w, h),
                 "word/_rels/document.xml.rels": rels.replace(f'Target="{FORM_LOGO}"', f'Target="{LOGO_PART}"'),
                 "[Content_Types].xml": types}
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                if item.filename == "word/" + FORM_LOGO:
                    continue
                if item.filename in parts:
                    zout.writestr(item, parts[item.filename].encode("utf-8"))
                else:
                    zout.writestr(item, zin.read(item.filename))
            zout.writestr("word/" + LOGO_PART, data)


def load_form(report, today, form_dir=None):
    """The pinned blank: (path, document.xml), or (None, None) after a FAIL. Downloads it into form/ first if it
    isn't there; checks its hash every run, and how long ago the pin was checked against ORA's page."""
    path = os.path.join(form_dir or FORM_DIR, FORM_FILE)
    if not os.path.exists(path):
        try:
            fetch_form(path)
        except SDCError as e:
            report.fail(str(e))
            return None, None
        report.note(f"downloaded ORA's blank form from {FORM_URL} to {path}")
    with open(path, "rb") as fh:
        raw = fh.read()
    if hashlib.sha256(raw).hexdigest() != FORM_SHA256:
        report.fail(f"form/{FORM_FILE} doesn't match the pinned SHA-256; delete it to download it again (a new "
                    f"version of ORA's form needs its boxes re-mapped in the code)")
        return None, None
    age = (today - FORM_CHECKED).days
    if age > STALE_DAYS:
        report.warn(f"the blank form was last checked against ORA's page {age} days ago ({FORM_CHECKED}); check "
                    f"{FORM_SOURCE} for a newer version")
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8")
    try:
        check_layout(xml)
    except FormError as e:
        report.fail(f"the pinned form's layout isn't what the builder expects: {e}")
    return path, xml


# --------------------------------------------------------------------------------------------------------------
# Output names, the guard, the render
# --------------------------------------------------------------------------------------------------------------

def output_stem(cfg, today):
    return f"{today:%y%m%d}_SDC_{cfg['name_tag']}-FY{cfg['fy']}"


def output_names(cfg, today):
    stem = output_stem(cfg, today)
    if cfg["files"] == "separate":
        return [stem + "_1of2.pdf", stem + "_2of2.pdf"]
    return [stem + ".pdf"]


def workbook_name(cfg, today):
    return output_stem(cfg, today) + "_by_month.xlsx"


def pdf_is_signed(path):
    with open(path, "rb") as fh:
        data = fh.read()
    return b"/ByteRange" in data or b"/Type /Sig" in data or b"/Type/Sig" in data


def older_pdfs(folder, cfg, outputs):
    pat = re.compile(r"^\d{6}_SDC_" + re.escape(cfg["name_tag"]) + r"[-_]FY" + re.escape(cfg["fy"])
                     + r"(_[12]of2)?\.pdf$", re.I)
    current = {os.path.basename(p).lower() for p in outputs}
    if not os.path.isdir(folder):
        return []
    return [fn for fn in sorted(os.listdir(folder)) if pat.match(fn) and fn.lower() not in current]


def render(jobs, timeout=RENDER_TIMEOUT, renderer=None):
    """word_render.ps1 in one Word session -> its RESULT dict. Raises SDCError."""
    renderer = renderer or RENDER_PS1
    if not os.path.isfile(renderer):
        raise SDCError([f"Word's renderer isn't at {renderer} (set renderer in sdc_defaults.toml, or rebuild with "
                        f"--no-render for the .docx only)"])
    fd, job_file = tempfile.mkstemp(suffix=".json", prefix="sdc_jobs_")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(jobs, fh)
    args = ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", renderer,
            "-JobFile", job_file]
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout)
    except FileNotFoundError:
        raise SDCError(["PowerShell isn't available, so Word can't render; rebuild with --no-render"])
    except subprocess.TimeoutExpired as e:
        out = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "replace")
        pid = re.search(r"WORD_PID: (\d+)", out or "")
        raise SDCError([f"Word didn't finish rendering in {timeout} s; its hidden instance (PID "
                        f"{pid.group(1) if pid else 'unknown'}) was left alone: close it from Task Manager if it "
                        f"stays"])
    finally:
        os.remove(job_file)
    res = None
    for line in p.stdout.splitlines():
        if line.startswith("RESULT: "):
            res = json.loads(line[8:])
    if p.returncode != 0 or res is None:
        err = (p.stderr or p.stdout or "").strip().splitlines()
        raise SDCError(["Word couldn't render: " + (err[0] if err else f"exit {p.returncode}")])
    jobs_out = res.get("jobs")
    res["jobs"] = jobs_out if isinstance(jobs_out, list) else [jobs_out]
    return res


# --------------------------------------------------------------------------------------------------------------
# The by-month tables (--tables): a check a person can read
# --------------------------------------------------------------------------------------------------------------

TABLE_KINDS = (("salary", "Salary"), ("impact", "Salary + benefits"))
XLSX_AUTHOR = "Andrey Markov"


def month_tables(plan, kind):
    """The fiscal year(s) the SDC touches, month by month: one dict per fiscal year with "fy", "accounts" (keys),
    "rows" [(ym, [per account], row total)] and "total" (per account, then the grand total last).

    kind "salary": each account's salary. kind "impact": what each account pays, salary plus benefits: the person's
    rate on a 3-account; nothing added on a 2-account (state benefits are funded separately) or any other type (not
    estimated). A month inside the window carries form 1's requested lines; every other month carries the current
    lines (form 2 restores them exactly). A permanent move has no end: its start's fiscal year, the requested lines
    from start on. A line's month is its annual amount / 12, rounded to the cent; the totals add the rounded months,
    so they match what a reader adds up."""
    form = plan["forms"][0]
    cur = {c["key"]: Decimal(c["amount"]) for c in form["current"]}
    req = {c["key"]: Decimal(c["amount"]) for c in form["requested"]}
    ret = {c["key"]: Decimal(c["amount"]) for c in plan["return_lines"]} if plan.get("return_lines") else None
    accounts = list(cur) + [k for k in req if k not in cur]
    if ret:
        accounts += [k for k in ret if k not in accounts]
    lo = month_index(plan["start"])
    hi = month_index(plan["end"]) if plan["end"] else month_index((fy_end(plan["start"]), 6))
    last = plan["end"] or plan["start"]

    def month(key, annual):
        m = annual / 12
        if kind == "impact" and account_type(key[0]) == "3":
            m = estimate_fringe(m, plan["rate"])[1]
        return cents(m)
    tables = []
    for e in range(fy_end(plan["start"]), fy_end(last) + 1):
        rows = []
        for i in range(12):
            ym = from_index(month_index((e - 1, 7)) + i)
            i_ym = month_index(ym)
            side = req if lo <= i_ym <= hi else (ret if ret and i_ym > hi else cur)
            vals = [month(k, side.get(k, Decimal(0))) for k in accounts]
            rows.append((ym, vals, sum(vals)))
        total = [sum(r[1][j] for r in rows) for j in range(len(accounts))]
        tables.append({"fy": f"{(e - 1) % 100:02d}-{e % 100:02d}", "accounts": accounts, "rows": rows,
                       "total": total + [sum(total)]})
    return tables


def table_notes(plan, cfg, kind):
    s, e, r = plan["start"], plan["end"], plan["return"]
    if plan.get("permanent"):
        first = (f"The SDC: permanent, the requested lines from {month_name(s)} on (no return form). Earlier months "
                 f"assume the current lines held since 1 July (another SDC in the same year isn't shown).")
    elif plan.get("return_lines"):
        first = (f"The SDC: {month_name(s)} to {month_name(e)} on the requested lines; form 2's lines from "
                 f"{first_of(r)}. Earlier months assume the current lines held since 1 July (another SDC in the "
                 f"same year isn't shown).")
    else:
        first = (f"The SDC: {month_name(s)} to {month_name(e)} on the requested lines; back to the current lines on "
                 f"{first_of(r)}. Other months assume the current lines held all fiscal year (another SDC in the "
                 f"same year isn't shown).")
    notes = [first,
             "Each month is the line's annual amount / 12 (payroll charges a twelfth a month), rounded to the cent, "
             "so a year's total can differ from the form's annual figure by a few cents."]
    if kind == "impact":
        rate = f"{plan['rate'] * 100:.2f}%"
        src = cfg.get("rate_source") or ("the input's benefits_rate" if not plan["rate_default"] else "the default")
        notes.append(f"Benefits are estimates at {rate} ({src}), added on 3-accounts only. A 2-account carries "
                     f"salary only: state benefits are funded separately. Other account types: benefits not "
                     f"estimated.")
    return notes


def table_lines(plan, cfg, kind):
    """The tables as text for the run's output."""
    title = dict(TABLE_KINDS)[kind]
    lines = []
    for t in month_tables(plan, kind):
        heads = [label(k) for k in t["accounts"]] + ["Total"]
        w = max(14, max(len(h) for h in heads) + 2)
        lines.append(f"{title} by month: {cfg['first_name']} {cfg['last_name']}, FY {t['fy']}")
        lines.append(f"  {'Month':<10}" + "".join(f"{h:>{w}}" for h in heads))
        for ym, vals, tot in t["rows"]:
            lines.append(f"  {month_name(ym):<10}" + "".join(f"{v:>{w},.2f}" for v in vals + [tot]))
        lines.append(f"  {'FY total':<10}" + "".join(f"{v:>{w},.2f}" for v in t["total"]))
    return lines + ["  " + n for n in table_notes(plan, cfg, kind)]


def _col(i):
    """0 -> A, 25 -> Z, 26 -> AA."""
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


XLSX_STYLES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<numFmts count="1"><numFmt numFmtId="164" formatCode="#,##0.00"/></numFmts>'
    '<fonts count="3"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    '<font><b/><sz val="11"/><name val="Calibri"/><family val="2"/></font>'
    '<font><i/><sz val="10"/><name val="Calibri"/><family val="2"/></font></fonts>'
    '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
    '</fills>'
    '<borders count="2"><border><left/><right/><top/><bottom/><diagonal/></border>'
    '<border><left/><right/><top style="thin"><color auto="1"/></top><bottom/><diagonal/></border></borders>'
    '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
    '<cellXfs count="7">'
    '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'                                    # 0 text
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'                      # 1 bold
    '<xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'            # 2 money
    '<xf numFmtId="164" fontId="1" fillId="0" borderId="1" xfId="0" applyNumberFormat="1" applyFont="1" '
    'applyBorder="1"/>'                                                                                 # 3 total
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="1" xfId="0" applyFont="1" applyBorder="1"/>'      # 4 total label
    '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/>'                      # 5 note
    '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1" applyAlignment="1">'
    '<alignment horizontal="right"/></xf>'                                                              # 6 heading
    '</cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _sheet_xml(plan, cfg, kind):
    """One worksheet: per fiscal year a title, a header row, 12 months (values) and a FY total row (=SUM formulas,
    with their values cached), then the notes."""
    title = dict(TABLE_KINDS)[kind]
    rows, ncols = [], 0

    def text(ref, s, style=0):
        return f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{_esc(s)}</t></is></c>'

    def num(ref, v, style=2):
        return f'<c r="{ref}" s="{style}"><v>{v}</v></c>'

    def add(cells):
        rows.append(f'<row r="{len(rows) + 1}">{"".join(cells(len(rows) + 1))}</row>')
    for t in month_tables(plan, kind):
        heads = [label(k) for k in t["accounts"]] + ["Total"]
        ncols = max(ncols, len(heads) + 1)
        add(lambda r: [text(f"A{r}", f"{title} by month: {cfg['first_name']} {cfg['last_name']}, FY {t['fy']}", 1)])
        add(lambda r: [text(f"A{r}", "Month", 1)] + [text(f"{_col(j + 1)}{r}", h, 6) for j, h in enumerate(heads)])
        first = len(rows) + 1
        for ym, vals, tot in t["rows"]:
            add(lambda r: [text(f"A{r}", month_name(ym))] +
                [num(f"{_col(j + 1)}{r}", v) for j, v in enumerate(vals + [tot])])
        last = len(rows)
        add(lambda r: [text(f"A{r}", "FY total", 4)] +
            [f'<c r="{_col(j + 1)}{r}" s="3"><f>SUM({_col(j + 1)}{first}:{_col(j + 1)}{last})</f><v>{v}</v></c>'
             for j, v in enumerate(t["total"])])
        add(lambda r: [])
    width = max(60, int((13 + 16 * (ncols - 1)) * 1.1))       # the notes wrap to the table's width
    for n in table_notes(plan, cfg, kind):
        for part in textwrap.wrap(n, width):
            add(lambda r: [text(f"A{r}", part, 5)])
    cols = '<col min="1" max="1" width="13" customWidth="1"/>'
    if ncols > 1:
        cols += f'<col min="2" max="{ncols}" width="16" customWidth="1"/>'
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheetPr><pageSetUpPr fitToPage="1"/></sheetPr>'
            f'<sheetViews><sheetView workbookViewId="0"/></sheetViews><sheetFormatPr defaultRowHeight="15"/>'
            f'<cols>{cols}</cols><sheetData>{"".join(rows)}</sheetData>'
            '<pageMargins left="0.7" right="0.7" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>'
            '<pageSetup orientation="portrait" fitToWidth="1" fitToHeight="0"/></worksheet>')


def write_workbook(path, plan, cfg):
    """The two tabs ("Salary", "Salary + benefits") as an Excel workbook, written with the standard library (an
    .xlsx is a zip of XML parts). Author: XLSX_AUTHOR. Written through a temp file in the same folder."""
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    main_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    rel_ns = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    pkg_rel = "http://schemas.openxmlformats.org/package/2006/relationships"
    sheets = "".join(f'<sheet name="{_esc(name)}" sheetId="{i}" r:id="rId{i}"/>'
                     for i, (_, name) in enumerate(TABLE_KINDS, 1))
    parts = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
                      'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
                      for i in range(1, len(TABLE_KINDS) + 1)) +
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/docProps/core.xml" '
            'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/></Types>',
        "_rels/.rels":
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{pkg_rel}">'
            f'<Relationship Id="rId1" Type="{rel_ns}/officeDocument" Target="xl/workbook.xml"/>'
            '<Relationship Id="rId2" '
            'Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" '
            'Target="docProps/core.xml"/></Relationships>',
        "docProps/core.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
            'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
            f'<dc:title>SDC by month</dc:title><dc:creator>{XLSX_AUTHOR}</dc:creator>'
            f'<cp:lastModifiedBy>{XLSX_AUTHOR}</cp:lastModifiedBy>'
            f'<dcterms:created xsi:type="dcterms:W3CDTF">{now}</dcterms:created>'
            f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now}</dcterms:modified></cp:coreProperties>',
        "xl/workbook.xml":
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="{main_ns}" '
            f'xmlns:r="{rel_ns}"><bookViews><workbookView/></bookViews><sheets>{sheets}</sheets>'
            '<calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>',
        "xl/_rels/workbook.xml.rels":
            f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="{pkg_rel}">'
            + "".join(f'<Relationship Id="rId{i}" Type="{rel_ns}/worksheet" Target="worksheets/sheet{i}.xml"/>'
                      for i in range(1, len(TABLE_KINDS) + 1)) +
            f'<Relationship Id="rId{len(TABLE_KINDS) + 1}" Type="{rel_ns}/styles" Target="styles.xml"/>'
            '</Relationships>',
        "xl/styles.xml": XLSX_STYLES,
    }
    for i, (kind, _) in enumerate(TABLE_KINDS, 1):
        parts[f"xl/worksheets/sheet{i}.xml"] = _sheet_xml(plan, cfg, kind)
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in parts.items():
            z.writestr(name, xml.encode("utf-8"))
    _save(path, buf.getvalue())


# --------------------------------------------------------------------------------------------------------------
# The build
# --------------------------------------------------------------------------------------------------------------

class Result:
    def __init__(self):
        self.report = Report()
        self.cfg = self.plan = None
        self.outputs, self.docx, self.images, self.older = [], [], [], []
        self.work = ""
        self.workbook = ""            # the by-month workbook (--tables), once written
        self.tables = []              # the same tables as text, for the run's output


def build(input_path, out_dir=None, work_dir=None, force=False, do_render=True, today=None,
          defaults_path=DEFAULTS_FILE, data=None, tables=False):
    """input_path: the SDC's .toml. data: the input already parsed (input_path is then only a name, and out_dir
    is required). tables: also write the by-month workbook next to the PDF (with --no-render too), only when the
    whole build succeeds."""
    res = Result()
    rep = res.report
    today = today or datetime.date.today()
    if data is None:
        try:
            with open(input_path, "rb") as fh:
                data = tomllib.load(fh)
        except FileNotFoundError:
            rep.fail(f"no such input file: {input_path}")
            return res
        except tomllib.TOMLDecodeError as e:
            rep.fail(f"{os.path.basename(input_path)} isn't valid TOML: {e}")
            return res
    elif not out_dir:
        rep.fail("build(data=...) needs out_dir")
        return res
    try:
        defaults = load_defaults(defaults_path)
    except SDCError as e:
        rep.fail(str(e))
        return res
    form_path, blank = load_form(rep, today)
    try:
        logo = ensure_logo(defaults, rep)
    except SDCError as e:
        rep.fail(str(e))
    res.cfg, res.plan = read_input(data, defaults, rep)
    if rep.fails:
        return res
    cfg, plan = res.cfg, res.plan

    out_dir = os.path.abspath(out_dir or os.path.dirname(os.path.abspath(input_path)))
    names = output_names(cfg, today)
    targets = [os.path.join(out_dir, n) for n in names]
    book = os.path.join(out_dir, workbook_name(cfg, today)) if tables else ""
    if book and os.path.exists(book):
        try:
            with open(book, "r+b"):
                pass
        except OSError:
            rep.fail(f"{os.path.basename(book)} can't be replaced: it's open in another program (Excel?) or "
                     f"read-only. Close it and run again")
    for t in targets:
        if not os.path.exists(t):
            continue
        try:
            if not force and pdf_is_signed(t):
                rep.fail(f"{os.path.basename(t)} is signed; a rebuild would replace the signed copy (use --force "
                         f"to do it anyway)")
            elif do_render:
                with open(t, "r+b"):        # can it be replaced? Checked before the render, not after it
                    pass
        except OSError:
            rep.fail(f"{os.path.basename(t)} can't be replaced: it's open in another program (Foxit?) or read-only. "
                     f"Close it and run again")
    if rep.fails:
        return res

    res.work = work = os.path.abspath(work_dir or os.path.join(tempfile.gettempdir(), "sdc_work",
                                                               names[0][:-4]))
    os.makedirs(work, exist_ok=True)
    forms = plan["forms"]
    filled = []
    for k, form in enumerate(forms, 1):
        comment = cfg["comments"] if k == 1 else cfg["return_comments"]
        filled.append(fill_form(blank, form_values(cfg, plan, form), f"{plan['salary']:,}", k, len(forms),
                                comment))
    if cfg["files"] == "merged":
        docs = [(merge_forms(filled), names[0], len(forms))]
    else:
        docs = [(x, n, 1) for x, n in zip(filled, names)]
    jobs = []
    for xml, name, pages in docs:
        docx = os.path.join(work, name[:-4] + ".docx")
        try:
            write_docx(form_path, xml, docx, logo)
        except FormError as e:
            rep.fail(f"the pinned form's layout isn't what the builder expects: {e}")
            return res
        res.docx.append(docx)
        jobs.append({"docx": docx, "pdf": os.path.join(work, name), "image_dir": work,
                     "image_prefix": name[:-4], "pages": pages})
    if not do_render:
        rep.note("not rendered (--no-render): the filled .docx is in the work folder; no PDF was written")
        _write_tables(res, book)
        return res

    try:
        out = render([{k: j[k] for k in ("docx", "pdf", "image_dir", "image_prefix")} for j in jobs],
                     renderer=defaults.get("renderer"))
    except SDCError as e:
        rep.fail(str(e))
        return res
    for job, got in zip(jobs, out["jobs"]):
        if got.get("pages") != job["pages"]:
            rep.fail(f"{os.path.basename(job['pdf'])} rendered to {got.get('pages')} page(s), not {job['pages']}: "
                     f"something overflowed the form (a long job title or comment?); see the page images in "
                     f"{work}")
        res.images += got.get("images") or []
    if out.get("word_left_running"):
        rep.warn("Word's hidden instance was still running after the render; close it from Task Manager if it stays")
    if rep.fails:
        return res
    for job, t in zip(jobs, targets):
        try:
            os.makedirs(out_dir, exist_ok=True)
            shutil.copyfile(job["pdf"], t)
        except OSError as e:
            rep.fail(f"couldn't write {t} ({e.strerror}); the built PDF is in the work folder, {work}")
            return res
        res.outputs.append(t)
    res.older = older_pdfs(out_dir, cfg, res.outputs)
    _write_tables(res, book)
    return res


def _write_tables(res, book):
    """The by-month workbook and its text, when --tables asked for them."""
    if not book:
        return
    try:
        os.makedirs(os.path.dirname(book), exist_ok=True)
        write_workbook(book, res.plan, res.cfg)
    except OSError as e:
        res.report.fail(f"couldn't write {book} ({e.strerror})")
        return
    res.workbook = book
    res.tables = [line for kind, _ in TABLE_KINDS for line in table_lines(res.plan, res.cfg, kind) + [""]]


# --------------------------------------------------------------------------------------------------------------
# The command
# --------------------------------------------------------------------------------------------------------------

def _impact_lines(rows):
    out = [f"    {'Project':<14}{'Salary':>12}{'Benefits':>22}{'Total':>12}"]
    for row in rows:
        if row["type"] == "3":
            b = money(row["benefits"], True)
        elif row["type"] == "2":
            b = "no draw (state)"     # benefits post, funded separately; they don't draw on the 2-account's funds
        else:
            b = "not estimated"
        out.append(f"    {label(row['key']):<14}{money(row['salary'], True):>12}{b:>22}{money(row['total'], True):>12}")
    return out


def _target_lines(plan, perm, yearly, rate):
    """The summary's amount, monthly and on-target lines (a move with a target)."""
    S, tk = plan["salary"], plan["target"]
    lines = []
    if plan.get("percent") is not None:
        lines.append(f"  Percent {plan['percent'].normalize():f}% of the {S:,} salary: {money(plan['amount'])} a year "
                     f"in salary.")
    elif plan["basis"] == "total":
        lines.append(f"  Amount {money(plan['amount'])}{yearly} with benefits at {rate}: salary target "
                     f"{money(plan['salary_target'])}{yearly}.")
    else:
        lines.append(f"  Amount {money(plan['amount'])}{yearly} in salary.")
    if perm:
        lines.append(f"  The form puts {plan['target_annual']:,} a year on {label(tk)} (payroll charges a twelfth, "
                     f"{money(plan['monthly'])}, each month).")
    else:
        lines.append(f"  Monthly {plan['monthly']:,} (whole dollars), so the form puts {plan['target_annual']:,} a year "
                     f"on {label(tk)}.")
    tail = f" (with benefits {money(plan['total_on_target'])})" if plan["basis"] == "total" else ""
    where = "a year" if perm else "in the window"
    lines.append(f"  On the target {where}: {money(plan['on_target'])} in salary{tail}; moved "
                 f"{money(plan['moved'])}; gap to target {money(plan['gap'], True)}.")
    return lines


def summary(cfg, plan):
    S, n = plan["salary"], plan["n"]
    s, e, r = plan["start"], plan["end"], plan["return"]
    tk, ak = plan["target"], plan["absorbing"]
    perm = plan.get("permanent")
    if perm:
        when = f"permanent from {first_of(s)} (one-way; no return form)"
    else:
        after = (f"form 2's lines from {first_of(r)}" if plan.get("return_lines") else
                 f"return to base {first_of(r)}")
        when = f"{month_name(s)} to {month_name(e)} ({n} month{'s' if n != 1 else ''}), {after}"
    given = plan.get("lines_given")
    lines = [
        f"SDC for {cfg['first_name']} {cfg['last_name']}, FY {cfg['fy']}: {when}",
        f"  Salary {S:,}. The new lines are given in full (requested): no single target or absorbing line." if given
        else f"  Salary {S:,}. Target {label(tk)} ({TYPE_NAMES[plan['target_type']]}); absorbing line {label(ak)}.",
    ]
    yearly = " a year" if perm else ""
    rate = f"{plan['rate'] * 100:.2f}%" + (" (default)" if plan["rate_default"] else "")
    if any(r["type"] == "3" for r in plan["impact"]):
        lines.append(f"  Benefits rate {rate}: {cfg.get('rate_source', '')}.")
    if not given:                             # lines in full have no amount or target: the forms below say it all
        lines += _target_lines(plan, perm, yearly, rate)
    if perm:
        lines.append(f"  Impact per year (estimates; benefits at {rate}):")
        lines += _impact_lines(plan["impact"])
        fm = plan["fy_months"]
        lines.append(f"  Impact for the rest of FY {cfg['fy']}, {month_name(s)} to "
                     f"{month_name((fy_end(s), 6))} ({fm} month{'s' if fm != 1 else ''}):")
        lines += _impact_lines(plan["impact_fy"])
    else:
        lines.append(f"  Impact over the window (estimates; benefits at {rate}):")
        lines += _impact_lines(plan["impact"])
        if plan.get("return_lines"):
            fm = plan["fy_months"]
            lines.append(f"  Impact for FY {cfg['fy']}, {month_name(s)} to {month_name((fy_end(s), 6))} ({fm} months: "
                         f"the window, then form 2's lines):")
            lines += _impact_lines(plan["impact_fy"])
            lines.append("  After the return, per year, against the current lines:")
            lines += _impact_lines(plan["impact_after"])
    m = len(plan["forms"])
    for k, form in enumerate(plan["forms"], 1):
        side = lambda ls: "; ".join(f"{label(c['key'])} {c['amount']:,}" for c in ls)
        lines.append(f"  Form {k} of {m}, effective {form['effective']}: current {side(form['current'])} | requested "
                     f"{side(form['requested'])}")
    if perm or given:
        share = lambda ls: "; ".join(f"{label(c['key'])} {Decimal(c['amount']) * 100 / S:.2f}%" for c in ls)
        rl = plan.get("return_lines")
        back = ("" if perm else f" | from {first_of(r)} {share(rl)}" if rl
                else f" | back to the current shares on {first_of(r)}")
        lines.append(f"  Shares of the salary: now {share(plan['forms'][0]['current'])} | from {first_of(s)} "
                     f"{share(plan['forms'][0]['requested'])}{back}")
    return lines


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Fill the College of Engineering's SDC form from a TOML file.")
    ap.add_argument("input", nargs="?", help="the SDC's .toml file")
    ap.add_argument("--fringe", type=float, metavar="AMOUNT",
                    help="no form: estimate the benefits on a salary amount (or, with --from-total, the salary in "
                         "a salary-plus-benefits total) and stop")
    ap.add_argument("--rate", type=float, help="with --fringe: the benefits rate as a fraction (default: "
                                               "sdc_defaults.toml)")
    ap.add_argument("--from-total", action="store_true", help="with --fringe: AMOUNT is salary plus benefits")
    ap.add_argument("--out", help="folder for the PDF (default: the input file's folder)")
    ap.add_argument("--work", help="folder for the filled .docx and page images (default: a temp folder)")
    ap.add_argument("--force", action="store_true", help="overwrite a signed PDF of the same name")
    ap.add_argument("--no-render", action="store_true", help="fill the .docx only; no Word, no PDF")
    ap.add_argument("--today", type=datetime.date.fromisoformat,
                    help="the build date for the file name, YYYY-MM-DD (default: today)")
    ap.add_argument("--tables", action="store_true",
                    help="also write <name>_by_month.xlsx next to the PDF and print it: the fiscal year month by "
                         "month, one column per account, with tabs for salary and for salary plus benefits; a check "
                         "a person can read")
    a = ap.parse_args(argv)
    if a.fringe is not None:
        try:
            rate = _rate(a.rate)
            shown = f"{rate * 100:.2f}%" + (" (default)" if a.rate is None else "")
            if a.from_total:
                s = salary_from_total(a.fringe, rate)
                print(f"Total {money(Decimal(str(a.fringe)))} at {shown}: salary {cents(s):,.2f}, benefits "
                      f"{cents(Decimal(str(a.fringe)) - s):,.2f} (estimate)")
            else:
                b, t = estimate_fringe(a.fringe, rate)
                print(f"Salary {money(Decimal(str(a.fringe)))} at {shown}: benefits {cents(b):,.2f}, total "
                      f"{cents(t):,.2f} (estimate)")
        except SDCError as e:
            print(f"FAIL: {e}")
            return 1
        return 0
    if not a.input:
        ap.error("give the SDC's .toml file (or --fringe AMOUNT)")
    res = build(a.input, a.out, a.work, a.force, not a.no_render, a.today, tables=a.tables)
    rep = res.report
    if res.plan:
        print("\n".join(summary(res.cfg, res.plan)))
    if res.tables:
        print("\n" + "\n".join(res.tables))
    for w in rep.warns:
        print(f"WARN: {w}")
    for f in rep.fails:
        print(f"FAIL: {f}")
    for n in rep.notes:
        print(f"NOTE: {n}")
    if rep.fails:
        print("Nothing written." if not res.outputs else "Written before the failure: " + ", ".join(res.outputs))
        return 1
    for p in res.outputs:
        print(f"Wrote {p}")
    if res.workbook:
        print(f"Wrote {res.workbook}")
    if res.work:
        print(f"Work folder (filled .docx, page images): {res.work}")
    for img in res.images:
        print(f"  page image: {img}")
    if res.older:
        print("Older SDC PDFs for this person and FY in that folder (not removed): " + ", ".join(res.older))
    return 0


if __name__ == "__main__":
    sys.exit(main())
