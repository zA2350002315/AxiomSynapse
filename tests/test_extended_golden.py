from scripts.run_golden import extended_fixtures, summarize


def test_extended_code_validator_checks_behavior_without_running_imports():
    case = extended_fixtures()[0]
    check = case["validate"]
    assert check(case["sample"], case["content"])
    assert check(case["sample"] + '\nif __name__ == "__main__":\n    print(discount(100, 0.2))\n', case["content"])
    assert not check("def discount(price, rate):\n    return price * rate\n", case["content"])
    assert not check("import os\ndef discount(price, rate):\n    return price\n", case["content"])


def test_markdown_validator_checks_each_team_and_total():
    case = extended_fixtures()[1]
    check = case["validate"]
    assert check(case["sample"](case["content"]), case["content"])
    assert check(case["sample"](case["changed"]), case["changed"])
    assert not check("# A B 150 70 220", case["content"])
    assert not check("| A | 150 |\n| B | 70 |\n| 总计 | 221 |", case["content"])


def test_model_fault_is_not_counted_as_checkpoint_recovery():
    metrics = summarize([{"id": "transient-read", "runs": [{"passed": True}], "recovery_ok": True, "invalidation_ok": False}])
    assert metrics["success_rate"] == 1
    assert metrics["recovery_cases"] == 0
    assert metrics["invalidation_success_rate"] is None
