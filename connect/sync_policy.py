"""Upload fictional policies and metadata, then wait for Bedrock to index them."""
import argparse
import json
import math
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import boto3
from botocore.config import Config

POLICY = Path(__file__).resolve().parents[1] / "policies/lost-debit-card.md"
POLICY_ACTIONS = {
    "block-account.md": "BLOCK_ACCOUNT",
    "change-email-address.md": "CHANGE_EMAIL",
    "change-phone-number.md": "CHANGE_PHONE",
    "lost-debit-card.md": "BLOCK_CARD",
}
METADATA_TEXT_LIMITS = {"procedure_name": 120, "button_label": 80, "confirmation_text": 320}
METADATA_FIELDS = {"action_id", *METADATA_TEXT_LIMITS}
METADATA_MAX_BYTES = 10_000
ACTIVE_INGESTION_STATES = {"STARTING", "IN_PROGRESS", "STOPPING"}


def s3_connector(config):
    if config["type"] == "S3":
        connection = config["s3Configuration"]
        bucket = connection["bucketArn"].split(":::")[-1]
        return bucket, connection.get("bucketOwnerAccountId"), connection

    if config["type"] == "MANAGED_KNOWLEDGE_BASE_CONNECTOR":
        connector = config["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]
        if isinstance(connector, str):
            connector = json.loads(connector)
        if connector["type"] == "S3":
            if connector.get("metadataFilesPrefix"):
                raise ValueError("Use the connector's default colocated metadata location for this sync")
            connection = connector["connectionConfiguration"]
            return (
                connection["bucketName"],
                connection.get("bucketOwnerAccountId"),
                connector.get("filterConfiguration") or {},
            )

    raise ValueError("The configured knowledge base data source must be an S3 connector")


def check_filters(key, filters, policy_size):
    include_prefixes = tuple(filters.get("inclusionPrefixes") or ())
    exclude_prefixes = tuple(filters.get("exclusionPrefixes") or ())
    include_patterns = filters.get("inclusionPatterns") or []
    exclude_patterns = filters.get("exclusionPatterns") or []
    try:
        if (
            (include_prefixes and not key.startswith(include_prefixes))
            or key.startswith(exclude_prefixes)
            or (include_patterns and not any(re.fullmatch(pattern, key) for pattern in include_patterns))
            or any(re.fullmatch(pattern, key) for pattern in exclude_patterns)
        ):
            raise ValueError("The policy object is outside the data source filters")
    except re.error as exc:
        raise ValueError("The data source contains an unsupported regex filter") from exc

    max_size_mb = filters.get("maxFileSizeInMegaBytes")
    if max_size_mb is not None:
        max_size_mb = float(max_size_mb)
        if not math.isfinite(max_size_mb) or policy_size > max_size_mb * 1024**2:
            raise ValueError("The policy file is outside the data source file size limit")


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def read_metadata(policy):
    sidecar = policy.with_name(policy.name + ".metadata.json")
    body = sidecar.read_bytes()
    if len(body) > METADATA_MAX_BYTES:
        raise ValueError(f"{sidecar.name} exceeds Bedrock's 10 KB metadata limit")
    try:
        document = json.loads(body.decode("utf-8"), object_pairs_hook=unique_fields)
    except ValueError as exc:
        raise ValueError(f"{sidecar.name} must contain valid UTF-8 JSON without duplicate fields") from exc
    if not isinstance(document, dict) or set(document) != {"metadataAttributes"}:
        raise ValueError(f"{sidecar.name} must contain a metadataAttributes object")
    attributes = document["metadataAttributes"]
    if not isinstance(attributes, dict) or set(attributes) != METADATA_FIELDS:
        raise ValueError(f"{sidecar.name} must contain the four policy metadata fields")
    for field, attribute in attributes.items():
        value = attribute.get("value") if isinstance(attribute, dict) else None
        text = value.get("stringValue") if isinstance(value, dict) else None
        if (
            not isinstance(text, str)
            or not text
            or text != text.strip()
            or not text.isprintable()
            or attribute != {"value": {"type": "STRING", "stringValue": text}}
        ):
            raise ValueError(f"{sidecar.name} field {field} must be a non-empty typed string")
        if field == "action_id" and text != POLICY_ACTIONS[policy.name]:
            raise ValueError(f"{sidecar.name} action_id does not match the policy")
        if field in METADATA_TEXT_LIMITS and len(text) > METADATA_TEXT_LIMITS[field]:
            raise ValueError(f"{sidecar.name} field {field} exceeds its display limit")
    return body


def wait_for_ingestion(bedrock, source_args, job, timeout_seconds):
    job_id = job["ingestionJobId"]
    deadline = time.monotonic() + timeout_seconds
    while job["status"] in ACTIVE_INGESTION_STATES:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Ingestion {job_id} was still {job['status']}. Check the existing job before retrying.")
        time.sleep(min(5, remaining))
        if time.monotonic() < deadline:
            job = bedrock.get_ingestion_job(**source_args, ingestionJobId=job_id)["ingestionJob"]
    if job["status"] != "COMPLETE" or job.get("statistics", {}).get("numberOfDocumentsFailed", 0):
        raise RuntimeError(f"Ingestion {job_id} finished with status {job['status']}. Check document failures.")
    print(f"Completed ingestion {job_id}")


def policy_uploads(uri, bucket, *, all_policies):
    obj = urlsplit(uri)
    key = obj.path.removeprefix("/")
    if obj.scheme != "s3" or obj.netloc != bucket or obj.query or obj.fragment:
        raise ValueError("Use an S3 URI in the configured data source bucket")
    if all_policies:
        if not key or not key.endswith("/"):
            raise ValueError("Use a non-empty policy S3 prefix ending in /")
        return [(POLICY.parent / name, key + name) for name in sorted(POLICY_ACTIONS)]
    name = key.rsplit("/", 1)[-1]
    if name not in POLICY_ACTIONS:
        raise ValueError(f"Use an S3 object named {', '.join(sorted(POLICY_ACTIONS))}")
    return [(POLICY.parent / name, key)]


def sync(kb, source, uri, *, all_policies=False, timeout_seconds=600):
    if timeout_seconds <= 0:
        raise ValueError("The ingestion timeout must be positive")
    source_args = {"knowledgeBaseId": kb, "dataSourceId": source}
    client_config = Config(connect_timeout=5, read_timeout=10, retries={"total_max_attempts": 2})
    bedrock = boto3.client("bedrock-agent", config=client_config)
    data_source = bedrock.get_data_source(**source_args)["dataSource"]
    if data_source["status"] != "AVAILABLE":
        raise ValueError(f"The configured data source is {data_source['status']}. It must be AVAILABLE.")
    bucket, owner, filters = s3_connector(data_source["dataSourceConfiguration"])
    metadata_files = []
    documents = []
    for policy, key in policy_uploads(uri, bucket, all_policies=all_policies):
        body = policy.read_bytes()
        if not body.decode("utf-8").strip():
            raise ValueError(f"{policy.name} is empty")
        check_filters(key, filters, len(body))
        metadata_files.append((key + ".metadata.json", read_metadata(policy), "application/json"))
        documents.append((key, body, "text/markdown"))

    upload_args = {"Bucket": bucket}
    if owner:
        upload_args["ExpectedBucketOwner"] = owner
    s3 = boto3.client("s3", config=client_config)
    for key, body, content_type in metadata_files + documents:
        s3.put_object(**upload_args, Key=key, Body=body, ContentType=content_type)
    job = bedrock.start_ingestion_job(**source_args)["ingestionJob"]
    wait_for_ingestion(bedrock, source_args, job, timeout_seconds)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("knowledge_base_id", "data_source_id", "policy_s3_uri"):
        cli.add_argument(arg)
    cli.add_argument("--all-policies", action="store_true", help="Upload all four policy pairs to an S3 prefix ending in /")
    cli.add_argument("--timeout-seconds", type=int, default=600, help="Maximum time to poll ingestion (default: 600)")
    args = cli.parse_args()
    sync(args.knowledge_base_id, args.data_source_id, args.policy_s3_uri,
         all_policies=args.all_policies, timeout_seconds=args.timeout_seconds)
