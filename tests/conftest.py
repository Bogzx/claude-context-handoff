"""No test sees the real home. On Windows Path.home() reads USERPROFILE, not HOME, so without this the tests would write into
the real ~/.claude, and a stub without an extension would lose to the real herdr.exe on PATH."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Before any test module loads: some read Path.home() at import. On 2026-12-16 tests that kept the
# real home read the real ~/.config/orch/.env and sent 25 made-up alerts to the owner's phone.
REAL_HOME = os.environ.get("HOME")
os.environ["USERPROFILE"] = os.environ["HOME"] = tempfile.mkdtemp(prefix="orch-tests-home-")

if os.name == "nt":
    _setenv = pytest.MonkeyPatch.setenv

    def setenv(self, name, value, prepend=None):
        if name == "HOME":
            _setenv(self, "USERPROFILE", value, prepend)
        _setenv(self, name, value, prepend)

    pytest.MonkeyPatch.setenv = setenv
    _write_text = Path.write_text

    def write_text(self, data, *args, **kw):
        """A test's stub program `#!python ...` needs a .cmd beside it to run on Windows."""
        out = _write_text(self, data, *args, **kw)
        if isinstance(data, str) and data.startswith("#!") and not self.suffix:
            program = sys.executable if "python" in data.splitlines()[0] else "bash"
            _write_text(self.with_name(self.name + ".cmd"),
                        f'@"{program}" "%~dp0{self.name}" %*\n')
        return out

    Path.write_text = write_text

    COLON = "fixture sessions like s-w1:p0 can't be file names on NTFS"
    LINE = "expects the POSIX line; test_orch_os and the live takeover cover the Windows one"
    SKIP = {
        "test_account_of[/opt/other-/opt/other]": "a POSIX path",
        "test_respawn_archives_into_the_lineage_and_relaunches_with_it": LINE,
        "test_respawn_of_account_1_clears_the_shells_config_dir": LINE,
        "test_a_queued_account_switch_applies_at_the_takeover": LINE,
        "test_account_switch_now_resumes_the_session_on_the_other_account": LINE,
    }
    SKIP_PREFIX = {
        "test_points_need_a_capture_from_before_the_window_opened": "no time.tzset",
        "test_report_lists_every_known_account_and_points_of_the_last_hour_and_today": "no time.tzset",
    }
    SKIP_PREFIX.update(dict.fromkeys([
        "test_the_resume_command_has_the_account_and_flags",
        "test_a_turn_end_reports_the_resume_command",
        "test_every_session_start_reports_the_new_session",
        "test_a_resumed_session_only_reports",
        "test_a_claude_inside_another_ones_turn_reports_nothing",
        "test_a_background_session_and_a_subagent_report_nothing",
        "test_a_command_herdr_would_refuse_is_not_sent",
        "test_a_report_that_comes_too_early_is_tried_again_with_its_first_seq",
        "test_a_report_that_fails_is_one_log_line",
        "test_a_report_that_cannot_start_never_fails_the_turn_end",
    ], "no resume command on Windows, which has no `env`"))
    SKIP_COLON = {
        "test_usage_has_the_api_shape_and_points_per_period",
        "test_points_are_null_while_the_window_opened_before_the_capture_began",
        "test_points_come_back_with_the_first_window_opened_after_the_capture_began",
        "test_a_reading_with_no_capture_time_has_no_points",
    }

    def pytest_collection_modifyitems(items):
        for item in items:
            reason = SKIP.get(item.name) or (COLON if item.name in SKIP_COLON else None) or next(
                (why for start, why in SKIP_PREFIX.items() if item.name.startswith(start)), None)
            if reason:
                item.add_marker(pytest.mark.skip(reason=reason))
