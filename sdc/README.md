# sdc: the Salary Distribution Change (SDC) maker

`build_sdc.py` fills the NC State College of Engineering's **Salary Distribution Change (SDC) form** (the Office of
Research Administration's Word form) from one small text file. You give it a person's annual base salary, the amount
you want on a target project over a window of whole months, and their current funding lines. It works out the
whole-dollar monthly split, fills the start form and the return-to-base form, and has Word render them to one 2-page
PDF, ready to sign. It also makes **permanent (one-way) moves**, by amount or by percent of salary: one form, no
return. When a change moves several lines at once, you can write the new lines out in full (`requested`), and a
temporary move can return to a different set of lines (`return_requested`). It makes the PDF and stops: nothing is
emailed or submitted.

`build_fringe_rates.py` is its companion: it reads WRS P3 payroll reports and works out each person's benefits
(fringe) rate, so the SDC maker can estimate what a move costs each account.

**Unofficial**: not an NC State product, and not endorsed by ORA. Check every form before you sign it.

## Requirements

- **Windows with Microsoft Word**, for the PDF: Word renders the filled form through `word_render.ps1`. Without Word,
  `--no-render` writes the filled Word file only.
- **Python 3.11 or newer** (the other tools in this repo need less). Standard library only: nothing to install.
- **Internet on the first run.** It downloads ORA's blank form and NC State's official logo into `form/` beside the
  script, and checks each against a SHA-256 fingerprint pinned in `build_sdc.py`.

## Keep your data out of the repo

The input files, the PDFs, the by-month workbooks and the rates file all hold names, employee IDs and salaries.
**Keep them in a private folder outside your clone**, and send the output there with `--out`.

- The repo's `.gitignore` is a backstop: it keeps PDFs, Word and Excel files out of git, and every `.csv` and `.toml`
  in `sdc/` except the four examples.
- `build_fringe_rates.py` refuses to write its rates file inside this folder.
- Before you build your own rates, point `fringe_rates` in `sdc_defaults.toml` at your private folder.

## Quick start

1. **Set your department** in `sdc_defaults.toml`: `dept_name` (the form's Dept Name box) and `ouc` (your 6-digit
   OUC). The build FAILs while either is blank.
2. **Build the example**, a made-up person (Andrey Markov, ID 990000001) on two made-up projects:

   ```
   cd sdc
   python build_sdc.py example_sdc.toml --out C:\path\to\a\private\folder --tables
   ```

   (On Windows, `py` works in place of `python`; see the main README.)

It prints the split, the per-project impact (estimates), both forms' lines and any warnings, then writes
`<YYMMDD>_SDC_AndreyMarkov-FY26-27.pdf` and, with `--tables`, its by-month workbook. For the example: a salary of
111,000 and 22,220 on 300999-00001 from January to May gives a monthly of 4,444, so the form puts 53,328 a year on
the target and 57,672 on 200999. The return form is effective 06/01/2027. The benefits estimate uses Markov's 32.00%
from `fringe_rates_example.csv`.

3. **Make your own:** copy `example_sdc.toml` to your private folder, fill it in, and run it the same way.

Other options: `--work DIR` keeps the filled Word file and one PNG per page (default: a temp folder); `--no-render`
fills the Word file only; `--force` replaces a signed PDF of the same name; `--today YYYY-MM-DD` sets the date in the
file name. **Benefits on their own:** `python build_sdc.py --fringe 12345 --rate 0.31` prints the benefits and total
on a salary amount; add `--from-total` to go the other way.

## The input file

One TOML file per SDC. Keep it next to its PDF as the record. The example, with what each key means:

```toml
last_name   = "Markov"
first_name  = "Andrey"
employee_id = "990000001"           # required, in quotes (keeps leading zeros)
job_title   = "Mathematician"       # optional
salary      = 111000                # annual base, whole dollars
amount      = 22220                 # the TOTAL on the target over the window (not the extra moved)
amount_basis = "salary"             # "salary" or "total"; required for a 3-account target
start = "2027-01"                   # first month (effective the 1st)
end   = "2027-05"                   # last month (back to base on the 1st of the next)

current   = [ { project = "200999", amount = 111000 } ]
target    = { project = "300999", phase = "00001" }
absorbing = { project = "200999" }  # optional when only one current line isn't the target
```

