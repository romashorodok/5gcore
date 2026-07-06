#!/usr/bin/env python3
from __future__ import annotations

import argparse
import asyncio
import ipaddress
import os
import signal
import socket
import subprocess
import sys
import struct
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyvnet import IPv4PacketCapture, TunIPv4Bridge
from pyvnet.l3 import ethernet_ipv4_frame, parse_ipv4_event, pcap_global_header, pcap_record_header

CORE_CIDR = "10.33.0.0/24"
RAN_CIDR = "10.34.0.0/24"
UE_INTERNET_CIDR = "10.45.0.0/16"
UE_IMS_CIDR = "10.46.0.0/16"
SERVICE_CIDRS = (CORE_CIDR, RAN_CIDR, UE_INTERNET_CIDR, UE_IMS_CIDR)
PCAP_LINKTYPE_ETHERNET = 1
ETH_P_ALL = 0x0003
ETH_P_IP = 0x0800


def run_ip(*args: str) -> None:
    subprocess.run(["ip", *args], check=True)


def require_linux_tun() -> None:
    if sys.platform != "linux" or not Path("/dev/net/tun").exists():
        raise SystemExit(
            "pyvnet core bridge needs Linux /dev/net/tun.\n"
            "On macOS with Podman, run it inside the Podman VM:\n"
            "  make pyvnet-core-bridge-vm\n"
            "or:\n"
            "  podman machine ssh podman-machine-default 'cd /Users/user/proj/5gcore && python3 examples/core_ims_pyvnet_bridge.py --configure'\n"
        )
    if os.geteuid() != 0:
        print("Warning: opening/configuring TUN may require root or CAP_NET_ADMIN.", flush=True)


def require_linux_raw_socket() -> None:
    if sys.platform != "linux":
        raise SystemExit(
            "pyvnet Docker scanner needs Linux raw sockets.\n"
            "On macOS with Podman, run it inside the Podman VM:\n"
            "  make pyvnet-core-bridge-vm\n"
        )


def print_route_help(device: str) -> None:
    print("Route 5G/IMS traffic into pyvnet with commands like:", flush=True)
    print(f"  ip link set dev {device} up", flush=True)
    print(f"  ip addr add 169.254.70.1/32 dev {device}", flush=True)
    for cidr in SERVICE_CIDRS:
        print(f"  ip route replace {cidr} dev {device}", flush=True)
    print("", flush=True)
    print("Run this bridge in the Linux network namespace that owns those routes.", flush=True)
    print("For Podman on macOS, that is inside the Podman machine, not macOS itself.", flush=True)


def allowed_packet(packet: bytes, networks: list[ipaddress.IPv4Network]) -> bool:
    event = parse_ipv4_event(packet, kind="scanned")
    try:
        src = ipaddress.ip_address(event.src)
        dst = ipaddress.ip_address(event.dst)
    except ValueError:
        return False
    return any(src in network or dst in network for network in networks)


def run_worker(interface: str, cidrs: list[str]) -> None:
    require_linux_raw_socket()
    networks = [ipaddress.ip_network(cidr) for cidr in cidrs]
    sock = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(ETH_P_ALL))
    sock.bind((interface, 0))
    out = sys.stdout.buffer
    out.write(pcap_global_header())
    out.flush()
    while True:
        frame = sock.recv(65535)
        if len(frame) < 34:
            continue
        ethertype = struct.unpack("!H", frame[12:14])[0]
        if ethertype != ETH_P_IP:
            continue
        packet = frame[14:]
        if not allowed_packet(packet, networks):
            continue
        pcap_frame = ethernet_ipv4_frame(packet)
        out.write(pcap_record_header(time.time(), len(pcap_frame)))
        out.write(pcap_frame)
        out.flush()


async def run_text(*args: str) -> str:
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"{' '.join(args)} failed: {detail}")
    return stdout.decode("utf-8", errors="replace")


async def discover_compose_containers(project: str) -> list[tuple[str, str, str]]:
    ids = await run_text(
        "podman",
        "ps",
        "--filter",
        f"label=com.docker.compose.project={project}",
        "--format",
        "{{.ID}}",
    )
    containers = []
    for container_id in sorted(line.strip() for line in ids.splitlines() if line.strip()):
        name = (await run_text("podman", "inspect", "--format", "{{.Name}}", container_id)).strip().lstrip("/")
        service = (
            await run_text(
                "podman",
                "inspect",
                "--format",
                '{{ index .Config.Labels "com.docker.compose.service" }}',
                container_id,
            )
        ).strip()
        pid = (await run_text("podman", "inspect", "--format", "{{.State.Pid}}", container_id)).strip()
        if pid and pid != "0":
            containers.append((service, name, pid))
    return containers


