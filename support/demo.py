"""Start the loopback-only representative panel and its fictional MCP target."""
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

import uvicorn


def main():
    if not Path("web/dist/index.html").is_file():
        raise SystemExit("Build the panel first: cd web && npm ci && npm run build")
    os.environ["SUPPORT_MODE"] = "demo"
    os.environ.pop("GATEWAY_URL", None)
    os.environ.pop("MOCK_JOBS_TABLE", None)
    os.environ["MCP_HOST"] = "127.0.0.1"
    port = int(os.getenv("MCP_PORT", "8100"))
    base = f"http://127.0.0.1:{port}"
    os.environ["LOCAL_MCP_URL"] = base + "/mcp"
    opener = build_opener(ProxyHandler({}))
    with subprocess.Popen([sys.executable, "-m", "workflows.server"]) as worker:
        try:
            for _ in range(100):
                if worker.poll() is not None:
                    raise SystemExit("The mock MCP server could not start")
                try:
                    with opener.open(base + "/ping", timeout=.3):
                        break
                except OSError:
                    time.sleep(.1)
            else:
                raise SystemExit("Timed out waiting for the mock MCP server")
            uvicorn.run("support.app:create_app", factory=True, host="127.0.0.1", port=int(os.getenv("SUPPORT_PORT", "8000")))
        finally:
            if worker.poll() is None:
                worker.terminate()


if __name__ == "__main__":
    main()
