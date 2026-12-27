"""The store's transactions keep their statements, their order and their results."""

import pytest

import store_trace


@pytest.mark.parametrize("scenario", store_trace.SCENARIOS)
def test_the_store_runs_the_recorded_statements_in_order(scenario: str) -> None:
    statements, rows = store_trace.recorded(scenario)
    found = store_trace.run(scenario)
    assert found.statements.splitlines() == statements.splitlines()
    assert found.rows.splitlines() == rows.splitlines()
