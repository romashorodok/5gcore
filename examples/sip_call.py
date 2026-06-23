#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pyvnet import VirtualRouter

UE_A = ("10.46.0.10", 5060)
PCSCF = ("10.33.0.120", 5060)
ICSCF = ("10.33.0.121", 5060)
SCSCF = ("10.33.0.122", 6060)
UE_B = ("10.46.0.20", 5060)


def sip_message(status_or_method: str, *, call_id: str = "call-001@ims.test") -> bytes:
    if status_or_method == "INVITE":
        start = "INVITE sip:ue-b@ims.test SIP/2.0"
    else:
        start = "SIP/2.0 200 OK"
    return (
        f"{start}\r\n"
        f"Call-ID: {call_id}\r\n"
        "From: <sip:ue-a@ims.test>\r\n"
        "To: <sip:ue-b@ims.test>\r\n"
        "CSeq: 1 INVITE\r\n"
        "Content-Length: 0\r\n"
        "\r\n"
    ).encode("utf-8")


async def proxy(name, sock, forward_invite_to, forward_ok_to):
    for _ in range(2):
        data, _ = await sock.recvfrom()
        first_line = data.splitlines()[0]
        if first_line.startswith(b"INVITE"):
            await sock.sendto(data, forward_invite_to)
        else:
            await sock.sendto(data, forward_ok_to)


async def ue_b(sock):
    data, _ = await sock.recvfrom()
    if not data.startswith(b"INVITE"):
        raise RuntimeError("UE-B expected INVITE")
    await sock.sendto(sip_message("200 OK"), SCSCF)


async def main() -> None:
    captures = Path("captures")
    captures.mkdir(exist_ok=True)

    router = VirtualRouter("sip-lab")
    router.capture_text(captures / "sip.log")
    router.capture_pcap(captures / "sip.pcap")

    ue_a_net = router.create_net("ue-a", ip=UE_A[0])
    pcscf_net = router.create_net("pcscf", ip=PCSCF[0])
    icscf_net = router.create_net("icscf", ip=ICSCF[0])
    scscf_net = router.create_net("scscf", ip=SCSCF[0])
    ue_b_net = router.create_net("ue-b", ip=UE_B[0])

    ue_a_sock = await ue_a_net.listen_udp(*UE_A)
    pcscf_sock = await pcscf_net.listen_udp(*PCSCF)
    icscf_sock = await icscf_net.listen_udp(*ICSCF)
    scscf_sock = await scscf_net.listen_udp(*SCSCF)
    ue_b_sock = await ue_b_net.listen_udp(*UE_B)

    tasks = [
        asyncio.create_task(proxy("pcscf", pcscf_sock, ICSCF, UE_A)),
        asyncio.create_task(proxy("icscf", icscf_sock, SCSCF, PCSCF)),
        asyncio.create_task(proxy("scscf", scscf_sock, UE_B, ICSCF)),
        asyncio.create_task(ue_b(ue_b_sock)),
    ]

    await ue_a_sock.sendto(sip_message("INVITE"), PCSCF)
    data, _ = await asyncio.wait_for(ue_a_sock.recvfrom(), timeout=2)
    if not data.startswith(b"SIP/2.0 200 OK"):
        raise RuntimeError("UE-A did not receive 200 OK")

    await asyncio.gather(*tasks)

    for event in router.events:
        if event.kind == "delivered":
            print(event.line())
    print("UE-A received 200 OK")
    print(f"Wrote {captures / 'sip.log'}")
    print(f"Wrote {captures / 'sip.pcap'}")

    await router.aclose()


if __name__ == "__main__":
    asyncio.run(main())
