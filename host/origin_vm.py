# origin_vm.py -- host-side helper for the Origin MCP bridge.
# Usage (with the repo venv):  ./.venv/bin/python host/origin_vm.py {status|up|doctor|deploy}
import json
import os
import subprocess
import sys
import urllib.request

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRLCTL = "/Applications/Parallels Desktop.app/Contents/MacOS/prlctl"
VM_NAME = os.environ.get("ORIGIN_VM_NAME", "Windows 11")
VM_URL = os.environ.get("ORIGIN_VM_URL", "http://10.211.55.3:8765").rstrip("/")
TOKEN_FILE = os.path.join(REPO, ".api_token")
BOOTSTRAP = os.path.expanduser("~/Downloads/origin-mcp-bootstrap")


def token():
    if os.environ.get("ORIGIN_API_TOKEN"):
        return os.environ["ORIGIN_API_TOKEN"]
    try:
        return open(TOKEN_FILE).read().strip()
    except Exception:
        return ""


def prlctl(*args):
    return subprocess.run([PRLCTL, *args], capture_output=True, text=True).stdout


def health():
    req = urllib.request.Request(
        VM_URL + "/health", headers={"Authorization": "Bearer " + token()})
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read().decode())
    except Exception as e:
        return {"error": str(e)[:120]}


def vm_info():
    out = prlctl("list", "--all", "-i")
    running = "State: running" in out
    ip = "10.211.55.3"
    for line in out.splitlines():
        if "IP Addresses" in line:
            pass
    return {"vm_running": running, "vm_url": VM_URL}


def guest_exec(cmd):
    return subprocess.run([PRLCTL, "exec", VM_NAME, "cmd", "/c", cmd],
                          capture_output=True, text=True).stdout


def status():
    info = vm_info()
    info["health"] = health()
    return info


def up():
    info = vm_info()
    if not info["vm_running"]:
        print(prlctl("start", VM_NAME).strip())
    print(guest_exec(
        'ipconfig | findstr /i IPv4 & schtasks /run /tn OriginAPI'))
    print("health:", json.dumps(health()))


def deploy():
    subprocess.run(["cp", os.path.join(REPO, "guest/origin_api.py"),
                    os.path.join(BOOTSTRAP, "origin_api.py")], check=True)
    # kill old API first (it holds port 8765; new code would never bind)
    print(guest_exec(
        "taskkill /F /IM python.exe >nul 2>&1 & "
        "taskkill /F /IM pythonw.exe >nul 2>&1 & exit 0"))
    import time
    # give Windows time to release the script + port before overwriting
    time.sleep(4)
    print(guest_exec(
        'copy /y "\\\\Mac\\Home\\Downloads\\origin-mcp-bootstrap\\origin_api.py" '
        'C:\\OriginProbe\\origin_api.py & '
        'C:\\Tools\\Python312\\python.exe -m py_compile C:\\OriginProbe\\origin_api.py & '
        'schtasks /run /tn OriginAPI'))
    for _ in range(20):
        time.sleep(2)
        h = health()
        if "status" in h:
            break
    print("deployed; health:", json.dumps(health()))
    # verify the new code is actually serving (ops list contains project_inventory)
    body = json.dumps({"op": "__none__", "params": {}}).encode()
    req = urllib.request.Request(VM_URL + "/cmd", data=body,
                                 headers={"Authorization": "Bearer " + token(),
                                          "Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            d = json.loads(r.read().decode())
        print("inventory op available:", "project_inventory" in d.get("ops", []))
    except Exception as e:
        print("ops check failed:", str(e)[:100])


def doctor():
    import urllib.error
    report = {}
    report.update(vm_info())
    # net0 state
    out = prlctl("list", "-i")
    report["net0_disconnected"] = "state=disconnected" in out.split("net0")[1][:80] \
        if "net0" in out else None
    # tcp reachability
    import socket
    host = VM_URL.split("//")[1].split(":")[0]
    s = socket.socket()
    s.settimeout(4)
    try:
        s.connect((host, 8765))
        report["tcp_8765"] = True
    except Exception as e:
        report["tcp_8765"] = "fail: %s" % str(e)[:60]
    finally:
        s.close()
    report["health"] = health()
    # origin running in guest? (2018 = Origin95_64, 2021+/2026 = Origin64)
    report["guest_origin"] = guest_exec(
        "tasklist | findstr /i \"Origin64 Origin95\"") or "(not running)"
    for k, v in report.items():
        print("%-22s %s" % (k, v))
    return report


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "status":
        print(json.dumps(status(), indent=1, default=str))
    elif cmd == "up":
        up()
    elif cmd == "deploy":
        deploy()
    elif cmd == "doctor":
        doctor()
    else:
        print(__doc__)
