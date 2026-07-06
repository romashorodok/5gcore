#!/usr/bin/env python3
"""pyvnet bridge for host Baresip <-> Docker IMS/5G media.

Packet model
------------
The host process only sees localhost sockets.  pyvnet turns those sockets into
virtual packets and records the virtual packets to PCAP:

    host Baresip             pyvnet packet view                  Docker service
    127.0.0.1:SIP_PORT  ->   10.46.0.10:5081 -> 10.33.0.120:5060 -> 127.0.0.1:5060
    127.0.0.1:RTP_PORT  ->   10.46.0.10:30000 -> 10.33.0.124:RTP -> 127.0.0.1:(RTP + 6000)
    127.0.0.1:RTCP_PORT ->   10.46.0.10:30001 -> 10.33.0.124:RTCP -> 127.0.0.1:(RTCP + 6000)

The real localhost ports are written to pyvnet-docker-bridge/ports.env for the
host Baresip launcher.  The virtual 10.x packets are written to:

    captures/docker-ims-pyvnet.pcap
    pyvnet-docker-live.pcap

SIP/SDP rewrite examples
------------------------
Host offer before pyvnet:

    INVITE sip:999700000000002@ims.test SIP/2.0
    Contact: <sip:999700000000001@192.168.0.103:5081>
    c=IN IP4 192.168.0.103
    m=audio 30000 RTP/AVP 0 8 101

Host offer after pyvnet, as captured on the virtual network:

    10.46.0.10:5081 -> 10.33.0.120:5060
    Contact: <sip:999700000000001@192.168.0.103:5081>
    c=IN IP4 10.46.0.10
    m=audio 30000 RTP/AVP 0 8 101

IMS/rtpengine answer before pyvnet returns it to host:

    10.33.0.120:5060 -> 10.46.0.10:5081
    Contact: <sip:999700000000002@10.46.0.5:5062>
    c=IN IP4 10.33.0.124
    m=audio 49646 RTP/AVP 0 8 101
    a=rtcp:49647

IMS answer after pyvnet, as delivered to host Baresip:

    Contact: <sip:999700000000002@127.0.0.1:SIP_PORT>
    c=IN IP4 127.0.0.1
    m=audio RTP_PORT RTP/AVP 0 8 101
    a=rtcp:RTCP_PORT

ACK fix
-------
Baresip sends the ACK to the rewritten Contact URI.  Before forwarding that ACK
back into IMS, pyvnet restores the request URI so P-CSCF/IMS can route it to
UE-B:

    ACK sip:999700000000002@127.0.0.1:SIP_PORT SIP/2.0
        -> ACK sip:999700000000002@10.46.0.5:5062 SIP/2.0

Without this restoration, UE-B never receives the final ACK, keeps
retransmitting "200 Answering", and does not start the echo media path.

Media packet examples from the pyvnet PCAP:

    RTP  10.46.0.10:30000 -> 10.33.0.124:49646 payload=172
    RTP  10.33.0.124:49112 -> 10.46.0.10:30000 payload=172
    RTCP 10.46.0.10:30001 -> 10.33.0.124:49647 payload=64
    RTCP 10.33.0.124:49113 -> 10.46.0.10:30001 payload=92
"""
from __future__ import annotations

import asyncio
import signal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from pyvnet import RTPEdgeNAT, SIPSDPRTPRewrite, UDPEdgeNAT, UDPEdgeNATConfig, VirtualRouter

HOST_LISTEN = ("127.0.0.1", 0)
HOST_RTP_LISTEN = ("127.0.0.1", 0)
HOST_RTCP_LISTEN = ("127.0.0.1", 0)
DOCKER_IMS_ENTRY = ("127.0.0.1", 5060)
VIRTUAL_HOST_UE = ("10.46.0.10", 5081)
VIRTUAL_IMS_ENTRY = ("10.33.0.120", 5060)
VIRTUAL_HOST_RTP = ("10.46.0.10", 30000)
VIRTUAL_HOST_RTCP = ("10.46.0.10", 30001)
VIRTUAL_IMS_RTP = ("10.33.0.124", 49000)
VIRTUAL_IMS_RTCP = ("10.33.0.124", 49001)
RTPENGINE_HOST_PORT_OFFSET = 6000
STATE_DIR = ROOT / "pyvnet-docker-bridge"


