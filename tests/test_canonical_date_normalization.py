"""
Unit tests for deterministic date normalization in canonical task parsing.
tests/test_canonical_date_normalization.py
"""

import pytest
from core.canonical_task import (
    parse_and_normalize_date,
    extract_and_normalize_date_from_text,
    normalize_task,
)


def test_parse_and_normalize_date_explicit_formats():
    # 1. 10 October 2026
    assert parse_and_normalize_date("10 October 2026") == "2026-10-10"

    # 2. 10 October (defaults to current year)
    assert parse_and_normalize_date("10 October", default_year=2026) == "2026-10-10"

    # 3. October 10 2026 / October 10, 2026
    assert parse_and_normalize_date("October 10 2026") == "2026-10-10"
    assert parse_and_normalize_date("October 10, 2026") == "2026-10-10"

    # 4. October 10
    assert parse_and_normalize_date("October 10", default_year=2026) == "2026-10-10"

    # 5. 10/10/2026
    assert parse_and_normalize_date("10/10/2026") == "2026-10-10"

    # 6. 10-10-2026
    assert parse_and_normalize_date("10-10-2026") == "2026-10-10"

    # 7. ISO YYYY-MM-DD
    assert parse_and_normalize_date("2026-10-10") == "2026-10-10"


def test_extract_and_normalize_date_from_sentence():
    cmd = "Search buses on abhibus from nellore to bangalore on 10 october 2026"
    assert extract_and_normalize_date_from_text(cmd) == "2026-10-10"

    cmd2 = "search for buses from Nellore to Bangalore on 10 October 2026"
    assert extract_and_normalize_date_from_text(cmd2) == "2026-10-10"

    cmd3 = "Book bus from Nellore to Bangalore on 10/10/2026"
    assert extract_and_normalize_date_from_text(cmd3) == "2026-10-10"

    cmd4 = "Search buses from Nellore to Bangalore on October 10, 2026"
    assert extract_and_normalize_date_from_text(cmd4) == "2026-10-10"

    cmd5 = "Buses from Nellore to Bangalore on 10-10-2026"
    assert extract_and_normalize_date_from_text(cmd5) == "2026-10-10"


def test_canonical_task_search_buses_normalization():
    # String task
    cmd = "search for buses from Nellore to Bangalore on 10 October 2026"
    task = normalize_task(cmd)
    assert task.action == "search_buses"
    assert task.arguments["origin"] == "Nellore"
    assert task.arguments["destination"] == "Bangalore"
    assert task.arguments["date"] == "2026-10-10"
    assert task.arguments["site"] == "abhibus"
    assert task.arguments["domain"] == "browser"
    assert task.arguments["goal"] == "search_bus"


def test_canonical_task_dict_dirty_date_normalization():
    # Bug scenario: dirty natural-language string passed as date
    dirty_dict = {
        "action": "search_buses",
        "parameters": {
            "origin": "Nellore",
            "destination": "Bangalore",
            "date": "buses from Nellore to Bangalore on 10 October 2026",
        }
    }
    task = normalize_task(dirty_dict)
    assert task.action == "search_buses"
    assert task.arguments["origin"] == "Nellore"
    assert task.arguments["destination"] == "Bangalore"
    assert task.arguments["date"] == "2026-10-10"
