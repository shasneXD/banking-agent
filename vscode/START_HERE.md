# Start here in VS Code

## What you need to write or change in VS Code

Open the extracted `insurance-banking-agent-starter` folder in VS Code. The primary implementation file is:

- `mcp-server/main.py` — Python MCP server. It exposes read-only Salesforce Case lookup tools and uses mock data by default.

Related files you may edit:

- `mcp-server/requirements.txt` — Python packages.
- `mcp-server/.env.example` — safe configuration template; contains placeholders only.
- `docs/agent-instructions.md` — prompt and tool-use rules for the agent.
- `architecture/architecture.mmd` — architecture diagram source.

Do not paste AWS keys, Salesforce secrets, tokens, real customer details, or real OTP/PIN values into VS Code source files. The Lambda demo file can be uploaded in the AWS Lambda console; it does not need to be edited for the MCP server to work.

## First run (mock only)

1. Extract the ZIP.
2. In VS Code, select **File → Open Folder** and choose `insurance-banking-agent-starter`.
3. Open a terminal in VS Code and run:

```bash
cd mcp-server
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python main.py
```

4. Keep mock mode. It is the default. No Salesforce credentials are required.

## Later, for a Salesforce sandbox

After you have a Salesforce sandbox and an External Client App configured for OAuth client credentials, create a JSON secret in AWS Secrets Manager containing `login_url`, `client_id`, and `client_secret`. Give only the AgentCore Runtime execution role permission to read that one secret. Configure `SALESFORCE_MODE=live`, `SALESFORCE_SECRET_ARN`, and optionally `SALESFORCE_API_VERSION` as runtime environment variables. Never commit the secret to Git.

AgentCore Runtime's deployment will be done after the AWS account verification block clears. You can write and review the Python code now; AWS deployment is a later step.
