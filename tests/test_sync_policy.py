import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch

from connect import sync_policy
from support.procedures import PROCEDURES, load_policy_metadata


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
        sidecar = sync_policy.POLICY.with_name("lost-debit-card.md.metadata.json")
        args = {"Bucket": "synthetic-policy-lab", "ExpectedBucketOwner": "123456789012"}
        self.assertEqual(self.s3.put_object.call_args_list, [
            call(**args, Key="policies/lost-debit-card.md.metadata.json",
                 Body=sidecar.read_bytes(), ContentType="application/json"),
            call(**args, Key="policies/lost-debit-card.md",
                 Body=sync_policy.POLICY.read_bytes(), ContentType="text/markdown"),
        ])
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

        self.s3.put_object.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_batch_upload_validates_all_keys_and_syncs_once(self):
        prefix = "s3://synthetic-policy-lab/policies/"
        filters = self.config["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]["filterConfiguration"]
        filters["exclusionPatterns"] = [r".*lost-debit-card\.md"]
        with self.assertRaisesRegex(ValueError, "outside the data source"):
            self.sync(prefix, all_policies=True)
        self.s3.put_object.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

        filters.pop("exclusionPatterns")
        self.sync(prefix, all_policies=True)
        documents = ["policies/block-account.md", "policies/change-email-address.md",
                     "policies/change-phone-number.md", "policies/lost-debit-card.md"]
        uploads = [upload.kwargs for upload in self.s3.put_object.call_args_list]
        self.assertEqual([upload["Key"] for upload in uploads],
                         [key + ".metadata.json" for key in documents] + documents)
        for sidecar, document in zip(uploads[:4], uploads[4:]):
            self.assertEqual(sidecar["ContentType"], "application/json")
            self.assertEqual(document["ContentType"], "text/markdown")
            directory = sync_policy.POLICY.parent
            self.assertEqual(sidecar["Body"], (directory / Path(sidecar["Key"]).name).read_bytes())
            self.assertEqual(document["Body"], (directory / Path(document["Key"]).name).read_bytes())
        self.bedrock.start_ingestion_job.assert_called_once_with(knowledgeBaseId="kb-test", dataSourceId="source-test")

    def test_sidecar_fixtures_preserve_copy_of_all_selectable_procedures(self):
        selectable = [procedure for procedure in PROCEDURES.values() if procedure.selectable]
        self.assertEqual(set(sync_policy.POLICY_ACTIONS), {procedure.policy_filename for procedure in selectable})
        expected_copy = {
            "BLOCK_CARD": ("Block Card", "Customer confirmed this card should be blocked"),
            "BLOCK_ACCOUNT": ("Block Account", "Customer confirmed this account should be blocked"),
            "CHANGE_PHONE": ("Change Phone Number", "Customer confirmed replacing the registered phone number"),
            "CHANGE_EMAIL": ("Change Email Address", "Customer confirmed this new fictional email address"),
        }
        for procedure in selectable:
            with self.subTest(action=procedure.action):
                metadata = load_policy_metadata(procedure)
                self.assertIsNotNone(metadata)
                self.assertEqual(metadata.action_id, procedure.action)
                self.assertEqual((metadata.button_label, metadata.confirmation_text), expected_copy[procedure.action])
                self.assertTrue(metadata.procedure_name)

    def test_missing_or_invalid_last_sidecar_prevents_all_uploads(self):
        prefix = "s3://synthetic-policy-lab/policies/"
        stock = sync_policy.POLICY.parent
        with TemporaryDirectory() as folder:
            folder = Path(folder)
            for name in sorted(sync_policy.POLICY_ACTIONS):
                for filename in (name, name + ".metadata.json"):
                    (folder / filename).write_bytes((stock / filename).read_bytes())
            last = folder / "lost-debit-card.md.metadata.json"
            valid = last.read_text()
            malformed = valid.replace('"BLOCK_CARD"', '"BLOCK_ACCOUNT"')
            duplicate = valid.replace('"type": "STRING"', '"type": "STRING", "type": "STRING"', 1)
            with patch.object(sync_policy, "POLICY", folder / "lost-debit-card.md"):
                for body, diagnostic in (
                    (malformed, "action_id does not match"),
                    (duplicate, "without duplicate fields"),
                    (valid.replace('"type": "STRING"', '"type": "NUMBER"', 1), "typed string"),
                    (valid.replace('"Block Card"', '"' + "x" * 81 + '"'), "display limit"),
                    (" " * (sync_policy.METADATA_MAX_BYTES + 1), "10 KB metadata limit"),
                ):
                    with self.subTest(diagnostic=diagnostic):
                        last.write_text(body)
                        with self.assertRaisesRegex(ValueError, diagnostic):
                            self.sync(prefix, all_policies=True)
                last.unlink()
                with self.assertRaisesRegex(FileNotFoundError, "lost-debit-card.md.metadata.json"):
                    self.sync(prefix, all_policies=True)

        self.s3.put_object.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_single_sync_accepts_active_policy_but_rejects_archived_policy(self):
        with self.assertRaisesRegex(ValueError, "Use an S3 object named"):
            self.sync("s3://synthetic-policy-lab/policies/cancel-credit-card.md")
        self.s3.put_object.assert_not_called()
        self.sync("s3://synthetic-policy-lab/policies/change-email-address.md")
        self.assertEqual([upload.kwargs["Key"] for upload in self.s3.put_object.call_args_list], [
            "policies/change-email-address.md.metadata.json", "policies/change-email-address.md",
        ])

    def test_separate_metadata_prefix_is_rejected_before_writes(self):
        connector = self.config["managedKnowledgeBaseConnectorConfiguration"]["connectorParameters"]
        connector["metadataFilesPrefix"] = "metadata/"
        with self.assertRaisesRegex(ValueError, "colocated metadata"):
            self.sync()
        self.s3.put_object.assert_not_called()
        self.bedrock.start_ingestion_job.assert_not_called()

    def test_sidecar_upload_error_skips_documents_and_ingestion(self):
        self.s3.put_object.side_effect = [{}, RuntimeError("S3 put failed")]
        with self.assertRaisesRegex(RuntimeError, "S3 put failed"):
            self.sync("s3://synthetic-policy-lab/policies/", all_policies=True)
        self.assertEqual([upload.kwargs["ContentType"] for upload in self.s3.put_object.call_args_list],
                         ["application/json", "application/json"])
        self.bedrock.start_ingestion_job.assert_not_called()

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
