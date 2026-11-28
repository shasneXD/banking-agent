"""Optional read-only Connect orchestration tool. Indices refer to original cited passages."""
import os

import boto3


def rank(client, model, query, passages):
    if not isinstance(query, str) or not 1 <= len(query.strip()) <= 512:
        raise ValueError("Provide a short policy question")
    if not isinstance(passages, list) or not 1 <= len(passages) <= 20:
        raise ValueError("Supply 1 to 20 passages from Retrieve")
    if any(not isinstance(p, str) or not 1 <= len(p.strip()) <= 8000 for p in passages):
        raise ValueError("Invalid passage text")
    response = client.rerank(
        queries=[{"type": "TEXT", "textQuery": {"text": query}}],
        sources=[{"type": "INLINE", "inlineDocumentSource": {"type": "TEXT", "textDocument": {"text": p}}}
                 for p in passages],
        rerankingConfiguration={"type": "BEDROCK_RERANKING_MODEL", "bedrockRerankingConfiguration": {
            "modelConfiguration": {"modelArn": model}, "numberOfResults": min(3, len(passages))}})
    return {"ranked_passages": [{"index": r["index"], "score": r["relevanceScore"]} for r in response["results"]]}


def lambda_handler(event, context):
    return rank(boto3.client("bedrock-agent-runtime"), os.environ["RERANK_MODEL_ARN"],
                event["query"], event["passages"])