Optional keys: `benefits_rate` (a fraction, such as 0.31), `files` (`"merged"`, the default, or `"separate"` for two
PDFs), `appointment` (`"9-month"` or `"12-month"`), `dept_name`, `ouc`, `fte` (these three override
`sdc_defaults.toml`), `other_salary_expenses` and `work_against` (`"Y"` or `"N"`; blank if left out), `supplement`,
`comments` (both forms) and `return_comments` (form 2 only); `permanent`, `percent`, `requested` and `return_requested` (below). An unknown key FAILs. A phase may be written `"00001"` or
`"-00001"`; the form prints `-00001`.

## The calculation

1. The salary target: the amount (`amount_basis = "salary"`), or amount / (1 + rate) (`"total"`).
2. The monthly: the whole dollar nearest the target / the months in the window (a half-dollar rounds up).
3. The form puts 12 x the monthly a year on the target line (payroll charges a twelfth of the annual figure each
   month, 9-month faculty included).
4. Every other current line is unchanged; the absorbing line takes the remainder, so both sides total the salary. The
   absorbing line may be a new project. A line that ends at 0 is left off the requested side.
5. The return form is effective the 1st of the month after `end`, with the two sides swapped exactly.

## Permanent (one-way) moves

Set `permanent = true` and leave `end` out. The tool fills one form, effective the 1st of `start` ("Request 1 of 1"),
and renders a 1-page PDF; there is no return form. Give the target's new share in one of two ways:

- **`amount`**: the target's new **annual** amount (salary, or salary plus benefits with `amount_basis = "total"`);
- **`percent`**, in place of `amount`: the target's new share of the salary, `percent = 25` for 25% (no quotes, no
  `%` sign). The form shows it as dollars. It's a share of salary, so `amount_basis` isn't needed.

```toml
permanent = true
start   = "2027-01"                 # effective 01/01/2027; no end
percent = 25                        # or: amount = 27750 (a year)
current   = [ { project = "200999", amount = 111000 } ]
target    = { project = "300999", phase = "00001" }
absorbing = { project = "200999" }
```

- **The form carries the annual figure as is**, in whole dollars, with no x12 rounding: a permanent move has no window
  to add up, so 100% of 100,000 is 100,000. Cents round to the dollar, with a WARN. The absorbing line takes the rest.
- The run prints the impact per year and for the rest of the fiscal year (start to 30 June), and both sides' shares of
  the salary. With `--tables`, the start's fiscal year shows the current lines before `start` and the new ones after.
- **Leaving `end` out is not enough:** without `permanent = true` it FAILs, so a forgotten `end` can't turn a
  temporary move into a permanent one.

With the rest of `example_sdc.toml` as it is (Markov's salary, 111,000), this puts 27,750 on 300999-00001 and 83,250
on 200999, from 01/01/2027.

## Setting every line at once (`requested`)

When a change moves more than one line at once, one target and one absorbing line can't say it. Give `requested`, the
new lines written like `current`, in place of `target`, `absorbing`, `amount`, `percent` and `amount_basis`:

```toml
permanent = true
start     = "2027-01"
current   = [ { project = "200999", amount = 111000 } ]
requested = [ { project = "300999", phase = "00001", amount = 55500 },
              { project = "300999", phase = "00002", amount = 55500 } ]
```

- Both sides must sum to the salary, in whole dollars. **Leave a line out of `requested` to take it to 0** (a line of
  0 FAILs).
- A line that goes up must be a 2-account or a lower-level 3-account (the target rule); a line that goes down or stays
  may be any type.
- It FAILs beside any of the five keys it replaces, or when `requested` is the same as `current`.
- **Permanent** (with `permanent = true`, as above): one form, like any permanent move. The run prints the impact on
  every line (per year and for the rest of the fiscal year) and both sides' shares.
- **Temporary** (leave `permanent` out; give `start` and `end`): two forms, as for any temporary move. Form 1,
  effective the 1st of `start`, puts the `requested` lines in place; form 2, effective the 1st after `end`, swaps the
  sides exactly, so the current lines come back, a dropped line included. The temporary-move checks apply too.

With Markov's salary (111,000), the example above puts 55,500 on each phase of 300999 and nothing on 200999, from
01/01/2027.

**Form 2 to other lines (`return_requested`).** On a temporary move with `requested`, give `return_requested`
(written like `current`) and form 2 goes to those lines instead of restoring the current ones. Use it when a person
moves from one funding mix to another in two steps, for example all on one line for part of the year and then all on
another:

```toml
start     = "2027-01"
end       = "2027-03"                 # form 2 effective 04/01/2027
current   = [ { project = "200999", amount = 111000 } ]
requested = [ { project = "300999", phase = "00001", amount = 111000 } ]
return_requested = [ { project = "300999", phase = "00002", amount = 111000 } ]
```

- The same rules: it sums to the salary; a line left out goes to 0; a line that goes up from `requested` must be a
  2-account or a lower-level 3-account. It FAILs on a permanent move, without `requested`, or when it's the same as
  `requested`.
- The run adds the impact for the start's fiscal year (the window, then form 2's lines to 30 June) and the per-year
  change after the return against the current lines.

