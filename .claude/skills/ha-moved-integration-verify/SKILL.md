---
name: ha-moved-integration-verify
description: Verifies an entry in MOVED_INTEGRATIONS in homeassistant/loader.py, the built-in integrations that move to a custom integration in the Marketplace. Checks that the pinned release exists, that the Marketplace catalog lists the repository, that it has the same domain, and that its config flow accepts the config entries the built-in integration created. Use when a change adds or changes a MOVED_INTEGRATIONS entry, or when asked to check if a custom integration can replace a built-in one.
---

# Verify a moved integration

A `MOVED_INTEGRATIONS` entry maps a built-in domain to a GitHub repository and a pinned release. The Marketplace repair installs exactly that release into `custom_components/<domain>`. After a restart the custom integration loads the existing config entries of the built-in integration, without a migration step in between. Nothing checks this at runtime, so this review is the check.

Verify each added or changed entry. Compare against the built-in integration as it is on the branch under review.

The custom integration is third-party code. Read it as data with `gh api`. Never install, import or run it.

## 1. Release and catalog

- The pinned version is a release tag of the repository: `gh release view <version> --repo <repository>`. A tag without a release, or a pre-release, is a finding.
- The published Marketplace catalog lists the repository as an integration. The repair refuses repositories that are not in it. The comparison ignores case. The `domain` of the catalog entry is the built-in domain. The repair compares that value before it reads the pinned release, and refuses the move when it differs. Read the catalog at `https://data-v2.hacs.xyz/integration/data.json`, an object of entries with a `full_name`. The `hacs/default` source list is not enough, a repository can be there before it is in the published catalog. When you cannot reach the catalog, report this check as **unverified**.

## 2. Domain and manifest

Read `hacs.json` at the tag. When it sets `content_in_root`, the integration is in the repository root, else in `custom_components/<domain>/`. Read the files at the tag with `gh api "repos/<repository>/contents/<path>?ref=<version>" -H "Accept: application/vnd.github.raw"`. When it sets `zip_release`, the Marketplace installs the release asset named in `filename`. It still reads `manifest.json` from the tree at the tag first and refuses the install without it, so check the tree manifest too. Then download the asset with `gh release download <version> --repo <repository> --pattern <filename>` into a new empty directory in the scratchpad, unzip it there and read the files. The checks below apply to both.

- `manifest.json` has the same `domain` as the built-in integration, and a `version`. In a release ZIP, `manifest.json` must be at the root of the archive. The Marketplace extracts the ZIP into `custom_components/<domain>` as it is, it does not remove a parent folder.
- When the built-in integration has `config_flow: true`, the custom integration has it too.

## 3. Config entries

Read the `ConfigFlow` class with `domain=` in `config_flow.py` of both integrations. Resolve `VERSION` and `MINOR_VERSION` by hand. They can come from constants, from other modules of the package, or from a base class. When a value is not set, the default is 1.

- `VERSION` is the same in both. Home Assistant does not set up an entry with a higher major version than the handler. A custom integration with a higher major version must migrate the built-in version in `async_migrate_entry`. Check that it does.
- The custom `MINOR_VERSION` is at least the built-in one. A lower value still loads, but the custom code then gets entries that a newer minor version wrote.
- The custom integration reads the same `entry.data` and `entry.options` keys, the same `unique_id` format and the same subentry types that the built-in integration stores. Compare the config flow with the modules that read the entry, for example `__init__.py` and the coordinator. A key the built-in integration does not store, and that the custom integration reads without a default, is a finding.
- Entity and device unique IDs keep their format, otherwise the entity registry creates new entities. Compare how the platforms build `_attr_unique_id` and the device identifiers.

## 4. Report

List each finding with the entry, the evidence (file and line at the tag, or the command output) and the fix. The fix is usually another pinned version. List each check you could not make as **unverified**, with the reason. If all checks pass, say so in one line, and name the version you checked.
