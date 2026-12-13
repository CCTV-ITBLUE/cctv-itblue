import uuid
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.kernel.models import TestOutcome as Outcome
from app.kernel.schemas import ProbeRegistrationRequest
from app.kernel.schemas import TestResultBatchRequest as ResultBatchRequest
from app.kernel.schemas import TestResultItem as ResultItem


def valid_result(**changes) -> ResultItem:
    values = {
        "result_id": uuid.uuid4(),
        "cycle_id": uuid.uuid4(),
        "device_id": uuid.uuid4(),
        "tested_at": datetime.now(UTC),
        "frame_ok": True,
        "auth_ok": True,
        "outcome": Outcome.ONLINE,
    }
    values.update(changes)
    return ResultItem(**values)


def test_registration_normalizes_and_deduplicates_mac_addresses() -> None:
    request = ProbeRegistrationRequest(
        instance_id=uuid.uuid4(),
        hardware_fingerprint="a" * 32,
        mac_addresses=["AA-BB-CC-DD-EE-FF", "aa:bb:cc:dd:ee:ff"],
        software_version="1.0.0",
    )
    assert request.mac_addresses == ["aa:bb:cc:dd:ee:ff"]


def test_naive_test_timestamp_is_rejected() -> None:
    with pytest.raises(ValidationError, match="UTC offset"):
        valid_result(tested_at=datetime(2026, 1, 1))


def test_online_requires_a_frame() -> None:
    with pytest.raises(ValidationError, match="frame_ok=true"):
        valid_result(frame_ok=False)


def test_duplicate_result_id_in_one_batch_is_rejected() -> None:
    result = valid_result()
    with pytest.raises(ValidationError, match="result_id values must be unique"):
        ResultBatchRequest(
            batch_id=uuid.uuid4(),
            instance_id=uuid.uuid4(),
            results=[result, result],
        )
