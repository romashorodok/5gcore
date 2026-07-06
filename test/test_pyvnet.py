import asyncio
import socket
import struct
import tempfile
import unittest
from pathlib import Path

from pyvnet import (
    BindError,
    IPv4PacketCapture,
    RTPEdgeNAT,
    SIPSDPRTPRewrite,
    SIPRPortRewrite,
    SIPViaRewrite,
    UDPEdgeNAT,
    UDPEdgeNATConfig,
    VirtualRouter,
)


class EchoProtocol(asyncio.DatagramProtocol):
    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.transport.sendto(b"host:" + data, addr)


class QueueProtocol(asyncio.DatagramProtocol):
    def __init__(self):
        self.queue = asyncio.Queue()
        self.transport = None

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        self.queue.put_nowait((data, addr))


class PyVNetTest(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        if hasattr(self, "router"):
            await self.router.aclose()

    async def test_udp_delivery_between_two_virtual_nets(self):
        self.router = VirtualRouter("test")
        a = self.router.create_net("a", ip="10.0.0.1")
        b = self.router.create_net("b", ip="10.0.0.2")
        sock_a = await a.listen_udp("10.0.0.1", 5060)
        sock_b = await b.listen_udp("10.0.0.2", 5060)

        await sock_a.sendto(b"INVITE sip:b@test SIP/2.0\r\n\r\n", ("10.0.0.2", 5060))
        data, addr = await asyncio.wait_for(sock_b.recvfrom(), timeout=1)

        self.assertEqual(data, b"INVITE sip:b@test SIP/2.0\r\n\r\n")
        self.assertEqual(addr, ("10.0.0.1", 5060))
        self.assertEqual(self.router.events[-1].kind, "delivered")

    async def test_bind_conflict_on_same_ip_port_fails(self):
        self.router = VirtualRouter("test")
        net = self.router.create_net("a", ip="10.0.0.1")

        await net.listen_udp("10.0.0.1", 5060)

        with self.assertRaises(BindError):
            await net.listen_udp("10.0.0.1", 5060)

    async def test_unknown_destination_drops_with_observable_event(self):
        self.router = VirtualRouter("test")
        net = self.router.create_net("a", ip="10.0.0.1")
        sock = await net.listen_udp("10.0.0.1", 5060)

        await sock.sendto(b"OPTIONS sip:missing@test SIP/2.0\r\n\r\n", ("10.0.0.99", 5060))

        self.assertEqual(self.router.events[-1].kind, "dropped")
        self.assertEqual(self.router.events[-1].reason, "unknown-destination")

    async def test_nat_proxy_forwards_virtual_udp_to_real_localhost_server(self):
        self.router = VirtualRouter("test")
        net = self.router.create_net("ue", ip="10.46.0.10")
        client = await net.listen_udp("10.46.0.10", 5060)

        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            EchoProtocol,
            local_addr=("127.0.0.1", 0),
        )
        host_port = transport.get_extra_info("sockname")[1]
        self.addAsyncCleanup(self._close_transport, transport)

        nat = await self.router.proxy_udp(
            virtual_addr=("10.33.0.200", 5080),
            host_addr=("127.0.0.1", host_port),
        )
        self.addAsyncCleanup(nat.close)

        await client.sendto(b"ping", ("10.33.0.200", 5080))
        data, addr = await asyncio.wait_for(client.recvfrom(), timeout=2)

        self.assertEqual(data, b"host:ping")
        self.assertEqual(addr, ("10.33.0.200", 5080))

    async def test_udp_bridge_accepts_host_datagrams_into_virtual_network(self):
        self.router = VirtualRouter("test")
        server_net = self.router.create_net("pcscf", ip="10.33.0.120")
        server = await server_net.listen_udp("10.33.0.120", 5060)
        bridge = await self.router.bridge_udp(
            virtual_addr=("10.46.0.10", 5060),
            host_listen_addr=("127.0.0.1", 0),
            virtual_peer_addr=("10.33.0.120", 5060),
            transform_to_host=lambda data: data.replace(b"virtual", b"host"),
        )
        self.addAsyncCleanup(bridge.close)

        loop = asyncio.get_running_loop()
        client_protocol = QueueProtocol()
        client_transport, _ = await loop.create_datagram_endpoint(
            lambda: client_protocol,
            local_addr=("127.0.0.1", 0),
        )
        self.addAsyncCleanup(self._close_transport, client_transport)

        client_transport.sendto(b"INVITE sip:b@test SIP/2.0\r\n\r\n", bridge.host_sockname())
        data, addr = await asyncio.wait_for(server.recvfrom(), timeout=1)
        self.assertEqual(data, b"INVITE sip:b@test SIP/2.0\r\n\r\n")
        self.assertEqual(addr, ("10.46.0.10", 5060))

        await server.sendto(b"SIP/2.0 200 OK virtual\r\n\r\n", ("10.46.0.10", 5060))
        data, _ = await asyncio.wait_for(client_protocol.queue.get(), timeout=1)
        self.assertEqual(data, b"SIP/2.0 200 OK host\r\n\r\n")

    async def test_udp_edge_nat_rewrites_sip_via_and_restores_response(self):
        self.router = VirtualRouter("test")
        loop = asyncio.get_running_loop()
        real_protocol = QueueProtocol()
        real_transport, _ = await loop.create_datagram_endpoint(
            lambda: real_protocol,
            local_addr=("127.0.0.1", 0),
        )
        self.addAsyncCleanup(self._close_transport, real_transport)
        real_addr = real_transport.get_extra_info("sockname")

        nat = UDPEdgeNAT(
            self.router,
            UDPEdgeNATConfig(
                host_listen_addr=("127.0.0.1", 0),
                virtual_host_addr=("10.46.0.10", 5081),
                virtual_service_addr=("10.46.0.2", 5070),
                real_service_addr=("127.0.0.1", real_addr[1]),
            ),
            rewrite=SIPViaRewrite(),
        )
        await nat.start()
        self.addAsyncCleanup(nat.close)

        client_protocol = QueueProtocol()
        client_transport, _ = await loop.create_datagram_endpoint(
            lambda: client_protocol,
            local_addr=("127.0.0.1", 0),
        )
        self.addAsyncCleanup(self._close_transport, client_transport)

        request = (
            b"REGISTER sip:ims.test SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP 127.0.0.1:5081;branch=z9hG4bK-test\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
        client_transport.sendto(request, nat.host_sockname())
        data, addr = await asyncio.wait_for(real_protocol.queue.get(), timeout=1)
        self.assertIn(f"Via: SIP/2.0/UDP {addr[0]}:{addr[1]}".encode(), data)

        response = (
            b"SIP/2.0 401 Unauthorized\r\n"
            + data.split(b"\r\n", 2)[1]
            + b"\r\nContent-Length: 0\r\n\r\n"
        )
        real_transport.sendto(response, addr)
        data, _ = await asyncio.wait_for(client_protocol.queue.get(), timeout=1)
        self.assertIn(b"Via: SIP/2.0/UDP 127.0.0.1:5081", data)

    def test_sip_rport_rewrite_adds_rport_without_changing_sent_by(self):
        strategy = SIPRPortRewrite()
        request = (
            b"REGISTER sip:ims.test SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP 127.0.0.1:5081;branch=z9hG4bK-test\r\n"
            b"Content-Length: 0\r\n\r\n"
        )
        rewritten = strategy.to_real(request)
        self.assertIn(b"Via: SIP/2.0/UDP 127.0.0.1:5081;branch=z9hG4bK-test;rport", rewritten)

    async def test_capture_log_contains_no_localhost_for_virtual_hops(self):
        self.router = VirtualRouter("test")
        a = self.router.create_net("a", ip="10.0.0.1")
        b = self.router.create_net("b", ip="10.0.0.2")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "sip.log"
            pcap = Path(tmp) / "sip.pcap"
            self.router.capture_text(log)
            self.router.capture_pcap(pcap)
            sock_a = await a.listen_udp("10.0.0.1", 5060)
            sock_b = await b.listen_udp("10.0.0.2", 5060)

            await sock_a.sendto(b"INVITE sip:b@test SIP/2.0\r\n\r\n", ("10.0.0.2", 5060))
            await asyncio.wait_for(sock_b.recvfrom(), timeout=1)

            text = log.read_text(encoding="utf-8")
            self.assertIn("10.0.0.1:5060 -> 10.0.0.2:5060 INVITE", text)
            self.assertNotIn("127.0.0.1", text)
            self.assertEqual(pcap.read_bytes()[:4], b"\xd4\xc3\xb2\xa1")

    async def test_pcap_contains_virtual_udp_ip_addresses(self):
        self.router = VirtualRouter("test")
        a = self.router.create_net("a", ip="10.46.0.10")
        b = self.router.create_net("b", ip="10.46.0.20")
        with tempfile.TemporaryDirectory() as tmp:
            pcap = Path(tmp) / "rtp.pcap"
            self.router.capture_pcap(pcap)
            sock_a = await a.listen_udp("10.46.0.10", 40000)
            sock_b = await b.listen_udp("10.46.0.20", 40000)

            await sock_a.sendto(b"rtp", ("10.46.0.20", 40000))
            await asyncio.wait_for(sock_b.recvfrom(), timeout=1)

            packets = list(self._pcap_udp_packets(pcap))
            self.assertIn(("10.46.0.10", 40000, "10.46.0.20", 40000), packets)

    async def test_rtp_edge_nat_uses_negotiated_virtual_service_port(self):
        self.router = VirtualRouter("test")
        loop = asyncio.get_running_loop()
        real_protocol = QueueProtocol()
        real_transport, _ = await loop.create_datagram_endpoint(
            lambda: real_protocol,
            local_addr=("127.0.0.1", 0),
        )
        self.addAsyncCleanup(self._close_transport, real_transport)
        real_addr = real_transport.get_extra_info("sockname")

        with tempfile.TemporaryDirectory() as tmp:
            pcap = Path(tmp) / "rtp-nat.pcap"
            self.router.capture_pcap(pcap)
            nat = RTPEdgeNAT(
                self.router,
                UDPEdgeNATConfig(
                    host_listen_addr=("127.0.0.1", 0),
                    virtual_host_addr=("10.46.0.10", 30000),
                    virtual_service_addr=("10.33.0.124", 49000),
                    real_service_addr=("127.0.0.1", 0),
                ),
            )
            await nat.start()
            self.addAsyncCleanup(nat.close)
            nat.set_real_service_addr(("10.33.0.124", real_addr[1]))

            client_protocol = QueueProtocol()
            client_transport, _ = await loop.create_datagram_endpoint(
                lambda: client_protocol,
                local_addr=("127.0.0.1", 0),
            )
            self.addAsyncCleanup(self._close_transport, client_transport)

            client_transport.sendto(b"rtp-host", nat.host_sockname())
            data, bridge_addr = await asyncio.wait_for(real_protocol.queue.get(), timeout=1)
            self.assertEqual(data, b"rtp-host")

            real_transport.sendto(b"rtp-real", bridge_addr)
            data, _ = await asyncio.wait_for(client_protocol.queue.get(), timeout=1)
            self.assertEqual(data, b"rtp-real")

            packets = list(self._pcap_udp_packets(pcap))
            self.assertIn(("10.46.0.10", 30000, "10.33.0.124", real_addr[1]), packets)
            self.assertIn(("10.33.0.124", real_addr[1], "10.46.0.10", 30000), packets)

    async def test_sip_sdp_rewrite_does_not_retarget_media_to_echo_sdp(self):
        self.router = VirtualRouter("test")
        nat = RTPEdgeNAT(
            self.router,
            UDPEdgeNATConfig(
                host_listen_addr=("127.0.0.1", 0),
                virtual_host_addr=("10.46.0.10", 30000),
                virtual_service_addr=("10.33.0.124", 49000),
                real_service_addr=("127.0.0.1", 0),
            ),
            real_port_offset=6000,
        )
        await nat.start()
        self.addAsyncCleanup(nat.close)
        rewrite = SIPSDPRTPRewrite(nat)

        rtpengine_answer = (
            b"SIP/2.0 200 OK\r\nContent-Type: application/sdp\r\nContent-Length: 77\r\n\r\n"
            b"v=0\r\n"
            b"o=- 1 1 IN IP4 10.33.0.124\r\n"
            b"c=IN IP4 10.33.0.124\r\n"
            b"m=audio 49656 RTP/AVP 0\r\n"
        )
        rewrite.to_host(rtpengine_answer)
        self.assertEqual(nat.real_service_addr, ("127.0.0.1", 55656))

        echo_answer = (
            b"SIP/2.0 200 OK\r\nContent-Type: application/sdp\r\nContent-Length: 71\r\n\r\n"
            b"v=0\r\n"
            b"o=- 1 1 IN IP4 10.46.0.4\r\n"
            b"c=IN IP4 10.46.0.4\r\n"
            b"m=audio 31000 RTP/AVP 0\r\n"
        )
        rewrite.to_host(echo_answer)
        self.assertEqual(nat.real_service_addr, ("127.0.0.1", 55656))

    async def test_sip_sdp_rewrite_maps_final_response_contact_to_bridge(self):
        self.router = VirtualRouter("test")
        rtp_nat = RTPEdgeNAT(
            self.router,
            UDPEdgeNATConfig(
                host_listen_addr=("127.0.0.1", 0),
                virtual_host_addr=("10.46.0.10", 30000),
                virtual_service_addr=("10.33.0.124", 49000),
                real_service_addr=("127.0.0.1", 0),
            ),
        )
        await rtp_nat.start()
        self.addAsyncCleanup(rtp_nat.close)
        rewrite = SIPSDPRTPRewrite(rtp_nat)
        rewrite.set_host_contact(("127.0.0.1", 45060))

        response = (
            b"SIP/2.0 200 Answering\r\n"
            b"Contact: <sip:999700000000002@10.46.0.5:5062>\r\n"
            b"Content-Type: application/sdp\r\n"
            b"Content-Length: 77\r\n\r\n"
            b"v=0\r\n"
            b"o=- 1 1 IN IP4 10.33.0.124\r\n"
            b"c=IN IP4 10.33.0.124\r\n"
            b"m=audio 49116 RTP/AVP 0\r\n"
        )

        rewritten = rewrite.to_host(response)
        self.assertIn(b"Contact: <sip:999700000000002@127.0.0.1:45060>", rewritten)
        self.assertIn(b"c=IN IP4 127.0.0.1", rewritten)

        ack = b"ACK sip:999700000000002@127.0.0.1:45060 SIP/2.0\r\nContent-Length: 0\r\n\r\n"
        restored = rewrite.to_real(ack)
        self.assertIn(b"ACK sip:999700000000002@10.46.0.5:5062 SIP/2.0", restored)

    async def test_ipv4_capture_writes_raw_tcp_packet_to_pcap(self):
        packet = self._ipv4_tcp_packet("10.33.0.10", 7777, "10.33.0.20", 53100, b"GET / HTTP/1.1\r\n\r\n")
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "raw.log"
            pcap = Path(tmp) / "raw.pcap"
            capture = IPv4PacketCapture()
            capture.open_text(log)
            capture.open_pcap(pcap)

            event = capture.record_packet(packet)
            capture.close()

            self.assertEqual(event.src, "10.33.0.10")
            self.assertEqual(event.dst, "10.33.0.20")
            self.assertEqual(event.protocol, socket.IPPROTO_TCP)
            self.assertEqual(event.src_port, 7777)
            self.assertEqual(event.dst_port, 53100)
            self.assertIn("10.33.0.10:7777 -> 10.33.0.20:53100 TCP", log.read_text(encoding="utf-8"))
            self.assertEqual(pcap.read_bytes()[:4], b"\xd4\xc3\xb2\xa1")

    async def _close_transport(self, transport):
        transport.close()
        await asyncio.sleep(0)

    def _pcap_udp_packets(self, path):
        data = Path(path).read_bytes()
        offset = 24
        while offset + 16 <= len(data):
            _, _, included, _ = struct.unpack("<IIII", data[offset : offset + 16])
            frame = data[offset + 16 : offset + 16 + included]
            offset += 16 + included
            if len(frame) < 42 or frame[12:14] != b"\x08\x00" or frame[23] != 17:
                continue
            ihl = (frame[14] & 0x0F) * 4
            udp_offset = 14 + ihl
            src_ip = socket.inet_ntoa(frame[26:30])
            dst_ip = socket.inet_ntoa(frame[30:34])
            src_port, dst_port = struct.unpack("!HH", frame[udp_offset : udp_offset + 4])
            yield (src_ip, src_port, dst_ip, dst_port)

    def _ipv4_tcp_packet(self, src_ip, src_port, dst_ip, dst_port, payload):
        tcp_offset_words = 5
        tcp_header = struct.pack(
            "!HHIIBBHHH",
            src_port,
            dst_port,
            1,
            0,
            tcp_offset_words << 4,
            0x18,
            65535,
            0,
            0,
        )
        total_length = 20 + len(tcp_header) + len(payload)
        ip_header = struct.pack(
            "!BBHHHBBH4s4s",
            0x45,
            0,
            total_length,
            0,
            0,
            64,
            socket.IPPROTO_TCP,
            0,
            socket.inet_aton(src_ip),
            socket.inet_aton(dst_ip),
        )
        return ip_header + tcp_header + payload


if __name__ == "__main__":
    unittest.main()
