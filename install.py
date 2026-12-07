#!/usr/bin/env python3

import os
import sys
import shutil
import subprocess
import secrets
import json
import socket
import ipaddress
from pathlib import Path

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
VENV_DIR = BASE_DIR / ".venv"
TOKEN_FILE = BASE_DIR / "mcp.token"
REQUIREMENTS = BASE_DIR / "requirements.txt"
SERVER_FILE = BASE_DIR / "kali_mcp_server.py"
CONFIG_FILE = BASE_DIR / "config.json"
MCP_PORT = 8000


def banner():
    print("=" * 60)
    print("SyberOffense ARTEX Kali MCP Installer")
    print(f"Version: {VERSION}")
    print("BUILD - DEPLOY - PRACTICE - BREAK - REPEAT")
    print("=" * 60)


def check_prerequisites():
    print("\n[1/6] Checking prerequisites...")

    if os.geteuid() == 0:
        sys.exit("[FAIL] Run this installer as a standard user.")

    if sys.version_info < (3, 11):
        sys.exit("[FAIL] Python 3.11 or newer required.")

    print("[PASS] Python version:", sys.version.split()[0])

    for command in ("docker", "sudo"):
        if not shutil.which(command):
            sys.exit(f"[FAIL] Missing dependency: {command}")
        print(f"[PASS] {command} available")

    for file in (REQUIREMENTS, SERVER_FILE):
        if not file.is_file():
            sys.exit(f"[FAIL] Missing file: {file.name}")
        print(f"[PASS] {file.name} found")

    print("[PASS] Prerequisite checks completed.")


def check_docker():
    print("\n[2/6] Checking Docker and ARTEX...")

    subprocess.run(
        ["sudo", "docker", "info"],
        stdout=subprocess.DEVNULL,
        check=True
    )
    print("[PASS] Docker Engine operational")

    subprocess.run(
        ["docker", "compose", "version"],
        check=True
    )
    print("[PASS] Docker Compose available")

    result = subprocess.check_output(
        ["sudo", "docker", "ps",
         "--filter", "label=com.docker.compose.service=artex",
         "--format", "{{.Names}}"],
        text=True
    ).strip().splitlines()

    if len(result) != 1:
        sys.exit("[FAIL] Expected exactly one running ARTEX container.")

    container = result[0]
    print("[PASS] ARTEX container:", container)

    return container


def _get_ipam_gateway(network_ref):
    result = subprocess.check_output(
        ["sudo", "docker", "network", "inspect", network_ref],
        text=True
    )
    net_details = json.loads(result)
    if not net_details:
        return None

    ipam_configs = net_details[0].get("IPAM", {}).get("Config") or []
    for cfg in ipam_configs:
        candidate = cfg.get("Gateway", "").strip()
        if not candidate:
            continue
        try:
            ip = ipaddress.ip_address(candidate)
            if isinstance(ip, ipaddress.IPv4Address):
                return str(ip)
        except ValueError:
            continue

    return None


def detect_gateway(container):
    print("\n[3/6] Detecting Docker network gateway...")

    result = subprocess.check_output(
        ["sudo", "docker", "inspect", container],
        text=True
    )

    details = json.loads(result)[0]
    networks = details["NetworkSettings"]["Networks"]

    health = details["State"].get("Health", {}).get(
        "Status", "unknown"
    )

    if health != "healthy":
        sys.exit(f"[FAIL] ARTEX health status: {health}")

    print("[PASS] ARTEX container healthy")

    if len(networks) != 1:
        sys.exit("[FAIL] Expected one ARTEX network.")

    name, network = next(iter(networks.items()))
    gateway = (network.get("Gateway") or "").strip()

    if not gateway:
        network_ref = (network.get("NetworkID") or name).strip()
        gateway = _get_ipam_gateway(network_ref)

    if not gateway:
        sys.exit("[FAIL] Docker gateway not found.")

    try:
        ipaddress.IPv4Address(gateway)
    except ValueError:
        sys.exit(f"[FAIL] Invalid Docker gateway IP: {gateway}")

    print("[PASS] Docker network:", name)
    print("[PASS] Docker gateway:", gateway)

    return gateway


def setup_environment():
    print("\n[4/6] Configuring Python environment...")

    python = VENV_DIR / "bin" / "python"

    if not python.is_file():
        subprocess.run(
            [sys.executable, "-m", "venv", str(VENV_DIR)],
            check=True
        )
        print("[PASS] Virtual environment created")
    else:
        print("[PASS] Existing virtual environment detected")

    subprocess.run(
        [str(python), "-m", "pip", "install",
         "-r", str(REQUIREMENTS)],
        check=True
    )

    subprocess.run(
        [str(python), "-m", "pip", "check"],
        check=True
    )

    print("[PASS] Python dependencies validated")

    return python