## Checking an SDC by month (`--tables`)

Optional: add `--tables` to a run. It writes `<YYMMDD>_SDC_<FirstLast>-FY<yy-yy>_by_month.xlsx` next to the PDF and
prints the same tables. It's a way to check that the SDC does what you meant before you sign it: for each month of the
fiscal year, what every account carries.

**Two tabs**, the same layout on each: one row per month (July to June), one column per account on the form, a Total
column, and a **FY total** row at the bottom.

| Tab | Each entry |
|---|---|
| **Salary** | The account's salary that month |
| **Salary + benefits** | What the account pays that month: salary plus benefits at the person's rate on a 3-account. A 2-account shows salary only (see Account types); any other account shows salary only (benefits not estimated) |

**How the months are worked out:**
- Months inside the SDC's window carry form 1's requested lines. Every other month carries the current lines, which
  form 2 restores exactly.
- With `return_requested`, the months after `end` carry form 2's lines instead. Months before `start` still assume
  the current lines; if one was charged differently, correct it by hand.
- Each month is the line's annual amount / 12, rounded to the cent, so a year's total can differ from the form's
  annual figure by a few cents.
- The month figures are values; the FY total row is `=SUM` formulas, so Excel adds them up.
- A window that crosses 30 June gives one table per fiscal year on each tab.
- Months outside the window assume the current lines held all year. Another SDC in the same year isn't shown.
- Benefits figures are estimates, at the rate the run reports.

**What to check:**
- The target's column carries the monthly in the window's months, and nothing (or its old amount) outside them.
- Each row's Total is the person's monthly salary.
- The FY total row matches what the SDC was meant to move.

For the example: 200999 shows 9,250.00 from July to December and in June, and 4,806.00 from January to May;
300999-00001 shows 4,444.00 from January to May. The FY totals are 88,780.00 and 22,220.00.

The workbook holds the person's name and salary but no employee ID. Its author is set to Andrey Markov.

## Account types

This is how the tool sorts projects by number. It is the tool's rule, not a statement of NC State policy: if your
accounts work differently, check the results by hand.

| Type | Range | Benefits estimated | As the target |
|---|---|---|---|
| 2-account (state appropriated) | 200000 to 249999 | "no draw (state)": benefits post but are funded separately | yes; the amount is salary (`"total"` FAILs) |
| Lower-level 3-account | 300000 to 349999 | yes | yes; `amount_basis` must say `"salary"` or `"total"` |
| Anything else | | "not estimated" | no (allowed as a non-target line) |

## The benefits rate

Used only for 3-account lines (the impact estimates, and a `"total"` amount). In order:

1. `benefits_rate` in the input file, if given.
2. The person's own rate from the rates file (`fringe_rates` in `sdc_defaults.toml`), built by
   `build_fringe_rates.py` (below).
   - **By employee ID first:** a row whose `employee_id` equals the input's is the person.
   - **Then by name:** a row matches when every word of the input's first and last names is in its name (Agner Erlang
     matches "Erlang,Agner Krarup"). Exactly one row must match, so "Andrey" alone can't tell Markov from Kolmogorov;
     and a name match that holds a different employee ID isn't the person.
   - The run prints which rate it used.
3. The backup default, `benefits_rate` in `sdc_defaults.toml` (33.37%), with a WARN that says why the person's own
   rate wasn't used.

Every benefits figure is an estimate.

## Building the rates file

`build_fringe_rates.py` needs real **P3 reports** from WRS ("Detailed Payroll Transactions by Project"), exported as
`.xls`. There is no made-up P3 here; `fringe_rates_example.csv` shows what the builder writes.

```
python build_fringe_rates.py [P3.xls ...] [--settings FILE] [--out CSV]
```

With no files given, it reads the latest P3 for each project in `sdc_defaults.toml`:

