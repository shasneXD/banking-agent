# Wire the lab voice flow

The [draft generator](prepare_flow.py) prepends real-time analytics and Connect assistant association to a lab voice flow. [Deployment](../docs/DEPLOYMENT.md) describes choosing the knowledge base and orchestration version, enabling the session reader, and connecting the Salesforce host.

Authenticate starts a fictional server-side IVR job. The backend checks a correlated mock Salesforce result. A production integration would need the bank's approved IVR and its binding from contact to verification outcome. The mock receives only opaque contact, representative, card, and operation references.
