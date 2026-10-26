import pytest

from scripts.pi_improvement.models import MAX_ROUNDS, PiFailureDiagnostic, RunConfig


def test_max_rounds_is_twenty_and_bounds_configuration_and_diagnostics():
    assert MAX_ROUNDS == 20
    assert RunConfig(goal="target").max_rounds == 20
    assert RunConfig(goal="target", max_rounds=20).max_rounds == 20
    with pytest.raises(ValueError, match="1 and 20"):
        RunConfig(goal="target", max_rounds=21)

    PiFailureDiagnostic(round_number=20, category="unknown", stop_reason=None, exit_code=None, stderr_present=False)
    with pytest.raises(ValueError, match="MAX_ROUNDS"):
        PiFailureDiagnostic(round_number=21, category="unknown", stop_reason=None, exit_code=None, stderr_present=False)
