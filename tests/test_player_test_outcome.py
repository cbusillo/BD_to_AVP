import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.player_test_outcome import PASSED, RUNNER_FAILURE, TEST_FAILURE, outcome_of, read_summary

APP = "/Users/runner/work/BD_to_AVP/BD_to_AVP/macos/build/Debug-xrsimulator/BDToAVPPlayer.app"
LAUNCH_FAILURE = f"Failed to launch <XCUIApplicationImpl: 0x10a1b6280 com.shinycomputers.bd-to-avp.player at {APP}>"
UI_QUERY_TIMEOUT = 'Failed to tap "source-on-my-vision-pro" Button: Timed out while evaluating UI query.'
HUNG_TEST = "Test exceeded execution time allowance of 5 minutes."
ASSERTION = "XCTAssertTrue failed"
UNIT_ASSERTION = 'XCTAssertEqualWithAccuracy failed: ("0.0") is not equal to ("15.0") +/- ("2.0")'


def failed(*texts: str) -> dict[str, object]:
    return {"result": "Failed", "testFailures": [{"testName": "test", "failureText": text} for text in texts]}


class PlayerTestOutcomeTests(unittest.TestCase):
    def test_a_passing_run_passes(self) -> None:
        self.assertEqual(outcome_of({"result": "Passed", "testFailures": []}), PASSED)

    def test_a_run_whose_app_never_launched_is_retried_as_a_runner_failure(self) -> None:
        for text in (LAUNCH_FAILURE, UI_QUERY_TIMEOUT, HUNG_TEST):
            with self.subTest(text=text):
                self.assertEqual(outcome_of(failed(text)), RUNNER_FAILURE)

    def test_a_failed_assertion_blocks_as_a_test_failure(self) -> None:
        self.assertEqual(outcome_of(failed(ASSERTION)), TEST_FAILURE)
        self.assertEqual(outcome_of(failed(UNIT_ASSERTION)), TEST_FAILURE)

    def test_a_real_failure_beside_a_launch_failure_still_blocks(self) -> None:
        self.assertEqual(outcome_of(failed(LAUNCH_FAILURE, ASSERTION)), TEST_FAILURE)

    def test_a_failed_run_with_no_recorded_test_failure_is_a_runner_failure(self) -> None:
        self.assertEqual(outcome_of({"result": "Failed", "testFailures": []}), RUNNER_FAILURE)

    def test_a_suite_where_every_test_skipped_blocks_as_a_test_failure(self) -> None:
        self.assertEqual(outcome_of({"result": "Skipped", "testFailures": []}), TEST_FAILURE)

    def test_a_missing_result_bundle_has_no_summary(self) -> None:
        self.assertIsNone(read_summary(Path("/nonexistent/player-tests.xcresult")))

    def test_a_result_bundle_xcresulttool_hangs_on_has_no_summary(self) -> None:
        hang = subprocess.TimeoutExpired(cmd="xcresulttool", timeout=1)
        with tempfile.TemporaryDirectory() as bundle, patch.object(subprocess, "run", side_effect=hang):
            self.assertIsNone(read_summary(Path(bundle)))


if __name__ == "__main__":
    unittest.main()
