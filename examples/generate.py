"""Prints a small made-up company as an import file.

python examples/generate.py --people 200 > company.json
"""

import argparse
import json
import random

FIRST = "Ada Ben Chen Dara Eli Fatima Goran Hana Ivan Jaya Kofi Lena Mateo Nia Omar Priya Quinn Rosa Sam Tara Uma Viktor Wen Yara Zane".split()  # noqa: E501
LAST = "Adeyemi Bauer Costa Dubois Eriksen Fischer Gupta Haddad Ito Jensen Kaur Lopez Moreau Novak Okafor Park Reyes Silva Tanaka Weiss".split()  # noqa: E501
DEPARTMENTS = {
    "Engineering": ["software", "site-reliability", "engineering-management"],
    "Security": ["security-engineering", "engineering-management"],
    "Finance": ["accounting", "financial-analysis"],
    "Sales": ["account-management", "sales-operations"],
    "People": ["recruiting", "hr-partner"],
}
CITIES = ["Austin", "Berlin", "Pune", "Seattle"]


def company(people: int, seed: int) -> list[dict]:
    rng = random.Random(seed)  # noqa: S311
    rows = []

    def person(n: int, department: str | None, level: int, manager: str | None, family: str):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        row = {
            "id": f"emp-{n:05d}", "kind": "person", "name": name,
            "email": f"{name.lower().replace(' ', '.')}.{n}@example.com",
            "department": department, "job_family": family, "job_level": level,
            "location": rng.choice(CITIES), "manager_id": manager,
        }  # fmt: skip
        rows.append(row)
        return row["id"]

    chief = person(1, "Executive", 10, None, "executive")
    leads = {d: [] for d in DEPARTMENTS}
    n = 2
    for d in DEPARTMENTS:
        leads[d].append(person(n, d, 8, chief, DEPARTMENTS[d][-1]))
        n += 1
    while n <= people:
        d = rng.choice(list(DEPARTMENTS))
        # One manager for about every eight people in a department.
        managing = len(leads[d]) * 8 < sum(r["department"] == d for r in rows)
        level = 7 if managing else rng.randint(3, 6)
        made = person(n, d, level, rng.choice(leads[d]), rng.choice(DEPARTMENTS[d]))
        if managing:
            leads[d].append(made)
        n += 1

    sponsors = [r["id"] for r in rows if r["job_level"] == 7] or [chief]
    for kind, id_, name in [
        ("agent", "agent-invoice-triage", "Invoice triage agent"),
        ("agent", "agent-release-notes", "Release notes agent"),
        ("agent", "agent-incident-helper", "Incident helper agent"),
        ("system", "svc-payroll-export", "Payroll export"),
        ("system", "svc-build-runner", "Build runner"),
    ]:
        rows.append({"id": id_, "kind": kind, "name": name, "sponsor_id": rng.choice(sponsors)})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--people", type=int, default=200)
    parser.add_argument("--seed", type=int, default=1)
    args = parser.parse_args()
    if not 10 <= args.people <= 19000:
        parser.error("--people must be between 10 and 19000")
    print(json.dumps({"identities": company(args.people, args.seed)}, indent=1))
