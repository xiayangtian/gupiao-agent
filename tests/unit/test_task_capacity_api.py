import pytest
from fastapi import HTTPException
from webapp.tasks import TaskSubmitResult


@pytest.mark.parametrize('reason,status', [('duplicate', 409), ('queue_full', 503), ('storage_unavailable', 503), ('stopping', 503)])
def test_analysis_admission_errors_have_distinct_safe_status(reason, status):
    from webapp.server import _task_admission_id
    with pytest.raises(HTTPException) as error:
        _task_admission_id(TaskSubmitResult(reason))
    assert error.value.status_code == status
    assert '已有任务进行中' not in str(error.value.detail)
