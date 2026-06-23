#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyvnet import VirtualRouter

UE_A_SIP = ("10.46.0.10", 5060)
UE_A_RTP = ("10.46.0.10", 40000)
PCSCF = ("10.33.0.120", 5060)
ICSCF = ("10.33.0.121", 5060)
SCSCF = ("10.33.0.122", 6060)
UE_B_SIP = ("10.46.0.20", 5060)
UE_B_RTP = ("10.46.0.20", 40000)

HOST_SIP = ("127.0.0.1", 0)
HOST_RTP = ("127.0.0.1", 0)
runtime_host_sip = HOST_SIP
runtime_host_rtp = HOST_RTP
STATE_DIR = ROOT / "pyvnet-bridge"


def first_line(data: bytes) -> str:
    return data.splitlines()[0].decode("utf-8", errors="replace") if data else ""


def write_port_file(host_sip: tuple[str, int], host_rtp: tuple[str, int]) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "ports.env").write_text(
        "\n".join(
            [
                f"PYVNET_SIP_HOST={host_sip[0]}",
                f"PYVNET_SIP_PORT={host_sip[1]}",
                f"PYVNET_RTP_HOST={host_rtp[0]}",
                f"PYVNET_RTP_PORT={host_rtp[1]}",
                "",
            ]
        ),
        encoding="utf-8",
    )


def headers(data: bytes) -> dict[str, list[str]]:
    head = data.split(b"\r\n\r\n", 1)[0].decode("utf-8", errors="replace")
    result: dict[str, list[str]] = {}
    for line in head.splitlines()[1:]:
        if ":" not in line:
            continue
        name, value = line.split(":", 1)
        result.setdefault(name.strip().lower(), []).append(value.strip())
    return result


def header_values(parsed: dict[str, list[str]], name: str) -> list[str]:
    return parsed.get(name.lower(), [])


def one_header(parsed: dict[str, list[str]], name: str, default: str = "") -> str:
    values = header_values(parsed, name)
    return values[0] if values else default


def response(data: bytes, code: int, reason: str, *, body: str = "", contact: str | None = None) -> bytes:
    parsed = headers(data)
    lines: list[str] = [f"SIP/2.0 {code} {reason}"]
    for via in header_values(parsed, "via"):
        lines.append(f"Via: {via}")
    lines.append(f"From: {one_header(parsed, 'from')}")
    to_value = one_header(parsed, "to")
    if "tag=" not in to_value:
        to_value = f"{to_value};tag=pyvnet-ue-b"
    lines.append(f"To: {to_value}")
    lines.append(f"Call-ID: {one_header(parsed, 'call-id')}")
    lines.append(f"CSeq: {one_header(parsed, 'cseq')}")
    if contact:
        lines.append(f"Contact: {contact}")
    if body:
        lines.append("Content-Type: application/sdp")
    lines.append(f"Content-Length: {len(body.encode())}")
    return ("\r\n".join(lines) + "\r\n\r\n" + body).encode()


def trying(data: bytes) -> bytes:
    return response(data, 100, "Trying")


def register_ok(data: bytes) -> bytes:
    return response(data, 200, "OK", contact="<sip:999700000000001@10.46.0.10:5060;transport=udp>")


def invite_ok(data: bytes) -> bytes:
    sdp = (
        "v=0\r\n"
        f"o=pyvnet 1 1 IN IP4 {UE_B_RTP[0]}\r\n"
        "s=pyvnet-rtp-echo\r\n"
        f"c=IN IP4 {UE_B_RTP[0]}\r\n"
        "t=0 0\r\n"
        f"m=audio {UE_B_RTP[1]} RTP/AVP 0 8\r\n"
        "a=rtpmap:0 PCMU/8000\r\n"
        "a=rtpmap:8 PCMA/8000\r\n"
        "a=sendrecv\r\n"
    )
    return response(data, 200, "OK", body=sdp, contact="<sip:999700000000002@10.46.0.20:5060;transport=udp>")


def rewrite_virtual_sdp_for_baresip(data: bytes) -> bytes:
    if b"\r\n\r\n" not in data or not data.startswith(b"SIP/2.0"):
        return data
    head, body = data.split(b"\r\n\r\n", 1)
    if b"application/sdp" not in head.lower():
        return data
    text = body.decode("utf-8", errors="replace")
    text = text.replace(f"o=pyvnet 1 1 IN IP4 {UE_B_RTP[0]}\r\n", f"o=pyvnet 1 1 IN IP4 {runtime_host_rtp[0]}\r\n")
    text = text.replace(f"c=IN IP4 {UE_B_RTP[0]}\r\n", f"c=IN IP4 {runtime_host_rtp[0]}\r\n")
    text = text.replace(f"m=audio {UE_B_RTP[1]} RTP/AVP", f"m=audio {runtime_host_rtp[1]} RTP/AVP")
    rewritten_body = text.encode("utf-8")
    lines = []
    for line in head.decode("utf-8", errors="replace").split("\r\n"):
        if line.lower().startswith("content-length:"):
            lines.append(f"Content-Length: {len(rewritten_body)}")
        else:
            lines.append(line)
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + rewritten_body


