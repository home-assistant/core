# GA4 – Nord Pool Cheapest Price Window

## 1. Overview

The Nord Pool integration provides a service to identify the cheapest
consecutive period within a specified search horizon.

The feature uses the price data already available through the Nord Pool
integration. It does not require a separate price-data request.

The result is returned by the service and exposed through a dedicated
cheapest-window sensor for each configured market area.

## 2. Prerequisites

Before using the feature, ensure that:

- Home Assistant is running.
- The Nord Pool integration is installed and configured.
- At least one Nord Pool market area is configured.
- Price data is available for the requested search interval.

## 3. Configure the Nord Pool integration

1. Open Home Assistant.
2. Navigate to Settings > Devices & services.
3. Add or open the Nord Pool integration.
4. Configure the required market area(s) and currency.
5. Allow the integration to retrieve its price data.

The cheapest-window sensor is provided by the integration.

## 4. Request the cheapest price window

The feature is available through the following action:

`nordpool.get_cheapest_window`

The action accepts three fields:

| Field | Description |
|---|---|
| config_entry | The Nord Pool configuration entry |
| duration | Length of the requested cheapest period, in whole hours |
| horizon | Search interval beginning when the request is submitted, in whole hours |

Both duration and horizon must be between 1 and 24 hours.
The requested duration must not exceed the search horizon.

### Example

To find the cheapest three-hour period within the next twelve hours,
call the action with:

```yaml
action: nordpool.get_cheapest_window
data:
  config_entry: YOUR_NORD_POOL_CONFIG_ENTRY_ID
  duration: 3
  horizon: 12
response_variable: cheapest_window_result
```

Replace `YOUR_NORD_POOL_CONFIG_ENTRY_ID` with the configuration entry
selected for your Nord Pool integration.

The search interval is fixed when the request is submitted.

## 5. Understand the response

The action returns a result for each configured market area.

A successful result contains:

- `average_price`: Average price for the selected period.
- `currency`: Currency configured in the Nord Pool integration.
- `start`: Start time of the cheapest period.
- `end`: End time of the cheapest period.
- `search_start`: Beginning of the search interval.
- `search_end`: End of the search interval.

If complete price coverage is not available for the search interval,
the result for that area is `null`.

## 6. Inspect the cheapest-window sensor

A dedicated sensor is created for each configured market area.

For example, the test environment uses:

`sensor.nord_pool_se3_cheapest_window`

The sensor state represents the average price of the selected period.
Its unit of measurement is expressed as currency per kWh.

The sensor exposes the following attributes:

| Attribute | Description |
|---|---|
| start | Start time of the cheapest period |
| end | End time of the cheapest period |
| search_start | Beginning of the requested search interval |
| search_end | End of the requested search interval |

The sensor is updated when a new request is submitted.
It can also update when additional price data becomes available for
an existing request.

Submitting another request replaces the previous request for that
configuration entry.

## 7. Behaviour and limitations

- The feature uses the price entries already available to the integration.
- The search interval begins at the time the action is submitted.
- The requested period must fit within the search horizon.
- A complete price coverage of the search interval is required to
  calculate a result.
- If price coverage is incomplete, no cheapest window is returned
  for the affected area.
- The implementation supports delivery periods across daylight-saving
  time transitions.

## 8. Run the tests

From the Home Assistant Core repository root, run:

```bash
pytest -q tests/components/nordpool/test_cheapest_window.py
```

The test module covers:

- Sensor updates after a request.
- Sensor updates when complete price coverage becomes available.
- Replacement of an existing request.
- Windows spanning consecutive delivery periods.
- Rejection of a duration longer than the search horizon.
- Rejection of values outside the supported range.
- Handling of incomplete price coverage.
- Cheapest-window calculation during daylight-saving time changes.
- Incomplete price coverage during daylight-saving time transitions.