| Setting | What it is |
|---|---|
| `projects` | The projects whose latest P3 it reads, e.g. `["200999", "300999"]` |
| `p3_folder` | Where you keep the P3 exports, each named `<YYMMDD>_WRS_P3_<project>.xls` (YYMMDD is the report's As-of date); the latest date wins, and a same-day re-pull named `..._HHMM.xls` comes after the first. `""` means you give the files on the command line |
| `personnel` | A CSV with `name` (exactly as the P3 prints it, "Last,First Middle") and `employee_id`; see `personnel_template.csv`. `""` for no IDs |
| `fringe_rates` | The CSV it writes: the same file `build_sdc.py` reads. `--out` overrides it. It must be outside this folder |

- **The rules:** only Regular Monthly Pay counts; a person's lines on one project are summed first; a project whose
  regular pay carries $0 in benefits is left out (noted); across projects, total benefits / total salary. Rates under
  12% or over 55% get a note.
- **It FAILs, and writes nothing,** when a P3's own arithmetic doesn't tie (each line, the section totals, the grand
  total, the summary table), when a setting is wrong, when a P3 or the personnel file is missing, or when the output
  would land inside this folder.
- A WRS ".xls" is really an HTML table; the builder reads it with Python's standard library.
- Rerun it after pulling new P3s.

## The form and the logo

The first run downloads two files into `form/`:

- **ORA's blank SDC form**, from ORA's site;
- **NC State's official 2x2 brick logo**, from the university's brand site. Only that one image is read out of the
  logo pack, in memory.

Each is saved only if its bytes match the SHA-256 pinned in `build_sdc.py`, and every run checks both again. Downloads
are HTTPS only, with a timeout and size limits. ORA's form carries a squeezed copy of the logo; every build replaces
it with the official brick at its own proportions. The pinned form itself is never changed.

If ORA posts a new version of the form, its fingerprint no longer matches and the build FAILs rather than fill a form
it hasn't been checked against. The run WARNs when the pin was last checked more than 180 days ago. ORA's page:
<https://engr.ncsu.edu/ora/post-award/>.

Settings: `renderer` and `logo` in `sdc_defaults.toml` can point at your own copies; leave them `""` to use
`word_render.ps1` beside the script and the downloaded logo.

## Checks

**FAIL** (nothing written): the lines don't sum to the salary; a missing name, employee ID or start; start after end;
a target bigger than the window's salary, or an absorbing line that would go negative; a dollar value that isn't a
plain number (or isn't whole dollars on a line); a missing or malformed project number; a 3-account target without
`amount_basis`, or a 2-account target with `"total"`; a target outside the two account types; no `end` on a move
that isn't `permanent = true`, or a permanent move with an `end`, `return_comments` or both `amount` and `percent`; a
`percent` that isn't above 0 and up to 100, or on a temporary move; `requested` beside a key it replaces, the same as
`current`, not summing to the salary, or raising a line outside the two account types; `return_requested` on a
permanent move, without `requested`, the same as `requested`, not summing to the salary, or raising a line outside
the two account types; an unknown key; more than 6 lines a side; a blank Dept Name or OUC; a form that no
longer matches its fingerprint or its box labels; a logo that isn't the official one; a download that fails or doesn't
match; no renderer where the settings say; a render that isn't one page a form; a signed PDF of the same name (unless
`--force`); a PDF (or, with `--tables`, a workbook) of the same name that's open in another program or read-only.

**WARN**: the backup rate was used (with the reason); rounding moved the amount off the target by a cent or more; the
SDC spans 30 June (a 1 July raise would make the return form's dollars wrong); the form's pin was last checked more
than 180 days ago; a 9-month appointment with June, July or August in the window; comments longer than 180
characters.

## Files

| File | What |
|---|---|
| `build_sdc.py` | The SDC maker: the calculation, the benefits estimates, the form fill and the command |
| `build_fringe_rates.py` | The fringe-rate builder: its own P3 reader, the rates and the command |
| `word_render.ps1` | Renders the filled form through Word, in its own hidden Word instance; it never closes your own Word |
| `sdc_defaults.toml` | The settings: Dept Name, OUC, FTE, the backup rate, the rates file, what the builder reads, the renderer and logo |
| `example_sdc.toml` | The made-up example SDC (Andrey Markov) |
| `fringe_rates_example.csv` | What `build_fringe_rates.py` writes, for three made-up people |
| `personnel_template.csv` | The personnel file's columns, with the same three made-up people |

The made-up people are Andrey Markov (990000001), Andrey Kolmogorov (990000002) and Agner Erlang (990000003). The
projects 200999 and 300999 are made up too.

## What it doesn't make

These are real SDCs that ORA's form handles, but this tool doesn't produce them; fill the form by hand:

- **Windows shorter than a month.** The tool works in whole months, by design.
- **Targets other than 2-accounts and lower-level 3-accounts** (they can still appear as other lines on the form).
- **Administrative supplements**, planned for a future release. For now the `supplement` key only fills the form's
  Salary Supplement box, and the split covers the annual base salary.

It also stops at the PDF: nothing is emailed or submitted.
