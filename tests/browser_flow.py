"""Browser + HTTP + MCP acceptance test. Run after building the React panel."""
from contextlib import closing
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from playwright.sync_api import expect, sync_playwright


def port():
    with closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def scenario(browser, verification, block):
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        api_port, mcp_port = port(), port()
        env = {**os.environ, "SUPPORT_PORT": str(api_port), "MCP_PORT": str(mcp_port),
               "SUPPORT_DB": str(root/"actions.db"), "MOCK_BANK_DB": str(root/"bank.db"),
               "MOCK_DELAY_SECONDS": "0.5", "MOCK_VERIFICATION_RESULT": verification, "MOCK_BLOCK_RESULT": block}
        url = f"http://127.0.0.1:{api_port}"
        with open(root/"log", "w") as log:
            proc = subprocess.Popen([sys.executable, "-m", "support.demo"], env=env, stdout=log, stderr=log)
            try:
                for _ in range(100):
                    try:
                        if httpx.get(url+"/api/config", trust_env=False).is_success:
                            break
                    except httpx.ConnectError:
                        time.sleep(.1)
                else:
                    raise RuntimeError((root/"log").read_text())
                page = browser.new_page()
                try:
                    page.goto(url)
                    verify = page.get_by_role("button", name="Authenticate", exact=True)
                    submit = page.get_by_role("button", name="Block Card", exact=True)
                    expect(verify).to_be_enabled()
                    expect(submit).to_be_disabled()
                    verify.click()
                    expect(page.get_by_role("status").first).to_have_text("Pending")
                    if verification == "failed":
                        expect(page.get_by_role("status").first).to_have_text("Failed")
                        expect(submit).to_be_disabled()
                        return
                    expect(page.get_by_role("status").first).to_have_text("Authenticated")
                    expect(submit).to_be_disabled()
                    page.get_by_role("checkbox").check()
                    submit.click()
                    expect(page.get_by_role("status").last).to_have_text("Pending")
                    page.reload()
                    expect(page.get_by_role("status").last).to_have_text(block.capitalize())
                    page.get_by_role("button", name="New training call").click()
                    expect(page.get_by_role("status").first).to_have_text("Not started")
                finally:
                    page.close()
            finally:
                # SIGINT lets uvicorn release its child process through the demo launcher's finally clause.
                import signal
                proc.send_signal(signal.SIGINT)
                proc.wait(timeout=15)


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_BINARY"), headless=True)
        try:
            for verify, block in [("authenticated", "confirmed"), ("authenticated", "failed"), ("failed", "pending")]:
                scenario(browser, verify, block)
                print(f"Passed browser flow: verification={verify}, block={block}")
        finally:
            browser.close()