async def pcscf(sock) -> None:
    while True:
        data, addr = await sock.recvfrom()
        line = first_line(data)
        print(f"SIP {addr[0]}:{addr[1]} -> {PCSCF[0]}:{PCSCF[1]} {line}", flush=True)
        if line.startswith("SIP/2.0"):
            await sock.sendto(data, UE_A_SIP)
        elif line.startswith("REGISTER"):
            await sock.sendto(register_ok(data), addr)
        elif line.startswith("INVITE"):
            await sock.sendto(trying(data), addr)
            await sock.sendto(data, ICSCF)
        elif line.startswith("ACK") or line.startswith("BYE") or line.startswith("CANCEL"):
            await sock.sendto(data, ICSCF)


async def proxy(name: str, sock, forward_invite_to, forward_response_to) -> None:
    while True:
        data, addr = await sock.recvfrom()
        line = first_line(data)
        print(f"SIP {addr[0]}:{addr[1]} -> {name} {line}", flush=True)
        if line.startswith("SIP/2.0"):
            await sock.sendto(data, forward_response_to)
        else:
            await sock.sendto(data, forward_invite_to)


async def ue_b_sip(sock) -> None:
    while True:
        data, addr = await sock.recvfrom()
        line = first_line(data)
        print(f"SIP {addr[0]}:{addr[1]} -> {UE_B_SIP[0]}:{UE_B_SIP[1]} {line}", flush=True)
        if line.startswith("INVITE"):
            await sock.sendto(invite_ok(data), addr)
        elif line.startswith("CANCEL"):
            await sock.sendto(response(data, 200, "OK"), addr)
        elif line.startswith("BYE"):
            await sock.sendto(response(data, 200, "OK"), addr)


async def ue_b_rtp_echo(sock) -> None:
    count = 0
    while True:
        data, addr = await sock.recvfrom()
        count += 1
        if count == 1 or count % 50 == 0:
            print(f"RTP echo packet {count}: {addr[0]}:{addr[1]} -> {UE_B_RTP[0]}:{UE_B_RTP[1]}", flush=True)
        await sock.sendto(data, addr)


async def main() -> None:
    captures = ROOT / "captures"
    captures.mkdir(exist_ok=True)

    router = VirtualRouter("baresip-pyvnet")
    router.capture_text(captures / "baresip-pyvnet.log")
    router.capture_pcap(captures / "baresip-pyvnet.pcap")
    router.capture_pcap_pipe(ROOT / "pyvnet-live.pcap")

    router.create_net("ue-a", ip=UE_A_SIP[0])
    pcscf_net = router.create_net("pcscf", ip=PCSCF[0])
    icscf_net = router.create_net("icscf", ip=ICSCF[0])
    scscf_net = router.create_net("scscf", ip=SCSCF[0])
    ue_b_net = router.create_net("ue-b", ip=UE_B_SIP[0])

    pcscf_sock = await pcscf_net.listen_udp(*PCSCF)
    icscf_sock = await icscf_net.listen_udp(*ICSCF)
    scscf_sock = await scscf_net.listen_udp(*SCSCF)
    ue_b_sip_sock = await ue_b_net.listen_udp(*UE_B_SIP)
    ue_b_rtp_sock = await ue_b_net.listen_udp(*UE_B_RTP)

    sip_bridge = await router.bridge_udp(
        virtual_addr=UE_A_SIP,
        host_listen_addr=HOST_SIP,
        virtual_peer_addr=PCSCF,
        transform_to_host=rewrite_virtual_sdp_for_baresip,
    )
    rtp_bridge = await router.bridge_udp(
        virtual_addr=UE_A_RTP,
        host_listen_addr=HOST_RTP,
        virtual_peer_addr=UE_B_RTP,
    )
    global runtime_host_sip, runtime_host_rtp
    runtime_host_sip = sip_bridge.host_sockname()
    runtime_host_rtp = rtp_bridge.host_sockname()
    write_port_file(runtime_host_sip, runtime_host_rtp)

    tasks = [
        asyncio.create_task(pcscf(pcscf_sock)),
        asyncio.create_task(proxy(f"{ICSCF[0]}:{ICSCF[1]}", icscf_sock, SCSCF, PCSCF)),
        asyncio.create_task(proxy(f"{SCSCF[0]}:{SCSCF[1]}", scscf_sock, UE_B_SIP, ICSCF)),
        asyncio.create_task(ue_b_sip(ue_b_sip_sock)),
        asyncio.create_task(ue_b_rtp_echo(ue_b_rtp_sock)),
    ]

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    print(f"pyvnet SIP bridge listening on {runtime_host_sip[0]}:{runtime_host_sip[1]}", flush=True)
    print(f"pyvnet RTP bridge listening on {runtime_host_rtp[0]}:{runtime_host_rtp[1]}", flush=True)
    print("Wrote pyvnet-bridge/ports.env", flush=True)
    print("Live lo0 capture shows real localhost bridge packets only", flush=True)
    print("Virtual 10.46.x packet capture: captures/baresip-pyvnet.pcap", flush=True)
    print(f"Virtual live Wireshark pipe: {ROOT / 'pyvnet-live.pcap'}", flush=True)
    print("Run in another terminal: make pyvnet-call", flush=True)
    await stop.wait()

    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await router.aclose()


if __name__ == "__main__":
    asyncio.run(main())
