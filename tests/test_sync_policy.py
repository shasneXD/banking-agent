import json
import unittest
from unittest.mock import Mock, patch

from connect import sync_policy


class PolicySyncTest(unittest.TestCase):
    def setUp(self):
        self.bedrock = Mock()
        self.s3 = Mock()
        clients = {"bedrock-agent": self.bedrock, "s3": self.s3}
        client = patch.object(sync_policy.boto3, "client", side_effect=lambda service, **_: clients[service])
        self.addCleanup(client.stop)
        client.start()
        self.config = {
            "type": "MANAGED_KNOWLEDGE_BASE_CONNECTOR",
            "managedKnowledgeBaseConnectorConfiguration": {
                "connectorParameters": {
                    "type": "S3",
                    "version": "1",
                    "connectionConfiguration": {
                        "bucketName": "synthetic-policy-lab",
                        "bucketOwnerAccountId": "123456789012",
                    },
                    "filterConfiguration": {
                        "inclusionPrefixes": ["policies/"],
                        "inclusionPatterns": [r".*\.md"],
                        "maxFileSizeInMegaBytes": "10240",
                    },
                },
            },
        }
        self.source = {
            "status": "AVAILABLE",
            "dataSourceConfiguration": self.config,
        }
        self.bedrock.get_data_source.return_value = {"dataSource": self.source}
        self.bedrock.start_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "job-test", "status": "COMPLETE"},
        }

    def sync(self, uri="s3://synthetic-policy-lab/policies/lost-debit-card.md", **kwargs):
        sync_policy.sync("kb-test", "source-test", uri, **kwargs)

    def test_managed_connector_discovery_with_serialized_parameters(self):
        wrapper = self.config["managedKnowledgeBaseConnectorConfiguration"]
        wrapper["connectorParameters"] = json.dumps(wrapper["connectorParameters"])

        self.sync()

        self.bedrock.get_data_source.assert_called_once_with(knowledgeBaseId="kb-test", dataSourceId="source-test")
        self.s3.upload_file.assert_called_once_with(
            str(sync_policy.POLICY),
            "synthetic-policy-lab",
            "policies/lost-debit-card.md",
            ExtraArgs={"ContentType": "text/markdown", "ExpectedBucketOwner": "123456789012"},
        )
        self.bedrock.start_ingestion_job.assert_called_once_with(knowledgeBaseId="kb-test", dataSourceId="source-test")

    def test_managed_connector_filters_prevent_upload(self):
        filters = self.config["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]["filterConfiguration"]
        for invalid_filter in (
            {"inclusionPrefixes": ["other/"]},
            {"exclusionPrefixes": ["policies/"]},
            {"inclusionPatterns": [r".*\.txt"]},
            {"exclusionPatterns": [r".*lost-debit-card\.md"]},
            {"maxFileSizeInMegaBytes": "0"},
        ):
            with self.subTest(invalid_filter=invalid_filter):
                filters.clear()
                filters.update(invalid_filter)
                with self.assertRaisesRegex(ValueError, "outside the data source"):
                    self.sync()

        self.s3.upload_file.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_batch_upload_validates_all_keys_and_syncs_once(self):
        prefix = "s3://synthetic-policy-lab/policies/"
        filters = self.config["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]["filterConfiguration"]
        filters["exclusionPatterns"] = [r".*lost-debit-card\.md"]
        with self.assertRaisesRegex(ValueError, "outside the data source"):
            self.sync(prefix, all_policies=True)
        self.s3.upload_file.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

        filters.pop("exclusionPatterns")
        self.sync(prefix, all_policies=True)
        self.assertEqual([upload.args[2] for upload in self.s3.upload_file.call_args_list], [
            "policies/block-account.md", "policies/change-email-address.md",
            "policies/change-phone-number.md", "policies/lost-debit-card.md",
        ])
        self.bedrock.start_ingestion_job.assert_called_once_with(knowledgeBaseId="kb-test", dataSourceId="source-test")

    def test_self_managed_s3_source_and_existing_job_poll(self):
        self.source["dataSourceConfiguration"] = {
            "type": "S3",
            "s3Configuration": {
                "bucketArn": "arn:aws:s3:::synthetic-policy-lab",
                "inclusionPrefixes": ["policies/"],
            },
        }
        self.bedrock.start_ingestion_job.return_value["ingestionJob"]["status"] = "STARTING"
        self.bedrock.get_ingestion_job.return_value = {
            "ingestionJob": {"ingestionJobId": "job-test", "status": "COMPLETE"},
        }

        with patch.object(sync_policy.time, "sleep"):
            self.sync()

        self.bedrock.get_ingestion_job.assert_called_once_with(
            knowledgeBaseId="kb-test", dataSourceId="source-test", ingestionJobId="job-test",
        )

    def test_ingestion_timeout_names_existing_job_and_does_not_restart(self):
        self.bedrock.start_ingestion_job.return_value["ingestionJob"]["status"] = "IN_PROGRESS"
        with patch.object(sync_policy.time, "monotonic", side_effect=(0, 0, 1, 1)):
            with patch.object(sync_policy.time, "sleep") as sleep:
                with self.assertRaisesRegex(TimeoutError, "job-test was still IN_PROGRESS"):
                    self.sync(timeout_seconds=1)

        sleep.assert_called_once_with(1)
        self.bedrock.get_ingestion_job.assert_not_called()
        self.bedrock.start_ingestion_job.assert_called_once()
