"""Build the held-out test set: 10 tables from DSBench workbook sheets not used in the first set.

60 tasks, 6 per table: 4 answerable and 2 that the table cannot answer as asked. Questions are
worded the way a person might type them, so most do not repeat the column names. Each answerable
task has a contract ("oracle plan"); its expected value is computed with pandas and must agree with
an independent SQLite computation, otherwise the build fails.

The agent code was frozen before the questions were written; provenance.json stores its hashes.
Requires pyxlsb (pip install pyxlsb) because two tables come from .xlsb workbooks.

    python data/build_holdout.py --dsbench-root PATH_TO_EXTRACTED_DSBENCH/data
"""
import argparse
import hashlib
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from dataproof.core import execute_plan, load_table
from dataproof.verifier import sql_recompute, values_match

FROZEN = ["dataproof/core.py", "dataproof/verifier.py", "dataproof/codegen_agent.py"]


def sheet(root, competition, name, pattern="*.xls*"):
    for book in sorted((root / competition).glob(pattern)):
        excel = pd.ExcelFile(book)
        if name in excel.sheet_names:
            return book.name, excel.parse(name, header=None)
    raise SystemExit(f"Sheet {name!r} not found for competition {competition}")


def day(series):
    return pd.to_datetime(series).dt.strftime("%Y-%m-%d")


def wide(raw, rows, first, last):
    """Rows of a time-series sheet -> one column per label."""
    return pd.DataFrame({label: list(raw.iloc[r, first:last + 1]) for label, r in rows.items()})


def build_tables(root):
    out = {}
    book, raw = sheet(root, "00000015", "Data")
    t = raw.iloc[1:].copy(); t.columns = list(raw.iloc[0])
    t["DATE"] = (pd.Timestamp("1899-12-30") + pd.to_timedelta(t["DATE"].astype(int), unit="D")).dt.strftime("%Y-%m-%d")
    out["weather"] = ("00000015", book, "Data", t)

    book, raw = sheet(root, "00000015", "Cities")
    t = raw.iloc[3:21].copy(); t.columns = list(raw.iloc[2])
    out["cities"] = ("00000015", book, "Cities", t)

    book, raw = sheet(root, "00000011", "Data")
    t = raw.iloc[38:105, 1:7].copy(); t.columns = list(raw.iloc[37, 1:6]) + ["Knockout Stage"]
    t["Date"] = day(t["Date"])
    out["games"] = ("00000011", book, "Data", t)

    book, raw = sheet(root, "00000009", "Scoring")
    t = raw.iloc[5:31, :2].copy(); t.columns = list(raw.iloc[4, :2])
    out["letters"] = ("00000009", book, "Scoring", t)

    book, raw = sheet(root, "00000001", "Assumptions")
    t = raw.iloc[43:54, [3, 4, 5, 8]].copy(); t.columns = ["Year", "Date Start", "Date End", "Price ($ per MWh)"]
    t["Date Start"], t["Date End"] = day(t["Date Start"]), day(t["Date End"])
    out["power_price"] = ("00000001", book, "Assumptions", t)

    book, raw = sheet(root, "00000030", "Data")
    last = max(c for c in range(7, raw.shape[1]) if pd.notna(raw.iat[11, c]))
    t = wide(raw, {"Period End": 6, "Revenue": 11, "Opex": 12, "Capex - Class A": 13, "Capex - Class B": 14}, 7, last)
    t["Period End"] = day(t["Period End"])
    out["company"] = ("00000030", book, "Data", t)

    book, raw = sheet(root, "00000022", "Assumptions")
    records = []
    for activity, rows in (("Construction", range(20, 24)), ("Sale", range(26, 30))):
        for r in rows:
            for period, c in enumerate(range(12, 28), start=1):
                records.append({"Category": raw.iat[r, 3], "Activity": activity, "Period": period, "Houses": raw.iat[r, c]})
    out["houses"] = ("00000022", book, "Assumptions", pd.DataFrame(records))

    book, raw = sheet(root, "00000028", "Data")
    out["phone_plans"] = ("00000028", book, "Data", wide(raw, {"Carrier": 12, **{raw.iat[r, 3]: r for r in range(15, 24)}}, 11, 16))

    book, raw = sheet(root, "00000020", "Inputs")
    last = max(c for c in range(11, raw.shape[1]) if pd.notna(raw.iat[18, c]))
    records = [{"Class": raw.iat[r, 3], "Year": pd.Timestamp(raw.iat[5, c]).year, "Capex ($m)": raw.iat[r, c]}
               for r in range(18, 23) for c in range(11, last + 1)]
    out["capex"] = ("00000020", book, "Inputs", pd.DataFrame(records))

    book, raw = sheet(root, "00000040", "Known")
    cols = [1, 2, 3, 4, 5, 14, 15, 16, 17, 18, 8, 9, 10, 11, 12]
    t = raw.iloc[4:150, cols].copy(); t.columns = list(raw.iloc[3, cols])
    out["poker"] = ("00000040", book, "Known", t)
    return out


