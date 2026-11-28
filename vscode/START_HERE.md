# Run the banking contact assistant in VS Code

Open the repository root and follow [the local run commands](../README.md).

- [React desktop](../web/src/main.jsx) displays the simulated contact, policy source and rep controls.
- [Python API](../support/app.py) owns contact access, verification state and block eligibility.
- [Python MCP target](../workflows/server.py) runs the mocked Salesforce, IVR and card workflows.
- [Sydney deployment notes](../docs/DEPLOYMENT.md) record the cloud inventory and validation results.
