"""Helpers for the AWS S3 integration."""

import json
import logging
from typing import Any

from aiobotocore.client import AioBaseClient as S3Client
from botocore.exceptions import ClientError

from homeassistant.components.backup import AgentBackup

_LOGGER = logging.getLogger(__name__)

# ClientError codes that only concern a single metadata file
_SKIPPABLE_ERROR_CODES = frozenset({"404", "InvalidObjectState", "NoSuchKey"})

# Error codes of failures that are worth retrying
_TRANSIENT_ERROR_CODES = frozenset(
    {
        "IDPCommunicationError",
        "InternalError",
        "InternalFailure",
        "RequestLimitExceeded",
        "RequestTimeout",
        "RequestTimeoutException",
        "ServiceUnavailable",
        "SlowDown",
        "Throttling",
        "ThrottlingException",
        "TooManyRequestsException",
    }
)


def is_transient_error(err: ClientError) -> bool:
    """Return whether an AWS error is worth retrying.

    Signing a request can raise a ClientError from STS or from the SSO
    credential provider, for example when the web identity token exchange is
    throttled, so this does not look at the S3 endpoint only.
    """
    response = err.response
    if response.get("Error", {}).get("Code") in _TRANSIENT_ERROR_CODES:
        return True
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status is not None and (status == 429 or status >= 500)


async def async_list_backups_from_s3(
    client: S3Client,
    bucket: str,
    prefix: str,
) -> list[AgentBackup]:
    """List backups from an S3 bucket by reading metadata files."""
    paginator = client.get_paginator("list_objects_v2")
    metadata_files: list[dict[str, Any]] = []

    list_kwargs: dict[str, Any] = {"Bucket": bucket}
    if prefix:
        list_kwargs["Prefix"] = prefix + "/"

    async for page in paginator.paginate(**list_kwargs):
        metadata_files.extend(
            obj
            for obj in page.get("Contents", [])
            if obj["Key"].endswith(".metadata.json")
        )

    backups: list[AgentBackup] = []
    for metadata_file in metadata_files:
        try:
            metadata_response = await client.get_object(
                Bucket=bucket, Key=metadata_file["Key"]
            )
            metadata_content = await metadata_response["Body"].read()
            metadata_json = json.loads(metadata_content)
        except ClientError as err:
            if (
                err.operation_name != "GetObject"
                or err.response.get("Error", {}).get("Code")
                not in _SKIPPABLE_ERROR_CODES
            ):
                # Only a failed read of this object is skippable: a credential
                # or service error must not look like missing metadata
                raise
            _LOGGER.warning(
                "Failed to process metadata file %s: %s",
                metadata_file["Key"],
                err,
            )
            continue
        except json.JSONDecodeError as err:
            _LOGGER.warning(
                "Failed to process metadata file %s: %s",
                metadata_file["Key"],
                err,
            )
            continue
        try:
            backup = AgentBackup.from_dict(metadata_json)
        except (KeyError, TypeError, ValueError) as err:
            _LOGGER.warning(
                "Failed to parse metadata in file %s: %s",
                metadata_file["Key"],
                err,
            )
            continue
        backups.append(backup)

    return backups
