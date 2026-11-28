"""Prepend the assistant and real-time analytics blocks to an exported lab flow; emit a new draft."""
import argparse
import json
from pathlib import Path
from uuid import uuid4


def attach(flow, assistant_arn):
    old_start = flow["StartAction"]
    if old_start not in {item["Identifier"] for item in flow["Actions"]}:
        raise ValueError("Invalid exported flow entry point")
    if any(a["Type"] in {"CreateWisdomSession", "UpdateContactRecordingAndAnalyticsBehavior", "UpdateContactRecordingBehavior"}
           for a in flow["Actions"]):
        raise ValueError("Use the existing assistant/analytics blocks in this flow to avoid conflicting settings.")
    analytics, assistant = str(uuid4()), str(uuid4())
    def block(id_, type_, parameters, next_):
        return {"Identifier": id_, "Type": type_, "Parameters": parameters,
                "Transitions": {"NextAction": next_, "Errors": [{"NextAction": old_start, "ErrorType": "NoMatchingError"}]}}
    flow["Actions"][:0] = [
        block(analytics, "UpdateContactRecordingAndAnalyticsBehavior", {"VoiceBehavior": {
            "VoiceRecordingBehavior": {"RecordedParticipants": ["Agent", "Customer"], "IVRRecordingBehavior": "Disabled"},
            "VoiceAnalyticsBehavior": {"Enabled": "True", "AnalyticsLanguage": "en-US", "AnalyticsModes": ["RealTime"],
                "ConversationalAnalyticsRedactionConfiguration": {"Enabled": "True", "RedactionResults": "RedactedOnly",
                                                                  "RedactionMaskMode": "PII"}}}}, assistant),
        block(assistant, "CreateWisdomSession", {"WisdomAssistantArn": assistant_arn}, old_start)]
    flow["StartAction"] = analytics
    return flow


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("export", type=Path)
    cli.add_argument("assistant_arn")
    args = cli.parse_args()
    print(json.dumps(attach(json.loads(args.export.read_text()), args.assistant_arn), indent=2))
