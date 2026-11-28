"""Upload the fictional policy and wait for the existing Bedrock S3 data source to finish indexing it."""
import argparse
import time
from pathlib import Path
from urllib.parse import urlsplit

import boto3


def sync(kb, source, uri):
    bedrock = boto3.client("bedrock-agent")
    config = bedrock.get_data_source(knowledgeBaseId=kb, dataSourceId=source)["dataSource"]["dataSourceConfiguration"]
    s3 = config.get("s3Configuration", {})
    obj = urlsplit(uri)
    key = obj.path.lstrip("/")
    if (obj.scheme != "s3" or not key.endswith("/lost-debit-card.md") or obj.query or obj.fragment or
            s3.get("bucketArn", "").split(":::")[-1] != obj.netloc):
        raise ValueError("Use an S3 object under the configured lab data source ending in /lost-debit-card.md")
    prefixes = s3.get("inclusionPrefixes") or [""]
    if not any(key.startswith(prefix) for prefix in prefixes):
        raise ValueError("Object is outside the data source inclusion prefixes")
    file = Path(__file__).resolve().parents[1] / "policies/lost-debit-card.md"
    boto3.client("s3").upload_file(str(file), obj.netloc, key, ExtraArgs={"ContentType": "text/markdown"})
    job = bedrock.start_ingestion_job(knowledgeBaseId=kb, dataSourceId=source)["ingestionJob"]
    while job["status"] in {"STARTING", "IN_PROGRESS", "STOPPING"}:
        time.sleep(5)
        job = bedrock.get_ingestion_job(knowledgeBaseId=kb, dataSourceId=source, ingestionJobId=job["ingestionJobId"])["ingestionJob"]
    if job["status"] != "COMPLETE" or job.get("statistics", {}).get("numberOfDocumentsFailed", 0):
        raise RuntimeError(f"Ingestion {job['ingestionJobId']} finished with status {job['status']}. Check document failures.")
    print(f"Completed ingestion {job['ingestionJobId']}")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for arg in ("knowledge_base_id", "data_source_id", "policy_s3_uri"):
        cli.add_argument(arg)
    args = cli.parse_args()
    sync(args.knowledge_base_id, args.data_source_id, args.policy_s3_uri)
