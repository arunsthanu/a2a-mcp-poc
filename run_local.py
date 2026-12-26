"""Runs everything on this machine without containers: python run_local.py [--demo]

Starts the stand-in token issuer and the four services. With --demo it plays the demo and stops."""
import os
import secrets
import subprocess
import sys
import time
import urllib.request

SERVICES = [("dev_issuer", 8080), ("fraud_agent", 8002), ("merchant_agent", 8003), ("core_banking", 8001),
            ("assistant", 8000)]


def main():
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
           "ASSISTANT_SECRET": secrets.token_urlsafe(24), "CORE_SECRET": secrets.token_urlsafe(24)}
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    running = []
    try:
        for name, port in SERVICES:
            running.append((name, port, subprocess.Popen(
                [sys.executable, "-m", "uvicorn", f"bank.{name}:app", "--host", "127.0.0.1", "--port", str(port),
                 "--log-level", "warning"], env=env)))
        for name, port, p in running:
            for _ in range(120):
                if p.poll() is not None:
                    sys.exit(f"{name} stopped. Is port {port} already in use?")
                try:
                    opener.open(f"http://127.0.0.1:{port}/healthz", timeout=1)
                    break
                except OSError:
                    time.sleep(0.5)
            else:
                sys.exit(f"{name} did not start")
        if "--demo" in sys.argv:
            return subprocess.call([sys.executable, "demo.py", "all"], env=env)
        print("Ready. Open http://127.0.0.1:8000 and press Ctrl+C here to stop.", flush=True)
        while all(p.poll() is None for _, _, p in running):
            time.sleep(1)
        return 1
    except KeyboardInterrupt:
        return 0
    finally:
        for _, _, p in running:
            p.terminate()
        for _, _, p in running:
            p.wait()


if __name__ == "__main__":
    sys.exit(main())