def plan(operation, column=None, filters=(), group=None):
    return {"operation": operation, "column": column, "group_by": [group] if group else [],
            "filters": [{"column": c, "op": o, "value": v} for c, o, v in filters]}


# (question, plan) is answerable; (question, "vague" | "missing_data") is not.
QUESTIONS = {
    "weather": [
        ("How much rain did Seattle get over the whole year?", plan("sum", "Rain (mm)", [("City", "eq", "Seattle")])),
        ("What was the hottest temperature recorded in Phoenix?", plan("max", "TMAX (F)", [("City", "eq", "Phoenix")])),
        ("On how many days did Chicago's low drop under 32 degrees?", plan("count", None, [("City", "eq", "Chicago"), ("TMIN (F)", "lt", 32)])),
        ("Give me the average daily high for each city.", plan("mean", "TMAX (F)", group="City")),
        ("Which city has the best weather?", "vague"),
        ("How humid was Miami in July?", "missing_data")],
    "cities": [
        ("What is the combined 2010 population of the cities in California?", plan("sum", "2010 Population", [("State", "eq", "California")])),
        ("How many of these cities sit more than 300 metres above sea level?", plan("count", None, [("ELEVATION (m)", "gt", 300)])),
        ("What's the median elevation across all the cities?", plan("median", "ELEVATION (m)")),
        ("How many distinct entries are there in the State column?", plan("nunique", "State")),
        ("Which cities are close to each other?", "vague"),
        ("How fast is the population growing?", "missing_data")],
    "games": [
        ("How many games were played in Purple City?", plan("count", None, [("Location", "eq", "Purple City")])),
        ("How many games took place after 31 May 2015?", plan("count", None, [("Date", "gt", "2015-05-31")])),
        ("How many different venues hosted a game?", plan("nunique", "Location")),
        ("For each location, how many games took place?", plan("count", None, group="Location")),
        ("How were the recent games?", "vague"),
        ("Which team won the most games?", "missing_data")],
    "letters": [
        ("If you add up the points of every letter, what do you get?", plan("sum", "Points")),
        ("How many letters are worth at least 4 points?", plan("count", None, [("Points", "ge", 4)])),
        ("What is a Q worth?", plan("max", "Points", [("Letter", "eq", "Q")])),
        ("What's the most points any single letter can score?", plan("max", "Points")),
        ("Are these the good letters?", "vague"),
        ("How often does each letter show up in English words?", "missing_data")],
    "power_price": [
        ("What was the average market price over the eleven years?", plan("mean", "Price ($ per MWh)")),
        ("What is the lowest price in the table?", plan("min", "Price ($ per MWh)")),
        ("In how many years was the price above 60 dollars per MWh?", plan("count", None, [("Price ($ per MWh)", "gt", 60)])),
        ("What was the price in Year 5?", plan("max", "Price ($ per MWh)", [("Year", "eq", "Year 5")])),
        ("Is the price reasonable?", "vague"),
        ("How much electricity was sold in Year 3?", "missing_data")],
    "company": [
        ("What does revenue add up to over all the years shown?", plan("sum", "Revenue")),
        ("What was the average Opex in years when revenue exceeded 1000?", plan("mean", "Opex", [("Revenue", "gt", 1000)])),
        ("What is the largest Class B capex in any single year?", plan("max", "Capex - Class B")),
        ("How many years have revenue below 1000?", plan("count", None, [("Revenue", "lt", 1000)])),
        ("How did the company do?", "vague"),
        ("How many people did the company employ in 2018?", "missing_data")],
    "houses": [
        ("How many Category C houses were sold altogether?", plan("sum", "Houses", [("Category", "eq", "Category C"), ("Activity", "eq", "Sale")])),
        ("How many houses were built in each category?", plan("sum", "Houses", [("Activity", "eq", "Construction")], group="Category")),
        ("What's the biggest number of houses built for one category in a single period?", plan("max", "Houses", [("Activity", "eq", "Construction")])),
        ("How many rows does this table have?", plan("count")),
        ("Did we handle the houses well?", "vague"),
        ("How much money did the house sales bring in?", "missing_data")],
    "phone_plans": [
        ("What is the average monthly cost across the carriers?", plan("mean", "Cost per month ($)")),
        ("How many carriers list a price for an extra data pack?", plan("count", "Additional data pack ($ per pack)")),
        ("What is the cheapest monthly cost on offer?", plan("min", "Cost per month ($)")),
        ("How much does Kayak charge for an additional minute?", plan("max", "Additional minutes ($ per minute)", [("Carrier", "eq", "Kayak")])),
        ("Which plan should I get?", "vague"),
        ("How good is the network coverage on Bike?", "missing_data")],
    "capex": [
        ("What is the total capital expenditure on Class C?", plan("sum", "Capex ($m)", [("Class", "eq", "Class C")])),
        ("What's the average yearly spend for each class?", plan("mean", "Capex ($m)", group="Class")),
        ("In how many years did Class D have no spending at all?", plan("count", None, [("Class", "eq", "Class D"), ("Capex ($m)", "eq", 0)])),
        ("What was the highest annual spend on Class E?", plan("max", "Capex ($m)", [("Class", "eq", "Class E")])),
        ("Was the spending too high?", "vague"),
        ("How far over budget was Class A?", "missing_data")],
    "poker": [
        ("How many hands were played?", plan("count")),
        ("What's the average Score1 when the winner was 2?", plan("mean", "Score1", [("Winner", "eq", 2)])),
        ("How many hands ended in a dead heat, marked DH?", plan("count", None, [("Tie/DH", "eq", "DH")])),
        ("How many hands are there for each value of Winner?", plan("count", None, group="Winner")),
        ("Show me the interesting hands.", "vague"),
        ("How much money did player 1 win?", "missing_data")],
}


