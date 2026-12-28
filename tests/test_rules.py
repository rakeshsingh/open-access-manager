import pytest

from oam.rules import RuleError, compile_rule

OK = {"attr": "department", "op": "eq", "value": "Eng"}


@pytest.mark.parametrize(
    "rule",
    [
        None,
        [],
        {},
        {"any": []},
        {"any": "x"},
        {"any": [OK], "all": [OK]},
        {"attr": "password", "op": "eq", "value": "x"},
        {"attr": "id; DROP TABLE group", "op": "eq", "value": "x"},
        {"attr": ["department"], "op": "eq", "value": "x"},
        {"attr": "department", "op": "= 1 OR 1", "value": "x"},
        {"attr": "department", "op": "gte", "value": "x"},
        {"attr": "department", "op": "eq", "value": 5},
        {"attr": "department", "op": "eq", "value": " "},
        {"attr": "department", "op": "eq", "value": "a\x00b"},
        {"attr": "department", "op": "in", "value": []},
        {"attr": "department", "op": "in", "value": "Eng"},
        {"attr": "job_level", "op": "eq", "value": True},
        {"attr": "job_level", "op": "eq", "value": "6"},
        {"attr": "job_level", "op": "eq", "value": 2**40},
        OK | {"extra": 1},
        {"reports_to": ""},
        {"reports_to": "a", "depth": "sideways"},
        {"any": [OK] * 51},
        {"any": [{"any": [{"any": [{"any": [{"any": [OK]}]}]}]}]},
    ],
)
def test_bad_rules_are_refused(rule):
    with pytest.raises(RuleError):
        compile_rule(rule)


def test_values_are_parameters_not_sql():
    nasty = "x'); DROP TABLE group; --"
    condition, params, fields = compile_rule({"attr": "department", "op": "eq", "value": nasty})
    assert nasty not in condition.as_string(None)
    assert params == [nasty]
    assert fields == {"department"}