class PcapStreamMux:
    def __init__(self, pcap_path: str, pipe_path: str, log_path: str) -> None:
        self.capture = IPv4PacketCapture()
        self.capture.open_text(log_path)
        self.capture.open_pcap(pcap_path)
        self.capture.open_pcap_pipe(pipe_path)

    async def add_stream(self, label: str, stream: asyncio.StreamReader) -> int:
        header = await stream.readexactly(24)
        if len(header) != 24:
            raise EOFError(f"{label} did not produce a pcap header")
        count = 0
        while True:
            record_header = await stream.read(16)
            if not record_header:
                return count
            if len(record_header) < 16:
                raise EOFError(f"{label} ended in the middle of a pcap record")
            _, _, included_length, _ = struct.unpack("<IIII", record_header)
            frame = await stream.readexactly(included_length)
            if len(frame) >= 34 and frame[12:14] == b"\x08\x00":
                self.capture.record_packet(frame[14:], kind=f"scanned:{label}")
                count += 1

    def close(self) -> None:
        self.capture.close()


async def run_docker_scan(args) -> None:
    require_linux_raw_socket()
    captures = ROOT / "captures"
    captures.mkdir(exist_ok=True)
    containers = await discover_compose_containers(args.project)
    if not containers:
        raise RuntimeError(f"no running containers found for Compose project {args.project!r}")

    mux = PcapStreamMux(args.pcap, args.pipe, args.log)
    processes = []
    try:
        print(f"pyvnet Docker scanner PCAP: {args.pcap}", flush=True)
        print(f"pyvnet Docker scanner log: {args.log}", flush=True)
        print(f"pyvnet Docker scanner live pipe: {args.pipe}", flush=True)
        print("Run in another terminal: make pyvnet-core-wireshark", flush=True)
        for service, name, pid in containers:
            command = [
                "sudo",
                "nsenter",
                "-n",
                "-t",
                pid,
                "python3",
                str(Path(__file__).resolve()),
                "--worker",
                "--interface",
                args.interface,
            ]
            for cidr in args.cidr:
                command.extend(["--cidr", cidr])
            process = await asyncio.create_subprocess_exec(
                *command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            processes.append((service, name, process))
            print(f"pyvnet scan {service} ({name}) pid={pid} iface={args.interface}", flush=True)

        tasks = [
            asyncio.create_task(mux.add_stream(service, process.stdout))
            for service, _, process in processes
            if process.stdout is not None
        ]
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stop.set)
        await stop.wait()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        for _, _, process in processes:
            if process.returncode is None:
                process.terminate()
        if processes:
            await asyncio.gather(*(process.wait() for _, _, process in processes), return_exceptions=True)
        mux.close()


async def run_tun_bridge(args) -> None:
    require_linux_tun()
    captures = ROOT / "captures"
    captures.mkdir(exist_ok=True)

    capture = IPv4PacketCapture()
    capture.open_text(args.log)
    capture.open_pcap(args.pcap)
    capture.open_pcap_pipe(args.pipe)

    bridge = TunIPv4Bridge(name=args.dev, capture=capture, forward=args.forward, allow_cidrs=args.cidr)
    device = bridge.open()

    if args.configure:
        if not args.forward:
            raise SystemExit("--configure requires --forward; otherwise routed traffic is blackholed")
        run_ip("link", "set", "dev", device, "up")
        run_ip("addr", "replace", "169.254.70.1/32", "dev", device)
        for cidr in args.cidr:
            run_ip("route", "replace", cidr, "dev", device)
    else:
        print_route_help(device)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    task = asyncio.create_task(bridge.run(), name="pyvnet-core-ims-l3-bridge")
    print(f"pyvnet L3 bridge device: {device}", flush=True)
    print(f"pyvnet core/IMS packet log: {args.log}", flush=True)
    print(f"pyvnet core/IMS PCAP: {args.pcap}", flush=True)
    print(f"pyvnet core/IMS live pipe: {args.pipe}", flush=True)
    print("Run in another terminal: make pyvnet-core-wireshark", flush=True)

    await stop.wait()
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    bridge.close()


async def main() -> None:
    parser = argparse.ArgumentParser(description="pyvnet L3 bridge for Open5GS and IMS service traffic.")
    parser.add_argument("--mode", choices=("scan", "tun"), default="scan")
    parser.add_argument("--project", default=os.environ.get("COMPOSE_PROJECT_NAME", "5gcore"))
    parser.add_argument("--interface", default="eth0")
    parser.add_argument("--cidr", action="append", default=list(SERVICE_CIDRS))
    parser.add_argument("--dev", default="pyvnet0")
    parser.add_argument("--configure", action="store_true", help="configure the local Linux routes for the lab CIDRs")
    parser.add_argument("--forward", action="store_true", help="write captured packets back to the TUN device")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--pipe", default=str(ROOT / "pyvnet-core-live.pcap"))
    parser.add_argument("--pcap", default=str(ROOT / "captures" / "core-ims-pyvnet.pcap"))
    parser.add_argument("--log", default=str(ROOT / "captures" / "core-ims-pyvnet.log"))
    args = parser.parse_args()
    if args.worker:
        run_worker(args.interface, args.cidr)
        return
    if args.mode == "tun":
        await run_tun_bridge(args)
    else:
        await run_docker_scan(args)


if __name__ == "__main__":
    asyncio.run(main())