def write_port_file(
    host_sip: tuple[str, int],
    host_rtp: tuple[str, int],
    host_rtcp: tuple[str, int],
) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / "ports.env").write_text(
        "\n".join(
            [
                f"PYVNET_SIP_HOST={host_sip[0]}",
                f"PYVNET_SIP_PORT={host_sip[1]}",
                f"PYVNET_RTP_HOST={host_rtp[0]}",
                f"PYVNET_RTP_PORT={host_rtp[1]}",
                f"PYVNET_RTCP_HOST={host_rtcp[0]}",
                f"PYVNET_RTCP_PORT={host_rtcp[1]}",
                "",
            ]
        ),
        encoding="utf-8",
    )


async def main() -> None:
    captures = ROOT / "captures"
    captures.mkdir(exist_ok=True)

    router = VirtualRouter("docker-ims-pyvnet")
    router.capture_text(captures / "docker-ims-pyvnet.log")
    router.capture_pcap(captures / "docker-ims-pyvnet.pcap")
    router.capture_pcap_pipe(ROOT / "pyvnet-docker-live.pcap")

    rtp_nat = RTPEdgeNAT(
        router,
        UDPEdgeNATConfig(
            host_listen_addr=HOST_RTP_LISTEN,
            virtual_host_addr=VIRTUAL_HOST_RTP,
            virtual_service_addr=VIRTUAL_IMS_RTP,
            real_service_addr=("127.0.0.1", 0),
            host_net_name="host-ue",
            service_net_name="docker-rtpengine",
        ),
        real_port_offset=RTPENGINE_HOST_PORT_OFFSET,
    )
    await rtp_nat.start()

    rtcp_nat = RTPEdgeNAT(
        router,
        UDPEdgeNATConfig(
            host_listen_addr=HOST_RTCP_LISTEN,
            virtual_host_addr=VIRTUAL_HOST_RTCP,
            virtual_service_addr=VIRTUAL_IMS_RTCP,
            real_service_addr=("127.0.0.1", 0),
            host_net_name="host-ue",
            service_net_name="docker-rtpengine",
        ),
        real_port_offset=RTPENGINE_HOST_PORT_OFFSET,
    )
    await rtcp_nat.start()

    sip_nat = UDPEdgeNAT(
        router,
        UDPEdgeNATConfig(
            host_listen_addr=HOST_LISTEN,
            virtual_host_addr=VIRTUAL_HOST_UE,
            virtual_service_addr=VIRTUAL_IMS_ENTRY,
            real_service_addr=DOCKER_IMS_ENTRY,
            host_net_name="host-ue",
            service_net_name="docker-ims-entry",
        ),
        rewrite=SIPSDPRTPRewrite(rtp_nat, rtcp_nat=rtcp_nat),
    )
    await sip_nat.start()
    host_sip = sip_nat.host_sockname()
    host_rtp = rtp_nat.host_sockname()
    host_rtcp = rtcp_nat.host_sockname()
    write_port_file(host_sip, host_rtp, host_rtcp)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    print(f"pyvnet Docker IMS SIP bridge listening on {host_sip[0]}:{host_sip[1]}", flush=True)
    print(f"pyvnet Docker IMS RTP bridge listening on {host_rtp[0]}:{host_rtp[1]}", flush=True)
    print(f"pyvnet Docker IMS RTCP bridge listening on {host_rtcp[0]}:{host_rtcp[1]}", flush=True)
    print(f"Forwarding virtual {VIRTUAL_IMS_ENTRY[0]}:{VIRTUAL_IMS_ENTRY[1]} to Docker {DOCKER_IMS_ENTRY[0]}:{DOCKER_IMS_ENTRY[1]}", flush=True)
    print("RTP SDP is rewritten through pyvnet and Docker RTPengine published ports", flush=True)
    print("Wrote pyvnet-docker-bridge/ports.env", flush=True)
    print(f"Virtual SIP PCAP: {captures / 'docker-ims-pyvnet.pcap'}", flush=True)
    print(f"Virtual live Wireshark pipe: {ROOT / 'pyvnet-docker-live.pcap'}", flush=True)
    print("Run in another terminal: make pyvnet-docker-call", flush=True)

    await stop.wait()
    await sip_nat.close()
    await rtp_nat.close()
    await rtcp_nat.close()
    await router.aclose()


if __name__ == "__main__":
    asyncio.run(main())
