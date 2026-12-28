"""Say whether a visionOS player test run passed, failed a test, or lost its simulator.

CI retries a lost simulator on a fresh runner; a failed test blocks at once.
"""

import argparse
import json
import subprocess
from collections.abc import Mapping
from pathlib import Path

PASSED = "passed"
TEST_FAILURE = "test-failure"
RUNNER_FAILURE = "runner-failure"
SUMMARY_TIMEOUT_SECONDS = 120

RUNNER_FAILURE_MARKERS = (
    "Failed to launch",
    "Failed to terminate",
    "Application not found",
    "failed to launch",
    "Timed out while evaluating UI query",
    "Timed out while launching",
    "kAXErrorServerNotFound",
    "exceeded execution time allowance",
    "Lost connection to the test manager",
    "Test runner never began executing tests",
)


def is_runner_failure_text(text: str) -> bool:
    return any(marker in text for marker in RUNNER_FAILURE_MARKERS)


def outcome_of(summary: Mapping[str, object]) -> str:
    if summary.get("result") == "Passed":
        return PASSED
    if summary.get("result") == "Skipped":
        return TEST_FAILURE
    failures = summary.get("testFailures") or []
    assert isinstance(failures, list)
    texts = [str(failure.get("failureText", "")) for failure in failures if isinstance(failure, Mapping)]
    if not texts or all(is_runner_failure_text(text) for text in texts):
        return RUNNER_FAILURE
    return TEST_FAILURE


def read_summary(result_bundle: Path) -> Mapping[str, object] | None:
    if not result_bundle.exists():
        return None
    try:
        completed = subprocess.run(
            ["xcrun", "xcresulttool", "get", "test-results", "summary", "--path", str(result_bundle), "--compact"],
            capture_output=True,
            text=True,
            timeout=SUMMARY_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return None
    if completed.returncode != 0:
        return None
    return json.loads(completed.stdout)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result_bundle", type=Path)
    arguments = parser.parse_args()
    summary = read_summary(arguments.result_bundle)
    print(RUNNER_FAILURE if summary is None else outcome_of(summary))


if __name__ == "__main__":
    main()
