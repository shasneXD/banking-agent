from importlib import import_module
import unittest

import boto3
from botocore.stub import Stubber


class RerankTests(unittest.TestCase):
    def test_preserves_source_indices(self):
        rank = import_module("lambda.rerank_policy.lambda_function").rank
        client = boto3.client("bedrock-agent-runtime", region_name="us-west-2",
                              aws_access_key_id="test", aws_secret_access_key="test")
        passages = ["Keep a record of the call.", "Verify before card blocking."]
        model = "arn:aws:bedrock:us-west-2::foundation-model/amazon.rerank-v1:0"
        with Stubber(client) as stub:
            stub.add_response("rerank", {"results": [{"index":1, "relevanceScore":0.93},{"index":0,"relevanceScore":0.12}]})
            result = rank(client, model, "What should the rep do first?", passages)
            self.assertEqual(passages[result["ranked_passages"][0]["index"]], passages[1])
            with self.assertRaises(ValueError):
                rank(client, model, "Question", [])