def category(p):
    if not isinstance(p, dict):
        return p
    if p["group_by"]:
        return "grouped"
    return "filtered" if p["filters"] else "simple"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsbench-root", required=True)
    ap.add_argument("--output", default=str(ROOT / "data" / "dsbench_holdout"))
    args = ap.parse_args()
    out = Path(args.output); out.mkdir(parents=True, exist_ok=True)
    tasks, tables, hashes = [], [], {}
    for name, (competition, book, sheet_name, table) in build_tables(Path(args.dsbench_root)).items():
        path = out / f"{name}.csv"
        table.columns = [" ".join(str(c).split()) for c in table.columns]  # stray spaces and line breaks in headers
        table.to_csv(path, index=False, lineterminator="\n")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest in hashes:
            raise SystemExit(f"{name} is identical to {hashes[digest]}")
        hashes[digest] = name
        frame = load_table(path)
        tables.append({"file": path.name, "competition_id": competition, "workbook": book, "sheet": sheet_name,
                       "rows": len(frame), "columns": list(frame.columns), "sha256": digest})
        for question, p in QUESTIONS[name]:
            answerable, expected = isinstance(p, dict), None
            if answerable:
                done = execute_plan(json.loads(json.dumps(p)), frame)
                if not values_match(done["value"], sql_recompute(p, frame)["value"]) or not done["rows_used"]:
                    raise SystemExit(f"pandas and SQLite disagree, or no rows match: {question}")
                expected = done["value"]
            tasks.append({"id": f"hld{len(tasks) + 1:03d}", "split": "test", "file": path.name, "question": question,
                          "expected": expected, "status": "answered" if answerable else "clarify",
                          "category": category(p), "oracle_plan": p if answerable else None,
                          "source_competition": competition})
    (out / "manifest.json").write_text(json.dumps(tasks, indent=2), encoding="utf-8", newline="\n")
    frozen = {f: hashlib.sha256((ROOT / f).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for f in FROZEN}
    (out / "provenance.json").write_text(json.dumps({"tables": tables, "agent_code_sha256_when_built": frozen}, indent=2),
                                         encoding="utf-8", newline="\n")
    print(f"Built {len(tasks)} tasks ({sum(t['status'] == 'answered' for t in tasks)} answerable) from {len(tables)} unique tables")


if __name__ == "__main__":
    main()
