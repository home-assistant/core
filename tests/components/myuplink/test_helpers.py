"""Tests for myUplink entity filtering."""

from myuplink import DevicePoint
import pytest

from homeassistant.components.myuplink.helpers import skip_entity


@pytest.mark.parametrize(
    ("model", "parameter_id", "parameter_name", "expected"),
    [
        ("F1145-8", "47043", "start temp. lux", False),
        ("F1145-8", "47044", "start temp. normal", False),
        ("F1145-8", "47045", "start temp. economy", False),
        ("F1145-8", "47046", "stop temp. per. increase", False),
        ("F1145-8", "47047", "stop temp. lux", False),
        ("F1145-8", "47048", "stop temp. normal", False),
        ("F1145-8", "47049", "stop temp. economy", False),
        ("F1145-8", "47051", "period", False),
        ("F1145-8", "49740", "start manual defrosting", True),
        ("F1145-8", "47794", "parallel offset Tuesday", True),
        ("F730", "47046", "stop temp. per. increase", True),
        ("F1245", "47051", "period", True),
    ],
)
def test_f1145_hot_water_filter(
    model: str, parameter_id: str, parameter_name: str, expected: bool
) -> None:
    """Expose the F1145 hot water settings covered by the exception."""
    point = DevicePoint(
        {
            "category": model,
            "parameterId": parameter_id,
            "parameterName": parameter_name,
        }
    )

    assert skip_entity(model, point) is expected
