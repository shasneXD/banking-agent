# Banking Support Agent AWS Starter

This starter follows the clarified architecture: Amazon Connect owns the call; transcript/context and a Bedrock Knowledge Base support intent and document retrieval; the assistant presents guidance plus proposed action buttons to the support representative; authentication happens through a controlled IVR/contact-flow path; Salesforce reads are exposed as MCP tools through AgentCore Gateway. The knowledge base and Salesforce MCP path are separate.

## What is included

- `mcp-server/`: Python MCP server for Salesforce read-only Case lookup. It runs with fictional mock data by default. Live mode uses OAuth client credentials and AWS Secrets Manager.
- `lambda/insurance_demo_tool/`: a demo-only Lambda response modeled on the Lambda you already created. It never changes coverage or calls a real system.
- `gateway/`: reference JSON for adding an AgentCore Runtime MCP server as a distinct Gateway target.
- `iam/`: least-privilege starting policy for reading the Salesforce secret.
- `docs/`: deployment sequencing, Connect/IVR design notes, and an agent prompt.
- `architecture/`: Mermaid source for the architecture.
- `vscode/START_HERE.md`: what to open and edit in VS Code.

## Safety defaults

1. `SALESFORCE_MODE=mock`; no network call to Salesforce occurs in mock mode.
2. The MCP server exposes only read-only Case tools. No create/update/delete Salesforce operations are defined.
3. The demo Lambda returns fictional training data only.
4. Do not put Salesforce client secrets, access tokens, customer PII, or real OTP/PIN values in source code, `.env`, logs, or chat.
5. A production identity check must happen in an approved IVR/identity system. This starter does not authenticate callers and does not claim that a demo response proves identity.

## Current AWS lab state

The current lab has a fictional S3 Knowledge Base, a read-only demo Lambda, and an AgentCore Gateway with a Lambda target. It does not yet have an AgentCore Runtime MCP server, a Salesforce sandbox connection, or an Amazon Connect instance/flow. Add the MCP Runtime as another Gateway target; do not replace the existing Lambda target. See `docs/DEPLOYMENT.md`.

## Fast local start

Requires Python 3.10+ and `uv` or `pip`.

```bash
cd mcp-server
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\\Scripts\\activate
pip install -r requirements.txt
python main.py
```

The MCP server listens on `http://localhost:8000/mcp`; health check is `http://localhost:8000/ping`. In this local mock mode the tools use fictional Salesforce-shaped records. This is a code starter, not a deployed service.

For live sandbox mode, create and configure a Salesforce External Client App with OAuth client credentials and a dedicated integration user with read-only Case access. Store JSON in Secrets Manager with keys `login_url`, `client_id`, and `client_secret`, then set `SALESFORCE_MODE=live` and `SALESFORCE_SECRET_ARN`. Never use production banking data in this learning lab.
