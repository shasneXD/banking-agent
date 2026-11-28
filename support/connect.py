"""Read the current assignment and cited assistant messages for one Connect contact."""
from functools import cached_property
from pathlib import Path
import os
import re
from urllib.parse import unquote, urlsplit

POLICY = Path(__file__).resolve().parents[1] / "policies/lost-debit-card.md"


def s3_source(url):
    """Canonicalize S3 URIs and ordinary AWS S3 HTTPS citation URLs; discard query strings."""
    parts = urlsplit(url)
    if parts.scheme == "s3" and parts.hostname:
        return f"s3://{parts.hostname}{parts.path}"
    if parts.scheme != "https" or not parts.hostname:
        return ""
    endpoint = r"s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com(?:\.cn)?"
    host = re.fullmatch(r"(.+)\." + endpoint, parts.hostname)
    if host:
        return f"s3://{host[1]}{unquote(parts.path)}"
    if re.fullmatch(endpoint, parts.hostname):
        return "s3://" + unquote(parts.path.lstrip("/"))
    return ""


def demo_guidance():
    title, paragraph = POLICY.read_text().strip().split("\n\n", 1)
    return {"text": paragraph, "sources": [title.removeprefix("# ")], "source": "fictional policy", "suggested_actions": ["START_IVR"]}


class Connect:
    @cached_property
    def connect(self):
        import boto3
        return boto3.client("connect", region_name=os.environ["AWS_REGION"])

    @cached_property
    def assistant(self):
        import boto3
        return boto3.client("qconnect", region_name=os.environ["AWS_REGION"])

    def assignment(self, contact_id, rep_id):
        contact = self.connect.describe_contact(InstanceId=os.environ["CONNECT_INSTANCE_ID"], ContactId=contact_id)["Contact"]
        if (contact.get("Id") != contact_id or contact.get("DisconnectTimestamp")
                or contact.get("AgentInfo", {}).get("Id") != rep_id
                or not contact.get("AgentInfo", {}).get("ConnectedToAgentTimestamp")):
            raise PermissionError("Contact is not assigned to this representative")
        return contact.get("WisdomInfo", {}).get("SessionArn")

    def guidance(self, session_arn):
        if not session_arn:
            return None
        _, _, resource = session_arn.partition(":session/")
        parts = resource.split("/")
        if len(parts) != 2 or parts[0] != os.environ["CONNECT_ASSISTANT_ID"]:
            raise ValueError("Unexpected Connect assistant session")
        pages = self.assistant.get_paginator("list_messages").paginate(
            assistantId=parts[0], sessionId=parts[1], filter="TEXT_ONLY")
        latest = None
        for page in pages:
            for message in page["messages"]:
                if message["participant"] == "BOT" and (latest is None or message["timestamp"] > latest["timestamp"]):
                    latest = message
        if not latest:
            return None
        text = latest["value"].get("text", {})
        citations = [c for c in text.get("citations", [])
                     if c.get("referenceType") == "BEDROCK_KB_S3"
                     and s3_source(c.get("sourceURL", "")).startswith(os.environ["POLICY_S3_PREFIX"])]
        if not citations or not text.get("value") or text.get("aiGuardrailAssessment", {}).get("blocked"):
            return None
        return {"text": text["value"], "sources": [c.get("title") or s3_source(c["sourceURL"]) for c in citations],
                "source": "Connect AI", "suggested_actions": ["START_IVR"]
                if any(s3_source(c["sourceURL"]) == os.environ["LOST_CARD_POLICY_URI"] for c in citations) else []}
