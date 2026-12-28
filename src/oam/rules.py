"""Dynamic membership rules.

A rule is JSON: conditions, optionally combined with "all" and "any":

    {"any": [
      {"reports_to": "emp-1", "depth": "direct"},
      {"all": [
        {"attr": "job_family", "op": "eq", "value": "software"},
        {"attr": "job_level", "op": "gte", "value": 6}
      ]}
    ]}

Rules match active people only. System accounts and agents are added by name.
Values never reach the SQL text: every one is a bound parameter, and column and
operator names come from the fixed tables below.
"""

from typing import Any

from psycopg import sql

ATTRIBUTES: dict[str, type] = {
    "department": str,
    "job_family": str,
    "job_level": int,
    "location": str,
}
OPERATORS = {
    "eq": sql.SQL("="),
    "neq": sql.SQL("<>"),
    "gte": sql.SQL(">="),
    "lte": sql.SQL("<="),
    "in": None,
}
MAX_DEPTH = 5
MAX_CONDITIONS = 50


class RuleError(ValueError):
    pass


def _value(attr: str, value: Any) -> Any:
    expected = ATTRIBUTES[attr]
    if type(value) is not expected:  # bool is an int, so isinstance is too loose
        kind = "a whole number" if expected is int else "text"
        raise RuleError(f"The value for {attr} must be {kind}")
    if expected is str and not value.strip():
        raise RuleError(f"The value for {attr} is empty")
    if expected is int and not -(2**31) <= value < 2**31:
        raise RuleError(f"The value for {attr} is out of range")
    if expected is str and "\x00" in value:
        raise RuleError(f"The value for {attr} contains an invalid character")
    return value


def compile_rule(rule: Any) -> tuple[sql.Composable, list[Any], set[str]]:
    """Validate a rule and return (condition on identity i, parameters, fields used)."""
    params: list[Any] = []
    fields: set[str] = set()
    count = 0

    def node(n: Any, depth: int) -> sql.Composable:
        nonlocal count
        if not isinstance(n, dict):
            raise RuleError("Each part of a rule must be an object")
        if depth > MAX_DEPTH:
            raise RuleError(f"Rules can be nested at most {MAX_DEPTH} levels deep")

        for key, joiner in (("all", " AND "), ("any", " OR ")):
            if key in n:
                if set(n) != {key}:
                    raise RuleError(f"'{key}' cannot be combined with other keys")
                if not isinstance(n[key], list) or not n[key]:
                    raise RuleError(f"'{key}' needs at least one condition")
                parts = [node(child, depth + 1) for child in n[key]]
                return sql.SQL("({})").format(sql.SQL(joiner).join(parts))

        count += 1
        if count > MAX_CONDITIONS:
            raise RuleError(f"A rule can have at most {MAX_CONDITIONS} conditions")

        if "reports_to" in n:
            if not set(n) <= {"reports_to", "depth"}:
                raise RuleError("'reports_to' accepts only 'depth' beside it")
            manager = n["reports_to"]
            if not isinstance(manager, str) or not manager or "\x00" in manager:
                raise RuleError("'reports_to' needs a person's ID")
            fields.add("manager_id")
            params.append(manager)
            how = n.get("depth", "direct")
            if how == "direct":
                return sql.SQL("i.manager_id = %s")
            if how == "all":
                return sql.SQL(
                    "i.id IN (WITH RECURSIVE t AS ("
                    "SELECT id FROM identity WHERE manager_id = %s "
                    "UNION SELECT c.id FROM identity c JOIN t ON c.manager_id = t.id"
                    ") SELECT id FROM t)"
                )
            raise RuleError("'depth' must be 'direct' or 'all'")

        if set(n) != {"attr", "op", "value"}:
            raise RuleError("A condition needs exactly 'attr', 'op' and 'value'")
        attr, op, value = n["attr"], n["op"], n["value"]
        if not isinstance(attr, str) or attr not in ATTRIBUTES:
            raise RuleError(f"Unknown attribute. Use one of: {', '.join(ATTRIBUTES)}")
        if not isinstance(op, str) or op not in OPERATORS:
            raise RuleError(f"Unknown operator. Use one of: {', '.join(OPERATORS)}")
        if op in ("gte", "lte") and ATTRIBUTES[attr] is not int:
            raise RuleError(f"'{op}' works only with number attributes")
        fields.add(attr)
        column = sql.Identifier("i", attr)
        if op == "in":
            if not isinstance(value, list) or not 1 <= len(value) <= 200:
                raise RuleError("'in' needs a list of 1 to 200 values")
            params.append([_value(attr, v) for v in value])
            return sql.SQL("{} = ANY(%s)").format(column)
        params.append(_value(attr, value))
        return sql.SQL("{} {} %s").format(column, OPERATORS[op])

    return node(rule, 1), params, fields


def managers_in(rule: dict) -> set[str]:
    """IDs of every manager a validated rule refers to."""
    if "reports_to" in rule:
        return {rule["reports_to"]}
    children = rule.get("all") or rule.get("any") or []
    return set().union(*(managers_in(c) for c in children)) if children else set()
