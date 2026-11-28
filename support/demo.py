"""Start the loopback-only representative panel and its fictional MCP target."""
from errno import EADDRINUSE
import os
from pathlib import Path
from secrets import token_urlsafe
import socket
import subprocess
import sys
import time
from urllib.request import build_opener, ProxyHandler

import uvicorn


HOST = "127.0.0.1"
LAUNCH_HEADER = "X-Demo-Launch-Id"


def check_ports(*services):
    occupied = []
    for name, port in services:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind((HOST, port))
            except OSError as error:
                if error.errno != EADDRINUSE:
                    raise
                occupied.append(f"{name} ({port})")
    if occupied:
        raise SystemExit(
            f"Demo ports already in use: {', '.join(occupied)}. "
            "Use the running demo or choose free SUPPORT_PORT and MCP_PORT values."
        )


def run_api(port):
    uvicorn.run("support.app:create_app", factory=True, host=HOST, port=port)


def main():
    if not Path("web/dist/index.html").is_file():
        raise SystemExit("Build the panel first: cd web && npm ci && npm run build")
    os.environ["SUPPORT_MODE"] = "demo"
    api_port = int(os.getenv("SUPPORT_PORT", "8000"))
    if os.getenv("GATEWAY_URL"):
        check_ports(("rep desktop", api_port))
        run_api(api_port)
        return
    mcp_port = int(os.getenv("MCP_PORT", "8100"))
    if api_port == mcp_port:
        raise SystemExit("Choose different SUPPORT_PORT and MCP_PORT values.")
    check_ports(("rep desktop", api_port), ("mock MCP", mcp_port))
    os.environ.pop("MOCK_JOBS_TABLE", None)
    os.environ["MCP_HOST"] = HOST
    base = f"http://{HOST}:{mcp_port}"
    os.environ["LOCAL_MCP_URL"] = base + "/mcp"
    launch_id = token_urlsafe(18)
    worker_env = {**os.environ, "MCP_DEMO_LAUNCH_ID": launch_id}
    opener = build_opener(ProxyHandler({}))
    with subprocess.Popen([sys.executable, "-m", "workflows.server"], env=worker_env) as worker:
        try:
            for _ in range(100):
                if worker.poll() is not None:
                    raise SystemExit("The mock MCP server could not start")
                try:
                    with opener.open(base + "/ping", timeout=.3) as response:
                        if response.headers.get(LAUNCH_HEADER) != launch_id:
                            raise SystemExit(f"Another service answered on MCP port {mcp_port}.")
                except OSError:
                    time.sleep(.1)
                    continue
                if worker.poll() is not None:
                    raise SystemExit("The mock MCP server stopped during startup")
                break
            else:
                raise SystemExit("Timed out waiting for the mock MCP server")
            run_api(api_port)
        finally:
            if worker.poll() is None:
                worker.terminate()


if __name__ == "__main__":
    main()
