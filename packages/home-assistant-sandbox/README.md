# Home Assistant Sandbox

Sandbox runs selected config-entry integrations in worker processes. The main Home Assistant instance owns configuration, persistence, registries, and proxy entities. Each worker runs a private Home Assistant instance and the integration code.

This is an experimental execution model for trusted code. **It does not provide a security boundary.** The host and worker must use the same Core revision. This package requires the Core changes on the `sandbox` branch.

## Architecture

```mermaid
flowchart LR
    subgraph Host[Main Home Assistant]
        Router[Config-entry and flow router]
        Manager[Worker manager]
        Bridge[Host bridge]
        State[Registries and storage]
        Proxies[Proxy entities]
    end
    subgraph Worker[Worker process]
        Runtime[Private Home Assistant]
        Runners[Entry and flow runners]
        Integrations[Integration code]
        Mirror[Entity, service, and event bridges]
    end
    Router --> Bridge
    Manager --> Runtime
    Bridge <-->|Protobuf over stdio or Unix socket| Runners
    Runners --> Integrations
    Integrations --> Mirror
    Mirror --> Bridge
    Bridge --> State
    Bridge --> Proxies
```

Each worker runs its own Home Assistant instance. It never starts an HTTP server. Integrations that depend on `http` load and can register views, but nothing can reach those.

1. Home Assistant includes a router that decides during integration setup whether an integration runs on the host or in a specific worker.
2. The worker manager starts the worker with `python -m homeassistant_sandbox`. The worker starts its Home Assistant instance, then signals readiness.
3. When a user adds a sandboxed integration, its config flow runs inside the worker. The host displays the forms and forwards user input to the worker. When the flow completes, the host creates and persists the config entry. The worker reports by itself when a progress step moves on. Subentry and options flows work the same way. The host saves the options and reloads the entry if the integration asks for that. When an integration starts a flow itself, such as reauthentication or discovery, the worker asks the host to start it, so the user sees it and answers it the same way.
4. The host sends a config-entry snapshot with canonical entry and subentry IDs. The worker sets it up after startup. It reports what the integration supports, such as options or device removal, so the frontend offers the right buttons. The host owns the state of the entry, so a reload that the integration asks for also runs through the host. If the integration is not ready, the host retries the setup later.
5. The worker sends devices, entity descriptions, and state updates. The host registers proxy entities. Each proxy entity represents an entity in a worker. On the host, the sandbox integration provides the proxy entities, but Home Assistant presents them as belonging to the integration and config entry running in the worker. Actions called on the proxy entity are forwarded to and executed by the worker entity. The host retains canonical entity and device identities. It sends each entry with the entity IDs and disabled state in its registries, so a worker that starts again follows them. Disabling an entity or device stops it in the worker right away, and enabling it reloads the entry, as on the host. Entities that an integration disables by default also appear on the host, where the user can enable them. Deleting an entity, device, or config entry on the host also reaches the worker, where the integration decides whether a device may be removed and cleans up after a deleted entry. Diagnostics downloads come from the worker, and its repair issues appear on the host. The worker also tells the host which issue details to redact in those downloads. When a worker stops, the host hides its issues until the integration raises them again, except for persistent ones.
6. An integration's `Store` uses its normal host file at `.storage/<key>`. Pass `owner=entry` for data that belongs to one config entry or `owner=DOMAIN` for shared data. The host checks that the worker runs that entry or domain and that the key and owner match any existing file before it reads, replaces, or deletes it. If the file has no owner, the host refuses access. A dependency that only runs in the worker because an integration needs it, such as `network` or `zone`, works with its defaults: it does not see the host's data, and its changes are not saved. The worker handles serialization and version migrations. The host also persists config entry updates.
7. Each worker starts with empty registries. Stores that Core owns inside the worker (`owner="homeassistant"`), such as the restore snapshots and the instance ID, live in `.storage/sandbox/<group>/` and never replace those of the host. The worker sends entity states every 15 minutes and when it stops. The next worker matches them by unique ID.

On a worker crash, its proxy entities become unavailable. The host starts a new worker and reloads its entries. One crash affects every integration in that worker.

The host pings each worker. After three missed pings in a row it kills the worker, which then restarts like a crashed one. A worker that stops three times in a row, without staying responsive for 60 seconds in between, is not restarted again. The host raises a repair issue, and reloading any entry in that worker tries again and brings back the others.

Actions that the host forwards to a worker have no timeout, like actions on the host. Actions that hang do not block other calls to the worker. Unloading an entry and cleaning up after a deleted one each time out after 60 seconds, so that an integration that hangs there does not block deleting its entry.

## Code map

Paths below are relative to this package.

| Area | Start here |
| --- | --- |
| Host routing and worker management | [router.py](../../homeassistant/components/sandbox/router.py), [manager.py](../../homeassistant/components/sandbox/manager.py) |
| Host ownership checks and entity registration | [bridge.py](../../homeassistant/components/sandbox/bridge.py) |
| Store access and persistence | [store.py](../../homeassistant/components/sandbox/store.py), [sandbox_bridge.py](homeassistant_sandbox/sandbox_bridge.py) |
| Typed proxy entities | [entity/](../../homeassistant/components/sandbox/entity/) |
| Worker startup and shutdown | [runtime.py](homeassistant_sandbox/runtime.py) |
| Integration and flow execution | [entry_runner.py](homeassistant_sandbox/entry_runner.py), [flow_runner.py](homeassistant_sandbox/flow_runner.py) |
| Entity export and configuration writeback | [entity_bridge.py](homeassistant_sandbox/entity_bridge.py), [entry_sync.py](homeassistant_sandbox/entry_sync.py) |
| Wire contract | [sandbox.proto](proto/sandbox.proto), [channel.py](homeassistant_sandbox/channel.py) |
| Host and real-worker tests | [tests/components/sandbox/](../../tests/components/sandbox/) |
| Worker tests and compatibility adapters | [tests/](tests/), [testing/](homeassistant_sandbox/testing/) |