def setup_token():
    print("\n[5/6] Configuring authentication...")

    if TOKEN_FILE.is_symlink():
        sys.exit("[FAIL] Token file cannot be a symbolic link.")

    if TOKEN_FILE.exists():
        TOKEN_FILE.chmod(0o600)

        if len(TOKEN_FILE.read_text().strip()) < 32:
            sys.exit("[FAIL] Existing token is invalid.")

        print("[PASS] Existing authentication token retained")

    else:
        fd = os.open(
            TOKEN_FILE,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o600
        )

        with os.fdopen(fd, "w") as file:
            file.write(secrets.token_urlsafe(32))

        print("[PASS] Secure authentication token generated")

    print("[PASS] Token permissions restricted to 0600")


def _write_secure_file(path, content, mode):
    if path.is_symlink():
        sys.exit(f"[FAIL] Target file cannot be a symbolic link: {path.name}")

    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW

    fd = os.open(path, flags, mode)
    with os.fdopen(fd, "w") as file:
        file.write(content)
    path.chmod(mode)


def configure_server(gateway, container):
    print("\n[6/6] Configuring MCP server...")

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((gateway, MCP_PORT))
        except OSError as error:
            sys.exit(f"[FAIL] Cannot bind MCP endpoint: {error}")

    print(f"[PASS] Port {MCP_PORT} available")

    config = {
        "version": VERSION,
        "container": container,
        "host": gateway,
        "port": MCP_PORT,
        "endpoint": f"http://{gateway}:{MCP_PORT}/mcp"
    }

    _write_secure_file(CONFIG_FILE, json.dumps(config, indent=4), 0o600)

    print("[PASS] Configuration file created")
    print("[PASS] MCP endpoint:", config["endpoint"])


def deploy_service(python, gateway):
    print("\nDeploying systemd service...")

    service_dir = Path.home() / ".config/systemd/user"
    service_dir.mkdir(parents=True, exist_ok=True)

    service_file = service_dir / "syberoffense-mcp.service"

    content = f"""[Unit]
Description=SyberOffense ARTEX Kali MCP Server

[Service]
Type=simple
WorkingDirectory={BASE_DIR}
ExecStart="{python}" "{SERVER_FILE}" --host {gateway} --port {MCP_PORT}
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
UMask=0077

[Install]
WantedBy=default.target
"""

    _write_secure_file(service_file, content, 0o644)

    subprocess.run(
        ["systemctl", "--user", "daemon-reload"],
        check=True
    )

    subprocess.run(
        ["systemctl", "--user", "enable", "--now",
         "syberoffense-mcp.service"],
        check=True
    )

    print("[PASS] Systemd service deployed")
    print("[PASS] MCP server start requested")


def stop_existing_service():
    print("\nChecking existing MCP service...")

    unit = "syberoffense-mcp.service"
    service_file = Path.home() / ".config/systemd/user" / unit

    result = subprocess.run(
        ["systemctl", "--user", "show", unit,
         "-p", "FragmentPath",
         "-p", "WorkingDirectory",
         "-p", "ExecStart",
         "-p", "DropInPaths",
         "-p", "LoadState",
         "-p", "NeedDaemonReload"],
        capture_output=True,
        text=True,
        check=True
    )

    properties = dict(
        line.split("=", 1)
        for line in result.stdout.splitlines()
        if "=" in line
    )

    if service_file.is_symlink():
        sys.exit("[FAIL] Symbolic service file rejected")

    if not service_file.exists():
        if properties.get("LoadState") != "not-found":
            sys.exit("[FAIL] Unexpected existing service")
        print("[PASS] No existing service detected")
        return

    if properties.get("FragmentPath") != str(service_file):
        sys.exit("[FAIL] Service path mismatch")

    if properties.get("WorkingDirectory") != str(BASE_DIR):
        sys.exit("[FAIL] Working directory mismatch")

    if properties.get("DropInPaths"):
        sys.exit("[FAIL] Service overrides detected")

    if properties.get("NeedDaemonReload") != "no":
        sys.exit("[FAIL] Systemd configuration requires reload")

    executable = str(VENV_DIR / "bin/python")
    command = properties.get("ExecStart", "")

    if (
        f"path={executable} ;" not in command
        or f"argv[]={executable} {SERVER_FILE} --host " not in command
        or f"--port {MCP_PORT} ;" not in command
    ):
        sys.exit("[FAIL] Service executable mismatch")

    passed_message = "[PASS] Service ownership verified"
    print(passed_message)

    subprocess.run(
        ["systemctl", "--user", "stop", unit],
        check=True
    )

    print("[PASS] Existing MCP service stopped safely")


def main():
    banner()
    print("Installation directory:", BASE_DIR)
    check_prerequisites()
    container = check_docker()
    gateway = detect_gateway(container)
    python = setup_environment()
    setup_token()
    stop_existing_service()
    configure_server(gateway, container)
    deploy_service(python, gateway)


if __name__ == "__main__":
    main()
