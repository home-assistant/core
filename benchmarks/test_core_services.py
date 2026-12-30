"""CodSpeed benchmarks for the service registry.

Every action, from automations, scripts, the frontend and integrations, goes
through ``ServiceRegistry.async_call``: it looks up the handler, validates the
data, fires the ``call_service`` event and runs the handler. A regression there
is felt by every action call.

Run locally with: ``pytest benchmarks --codspeed``.
"""

from collections.abc import Coroutine
from typing import Any

import probatio
import pytest
from pytest_codspeed import BenchmarkFixture

from homeassistant.core import Context, HomeAssistant, ServiceCall, callback
from homeassistant.helpers import config_validation as cv


def _run_without_suspending(coro: Coroutine[Any, Any, Any]) -> None:
    """Run a coroutine that must complete without yielding to the loop.

    The benchmark fixture calls a synchronous function, so the coroutine is
    driven by hand. A blocking call to a callback handler never suspends.
    """
    try:
        coro.send(None)
    except StopIteration:
        return
    coro.close()
    raise RuntimeError("The service call suspended")


@pytest.mark.parametrize(
    "schema",
    [
        pytest.param(None, id="no_schema"),
        pytest.param(
            probatio.Schema(
                {
                    probatio.Required("entity_id"): cv.entity_ids,
                    probatio.Optional("brightness"): probatio.All(
                        probatio.Coerce(int), probatio.Range(min=0, max=255)
                    ),
                }
            ),
            id="with_schema",
        ),
    ],
)
def test_service_call_blocking(
    benchmark: BenchmarkFixture,
    hass: HomeAssistant,
    schema: probatio.Schema | None,
) -> None:
    """Make a blocking call to a callback service handler."""
    calls = 0

    @callback
    def _handler(call: ServiceCall) -> None:
        nonlocal calls
        calls += 1

    hass.services.async_register("benchmark", "service", _handler, schema=schema)
    data = {"entity_id": "light.benchmark", "brightness": 128}
    # Callers like scripts and automations pass their own context.
    context = Context()

    benchmark(
        lambda: _run_without_suspending(
            hass.services.async_call(
                "benchmark", "service", data, blocking=True, context=context
            )
        )
    )

    # The benchmark may invoke the target multiple times (e.g. in walltime
    # mode), so only check that the handler ran.
    assert calls > 0