Core hooks live in `config_entries.py`, `bootstrap.py`, and `setup.py` for routing; `helpers/entity_component.py` for proxy entity platforms; `helpers/storage.py` for persistence; and `loader.py` and `helpers/translation.py` for remote metadata and strings. These paths are under `homeassistant/` at the repository root.

## Run locally

Use a separate development configuration. **Entry placement is still one-way.** To run a sandboxed integration on the host again, delete the entry and add it again. Removing an entry can also delete its Store.

From the Core repository root:

```sh
uv venv .venv
. .venv/bin/activate
script/setup
deactivate
```

`script/setup` installs integration requirements for Core development. The host starts workers with its own Python interpreter. The worker disables automatic requirement installation, so that environment must contain the selected integration's dependencies.

Start with the `random` integration, which needs no external device or service. Add it to the development configuration:

```yaml
sandbox:
  integrations:
    - random
```

Start the host from the repository root:

```sh
uv run --no-sync hass -c config
```

In Home Assistant, go to **Settings → Devices & services → Helpers**, select **Create helper**, and choose **Random**. Create a sensor or binary sensor. Its config flow and entity run in the worker. The host launches the worker when needed. Running the worker module alone does not connect it to a host.

A missing or empty list leaves routing inactive. A selected integration that cannot run in a worker stays on the host, and Home Assistant logs a warning with the reason. The rules are in [classifier.py](../../homeassistant/components/sandbox/classifier.py) and [const.py](../../homeassistant/components/sandbox/const.py). If you remove a domain from the list, its sandboxed entries refuse setup until you add it back.

For selected domains, the host skips both `async_setup` and synchronous `setup`, even when YAML is present. Only config entries run in the worker. YAML-created instances are outside scope. The host also refuses to import the code of a selected integration, so its platforms for features such as the logbook, system health, or energy do nothing on the host. Startup or setup failure leaves the entry in error, without local fallback.

Built-in code comes from the matching checkout. Custom code requires a registered source resolver with a repository URL, commit ref, and integration path. The worker fetches the source before setup. Marketplace installation metadata is not yet connected to this resolver.

## Tests and protocol changes

Run host tests from the repository root:

```sh
uv run --no-sync pytest tests/components/sandbox
```

Run worker tests in their own environment:

```sh
cd packages/home-assistant-sandbox
uv sync
uv run --no-sync pytest
```

The host suite includes actual subprocess tests. In-process adapters alone do not verify the process boundary. For Core hook changes, also run the affected config-entry, setup, bootstrap, loader, or helper tests.

The protocol is symmetric: either side can send requests, responses, and pushes. Stream frames contain length-prefixed Protobuf messages. Handlers can call back through the channel. Keep the reader free to dispatch replies.

`channel.py`, `codec_protobuf.py`, `messages.py`, `entry_sync.py`, and the generated bindings are mirrored between the host and worker. Change both copies together. After protocol changes, run these commands from the repository root:

```sh
bash packages/home-assistant-sandbox/proto/generate.sh
bash packages/home-assistant-sandbox/proto/check_mirror_drift.sh
bash packages/home-assistant-sandbox/proto/check_drift.sh
uv run --no-sync prek run --files <changed-files>
```

The generator uses a temporary environment with pinned compiler dependencies. Do not edit generated bindings by hand. Add coverage for both ends of a new message, including failure and cleanup behavior.

## Current limits

- Shared Python managers are outside v1. Integrations that need live MQTT, Bluetooth, mesh, or other manager objects stay on the host. An integration's own client library or coordinator can run in its worker.
- Integrations that use OAuth, webhooks, or their own HTTP or WebSocket endpoints stay on the host, because outside requests cannot reach a worker.
- Integrations that provide device automations, triggers, or conditions stay on the host.
- Files that an integration writes to its configuration folder without `Store` are lost when its worker restarts.
- State or registry access across groups is incomplete. Integrations that depend on other integrations need individual verification.
- Streaming, voice, camera, and subscription APIs need additional protocol support. A typed proxy entity does not establish full platform compatibility.
- Repair issues from a worker have no Fix button. An issue whose text is part of its fix flow shows only its title.
- Forms in sandboxed flows do not show a live preview.
- Flows with an external step, such as an OAuth sign-in, abort at that step.
- When an integration removes an entity or device from the registry itself, the host keeps its registry entry.
- Child devices do not appear on the host, and their entities appear without a device.
- If a worker crashes while it sets up an entry, that entry needs a manual reload.
- Stdio and Unix sockets are implemented. Remote WebSocket transport and importing entities from an independent Home Assistant are proposals, not implemented features.
- Container deployment is outside v1.

## Work together

Use merges to bring `dev` into the shared `sandbox` branch. Do not rebase or force-push the shared branch. Build focused changes on top of it so other contributors can follow the history.

Keep changes within one area where possible: host routing, worker lifecycle, proxy entities, protocol, or tests. For changes across areas, include both sides in the same commit. Preserve ownership checks, entry/subentry IDs, and cleanup on unload or disconnect.

Keep this README aligned with the implementation. Document limitations when adding partial support. Detailed contributor guides can move to [Home Assistant Contributors](https://contributors.home-assistant.io/) when the interfaces are ready.
