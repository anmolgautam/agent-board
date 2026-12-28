"""The one limit for a test's wait on something that must happen."""

# A wait returns as soon as the thing happens, so a passing test is not slower.
# Only a failing one spends this long, and a loaded machine does not fail it.
# A wait that tests a time limit of the product keeps its own number.
MUST_HAPPEN = 30.0
