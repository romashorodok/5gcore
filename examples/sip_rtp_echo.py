#!/usr/bin/env python3
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pyvnet import VirtualRouter

UE_A_SIP = ("10.46.0.10", 5060)
UE_A_RTP = ("10.46.0.10", 40000)
PCSCF = ("10.33.0.120", 5060)
ICSCF = ("10.33.0.121", 5060)
SCSCF = ("10.33.0.122", 6060)
UE_B_SIP = ("10.46.0.20", 5060)
UE_B_RTP = ("10.46.0.20", 40000)


def invite() -> bytes:
    return (
        "INVITE sip:ue-b@ims.test SIP/2.0\r\n"
        "Call-ID: echo-001@ims.test\r\n"
        "From: <sip:ue-a@ims.test>\r\n"
        "To: <sip:ue-b@ims.test>\r\n"
        "CSeq: 1 INVITE\r\n"
        "Content-Type: application/sdp\r\n"
        "\r\n"
        "v=0\r\n"
        f"c=IN IP4 {UE_A_RTP[0]}\r\n"
        f"m=audio {UE_A_RTP[1]} RTP/AVP 0\r\n"
    ).encode()


def ok() -> bytes:
    return (
        "SIP/2.0 200 OK\r\n"
        "Call-ID: echo-001@ims.test\r\n"
        "From: <sip:ue-a@ims.test>\r\n"
        "To: <sip:ue-b@ims.test>\r\n"
        "CSeq: 1 INVITE\r\n"
        "Content-Type: application/sdp\r\n"
        "\r\n"
        "v=0\r\n"
        f"c=IN IP4 {UE_B_RTP[0]}\r\n"
        f"m=audio {UE_B_RTP[1]} RTP/AVP 0\r\n"
    ).encode()


async def proxy(sock, forward_invite_to, forward_ok_to):
    for _ in range(2):
        data, _ = await sock.recvfrom()
        if data.startswith(b"INVITE"):
            await sock.sendto(data, forward_invite_to)
        else:
            await sock.sendto(data, forward_ok_to)


async def ue_b_sip(sock):
    data, _ = await sock.recvfrom()
    if not data.startswith(b"INVITE"):
        raise RuntimeError("UE-B expected INVITE")
    await sock.sendto(ok(), SCSCF)


async def rtp_echo(sock, count: int):
    for _ in range(count):
        data, addr = await sock.recvfrom()
        await sock.sendto(b"echo:" + data, addr)


async def main() -> None:
    captures = Path("captures")
    captures.mkdir(exist_ok=True)

    router = VirtualRouter("sip-rtp-echo")
    router.capture_text(captures / "sip-rtp-echo.log")
    router.capture_pcap(captures / "sip-rtp-echo.pcap")

    ue_a = router.create_net("ue-a", ip=UE_A_SIP[0])
    pcscf = router.create_net("pcscf", ip=PCSCF[0])
    icscf = router.create_net("icscf", ip=ICSCF[0])
    scscf = router.create_net("scscf", ip=SCSCF[0])
    ue_b = router.create_net("ue-b", ip=UE_B_SIP[0])

    ue_a_sip = await ue_a.listen_udp(*UE_A_SIP)
    ue_a_rtp = await ue_a.listen_udp(*UE_A_RTP)
    pcscf_sip = await pcscf.listen_udp(*PCSCF)
    icscf_sip = await icscf.listen_udp(*ICSCF)
    scscf_sip = await scscf.listen_udp(*SCSCF)
    ue_b_sip_sock = await ue_b.listen_udp(*UE_B_SIP)
    ue_b_rtp = await ue_b.listen_udp(*UE_B_RTP)

    tasks = [
        asyncio.create_task(proxy(pcscf_sip, ICSCF, UE_A_SIP)),
        asyncio.create_task(proxy(icscf_sip, SCSCF, PCSCF)),
        asyncio.create_task(proxy(scscf_sip, UE_B_SIP, ICSCF)),
        asyncio.create_task(ue_b_sip(ue_b_sip_sock)),
        asyncio.create_task(rtp_echo(ue_b_rtp, count=3)),
    ]

    await ue_a_sip.sendto(invite(), PCSCF)
    response, _ = await asyncio.wait_for(ue_a_sip.recvfrom(), timeout=2)
    if not response.startswith(b"SIP/2.0 200 OK"):
        raise RuntimeError("UE-A did not receive SIP 200 OK")

    for index in range(3):
        payload = f"rtp-frame-{index}".encode()
        await ue_a_rtp.sendto(payload, UE_B_RTP)
        echoed, addr = await asyncio.wait_for(ue_a_rtp.recvfrom(), timeout=2)
        print(f"RTP {UE_A_RTP[0]}:{UE_A_RTP[1]} -> {addr[0]}:{addr[1]} {echoed.decode()}")

    await asyncio.gather(*tasks)

    print("SIP and RTP echo completed")
    print(f"Wrote {captures / 'sip-rtp-echo.log'}")
    print(f"Wrote {captures / 'sip-rtp-echo.pcap'}")
    await router.aclose()


if __name__ == "__main__":
    asyncio.run(main())
