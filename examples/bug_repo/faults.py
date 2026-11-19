"""Public intentional faults; execute only in the existing Docker test profile."""
from pathlib import Path


def lookup_name(record):
    return record["name"]


def lowercase_name(value):
    return value.strip().lower()


def first_item(values):
    return values[0]


def add_tax(amount):
    return amount + 1


def load_config(path):
    return Path(path).read_text(encoding="utf-8")


def run_case(case):
    if case == "key_error":
        return lookup_name({})
    if case == "none_value":
        return lowercase_name(None)
    if case == "index_error":
        return first_item([])
    if case == "type_error":
        return add_tax("12")
    if case == "missing_file":
        return load_config("/tmp/devagent-missing-demo-config.json")
    raise ValueError("Unknown demo case")
