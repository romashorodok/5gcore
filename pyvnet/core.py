from __future__ import annotations

import asyncio
import ipaddress
import os
import random
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

Address = tuple[str, int]


class BindError(OSError):
    """Raised when a virtual UDP address is already bound."""


class UnknownDestination(OSError):
    """Raised when a packet cannot be delivered to a virtual destination."""


@dataclass(frozen=True)
class PacketEvent:
    kind: str
    src: Address
    dst: Address
    size: int
    payload: bytes
    reason: str | None = None
    timestamp: float = 0.0

    def line(self) -> str:
        summary = _payload_summary(self.payload)
        base = f"{self.src[0]}:{self.src[1]} -> {self.dst[0]}:{self.dst[1]}"
        if self.kind == "delivered":
            return f"{base} {summary}".rstrip()
        reason = f" {self.reason}" if self.reason else ""
        return f"{base} {self.kind}{reason} {summary}".rstrip()


class PacketCapture:
    """Writes packet events as text and optionally as a synthetic Ethernet pcap."""

    def __init__(self) -> None:
        self._text_path: Path | None = None
        self._pcap_path: Path | None = None
        self._pcap = None
        self._sinks: list[Callable[[PacketEvent], None]] = []

    def open_text(self, path: str | os.PathLike[str]) -> None:
        self._text_path = Path(path)
        self._text_path.parent.mkdir(parents=True, exist_ok=True)
        self._text_path.write_text("", encoding="utf-8")

    def open_pcap(self, path: str | os.PathLike[str]) -> None:
        self._pcap_path = Path(path)
        self._pcap_path.parent.mkdir(parents=True, exist_ok=True)
        self._pcap = self._pcap_path.open("wb")
        self._pcap.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        self._pcap.flush()

    def open_pcap_pipe(self, path: str | os.PathLike[str]) -> "PcapPipeSink":
        sink = PcapPipeSink(path)
        self.add_sink(sink)
        return sink

    def add_sink(self, sink: Callable[[PacketEvent], None]) -> None:
        self._sinks.append(sink)

    def record(self, event: PacketEvent) -> None:
        if self._text_path is not None:
            with self._text_path.open("a", encoding="utf-8") as text:
                text.write(event.line() + "\n")
        if self._pcap is not None and event.kind == "delivered":
            frame = _ether_ipv4_udp_frame(event.src, event.dst, event.payload)
            seconds = int(event.timestamp)
            usec = int((event.timestamp - seconds) * 1_000_000)
            self._pcap.write(struct.pack("<IIII", seconds, usec, len(frame), len(frame)))
            self._pcap.write(frame)
            self._pcap.flush()
        for sink in self._sinks:
            sink(event)

    def close(self) -> None:
        if self._pcap is not None:
            self._pcap.close()
            self._pcap = None
        for sink in self._sinks:
            close = getattr(sink, "close", None)
            if close is not None:
                close()
        self._sinks.clear()


class PcapPipeSink:
    """Best-effort live pcap stream for Wireshark named-pipe capture."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and not self.path.is_fifo():
            self.path.unlink()
        if not self.path.exists():
            os.mkfifo(self.path)
        self._fd: int | None = None

    def __call__(self, event: PacketEvent) -> None:
        if event.kind != "delivered":
            return
        fd = self._ensure_open()
        if fd is None:
            return
        frame = _ether_ipv4_udp_frame(event.src, event.dst, event.payload)
        seconds = int(event.timestamp)
        usec = int((event.timestamp - seconds) * 1_000_000)
        packet = struct.pack("<IIII", seconds, usec, len(frame), len(frame)) + frame
        try:
            os.write(fd, packet)
        except BrokenPipeError:
            self.close()
        except OSError:
            self.close()

    def close(self) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None

    def _ensure_open(self) -> int | None:
        if self._fd is not None:
            return self._fd
        try:
            self._fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
            os.write(self._fd, struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1))
        except OSError:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            return None
        return self._fd


class VirtualRouter:
    def __init__(
        self,
        name: str,
        cidrs: list[str] | tuple[str, ...] = ("0.0.0.0/0",),
        *,
        rng: random.Random | None = None,
    ) -> None:
        self.name = name
        self.cidrs = [ipaddress.ip_network(cidr) for cidr in cidrs]
        self.events: list[PacketEvent] = []
        self.capture = PacketCapture()
        self.delay_seconds = 0.0
        self.loss_rate = 0.0
        self._rng = rng or random.Random()
        self._nets: dict[str, VirtualNet] = {}
        self._endpoints: dict[Address, VirtualUDP] = {}
        self._ephemeral_next = 40000
        self._nat_tasks: set[asyncio.Task[None]] = set()

    def create_net(self, name: str, *, ip: str) -> VirtualNet:
        self._validate_ip(ip)
        if ip in self._nets:
            raise ValueError(f"virtual IP already exists: {ip}")
        net = VirtualNet(router=self, name=name, ip=ip)
        self._nets[ip] = net
        return net

    def capture_text(self, path: str | os.PathLike[str]) -> None:
        self.capture.open_text(path)

    def capture_pcap(self, path: str | os.PathLike[str]) -> None:
        self.capture.open_pcap(path)

    def capture_pcap_pipe(self, path: str | os.PathLike[str]) -> PcapPipeSink:
        return self.capture.open_pcap_pipe(path)

    def set_delay(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("delay must be non-negative")
        self.delay_seconds = seconds

    def set_loss(self, rate: float) -> None:
        if rate < 0 or rate > 1:
            raise ValueError("loss rate must be between 0 and 1")
        self.loss_rate = rate

    async def proxy_udp(self, *, virtual_addr: Address, host_addr: Address) -> NAT:
        nat = NAT(self, virtual_addr=virtual_addr, host_addr=host_addr)
        await nat.start()
        return nat

    async def bridge_udp(
        self,
        *,
        virtual_addr: Address,
        host_listen_addr: Address,
        virtual_peer_addr: Address | None = None,
        host_peer_addr: Address | None = None,
        transform_to_host: Callable[[bytes], bytes] | None = None,
    ) -> "UDPBridge":
        bridge = UDPBridge(
            self,
            virtual_addr=virtual_addr,
            host_listen_addr=host_listen_addr,
            virtual_peer_addr=virtual_peer_addr,
            host_peer_addr=host_peer_addr,
            transform_to_host=transform_to_host,
        )
        await bridge.start()
        return bridge

    async def aclose(self) -> None:
        for task in list(self._nat_tasks):
            task.cancel()
        if self._nat_tasks:
            await asyncio.gather(*self._nat_tasks, return_exceptions=True)
        for endpoint in list(self._endpoints.values()):
            endpoint.close()
        self.capture.close()

    def bind_udp(self, net: VirtualNet, addr: Address) -> VirtualUDP:
        ip, port = _normalize_address(addr)
        if ip != "0.0.0.0" and ip != net.ip:
            raise ValueError(f"{net.name} cannot bind address {ip}; its IP is {net.ip}")
        if port == 0:
            port = self._allocate_ephemeral(ip)
        key = (ip, port)
        if key in self._endpoints:
            raise BindError(f"virtual UDP address already bound: {ip}:{port}")
        udp = VirtualUDP(router=self, net=net, local_addr=key)
        self._endpoints[key] = udp
        return udp

    async def route(self, src: Address, dst: Address, payload: bytes) -> None:
        src = _normalize_address(src)
        dst = _normalize_address(dst)
        event_time = time.time()

        if self.loss_rate and self._rng.random() < self.loss_rate:
            self._record(PacketEvent("dropped", src, dst, len(payload), payload, "loss", event_time))
            return

        endpoint = self._endpoints.get(dst) or self._endpoints.get(("0.0.0.0", dst[1]))
        if endpoint is None:
            self._record(
                PacketEvent("dropped", src, dst, len(payload), payload, "unknown-destination", event_time)
            )
            return

        if self.delay_seconds:
            await asyncio.sleep(self.delay_seconds)

        endpoint._deliver(payload, src)
        self._record(PacketEvent("delivered", src, dst, len(payload), payload, None, time.time()))

    def _record(self, event: PacketEvent) -> None:
        self.events.append(event)
        self.capture.record(event)

    def _unregister(self, endpoint: VirtualUDP) -> None:
        self._endpoints.pop(endpoint.local_addr, None)

    def _track_task(self, task: asyncio.Task[None]) -> None:
        self._nat_tasks.add(task)
        task.add_done_callback(self._nat_tasks.discard)

    def _allocate_ephemeral(self, ip: str) -> int:
        for _ in range(20000):
            port = self._ephemeral_next
            self._ephemeral_next += 1
            if self._ephemeral_next > 60999:
                self._ephemeral_next = 40000
            if (ip, port) not in self._endpoints:
                return port
        raise BindError("no virtual ephemeral UDP ports available")

    def _validate_ip(self, ip: str) -> None:
        address = ipaddress.ip_address(ip)
        if address.version != 4:
            raise ValueError("only IPv4 is supported")
        if not any(address in cidr for cidr in self.cidrs):
            raise ValueError(f"{ip} is not inside router CIDRs {self.cidrs}")


class VirtualNet:
    def __init__(self, *, router: VirtualRouter, name: str, ip: str) -> None:
        self.router = router
        self.name = name
        self.ip = ip

    async def listen_udp(self, ip: str, port: int) -> "VirtualUDP":
        return self.router.bind_udp(self, (ip, port))


class VirtualUDP:
    def __init__(self, *, router: VirtualRouter, net: VirtualNet, local_addr: Address) -> None:
        self.router = router
        self.net = net
        self.local_addr = local_addr
        self._queue: asyncio.Queue[tuple[bytes, Address] | None] = asyncio.Queue()
        self._closed = False

    async def sendto(self, data: bytes, addr: Address) -> None:
        if self._closed:
            raise OSError("virtual UDP socket is closed")
        await self.router.route(self.local_addr, addr, bytes(data))

    async def recvfrom(self) -> tuple[bytes, Address]:
        item = await self._queue.get()
        if item is None:
            raise OSError("virtual UDP socket is closed")
        return item

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.router._unregister(self)
        self._queue.put_nowait(None)

    def getsockname(self) -> Address:
        return self.local_addr

    def _deliver(self, payload: bytes, src: Address) -> None:
        if not self._closed:
            self._queue.put_nowait((payload, src))


class NAT:
    """UDP bridge from a virtual UDP address to a real host UDP endpoint."""

    def __init__(self, router: VirtualRouter, *, virtual_addr: Address, host_addr: Address) -> None:
        self.router = router
        self.virtual_addr = _normalize_address(virtual_addr)
        self.host_addr = _normalize_address(host_addr)
        self._socket: VirtualUDP | None = None
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    async def start(self) -> None:
        if self._socket is not None:
            return
        net = self.router._nets.get(self.virtual_addr[0])
        if net is None:
            net = self.router.create_net(f"nat-{self.virtual_addr[0]}", ip=self.virtual_addr[0])
        self._socket = await net.listen_udp(*self.virtual_addr)
        self._task = asyncio.create_task(self._run(), name=f"pyvnet-nat-{self.virtual_addr}")
        self.router._track_task(self._task)

    async def close(self) -> None:
        self._closed = True
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        if self._socket is not None:
            self._socket.close()
            self._socket = None

    async def _run(self) -> None:
        assert self._socket is not None
        while not self._closed:
            payload, virtual_peer = await self._socket.recvfrom()
            response = await asyncio.to_thread(_udp_roundtrip, self.host_addr, payload, 1.0)
            if response is not None and self._socket is not None:
                await self._socket.sendto(response, virtual_peer)


def _udp_roundtrip(host_addr: Address, payload: bytes, timeout: float) -> bytes | None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        sock.sendto(payload, host_addr)
        try:
            data, _ = sock.recvfrom(65535)
        except TimeoutError:
            return None
        except socket.timeout:
            return None
        return data


class UDPBridge:
    """Persistent UDP bridge between one virtual endpoint and localhost UDP.

    Host-to-virtual packets need a configured virtual peer because UDP datagrams
    arriving from localhost do not carry a virtual destination address.
    Virtual-to-host packets are sent to the most recent host sender, or to the
    optional host_peer_addr when the host side is a fixed UDP service.
    """

    def __init__(
        self,
        router: VirtualRouter,
        *,
        virtual_addr: Address,
        host_listen_addr: Address,
        virtual_peer_addr: Address | None = None,
        host_peer_addr: Address | None = None,
        transform_to_host: Callable[[bytes], bytes] | None = None,
    ) -> None:
        self.router = router
        self.virtual_addr = _normalize_address(virtual_addr)
        self.host_listen_addr = _normalize_address(host_listen_addr)
        self.virtual_peer_addr = _normalize_address(virtual_peer_addr) if virtual_peer_addr else None
        self.host_peer_addr = _normalize_address(host_peer_addr) if host_peer_addr else None
        self.transform_to_host = transform_to_host
        self._virtual_socket: VirtualUDP | None = None
        self._host_transport: asyncio.DatagramTransport | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._closed = False

    async def start(self) -> None:
        if self._virtual_socket is not None:
            return
        net = self.router._nets.get(self.virtual_addr[0])
        if net is None:
            net = self.router.create_net(f"bridge-{self.virtual_addr[0]}", ip=self.virtual_addr[0])
        self._virtual_socket = await net.listen_udp(*self.virtual_addr)

        loop = asyncio.get_running_loop()
        protocol = _BridgeProtocol(self)
        transport, _ = await loop.create_datagram_endpoint(
            lambda: protocol,
            local_addr=self.host_listen_addr,
        )
        self._host_transport = transport

        task = asyncio.create_task(self._virtual_to_host(), name=f"pyvnet-bridge-{self.virtual_addr}")
        self._tasks.append(task)
        self.router._track_task(task)

    async def close(self) -> None:
        self._closed = True
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self._host_transport is not None:
            self._host_transport.close()
            self._host_transport = None
        if self._virtual_socket is not None:
            self._virtual_socket.close()
            self._virtual_socket = None

    def host_sockname(self) -> Address:
        if self._host_transport is None:
            raise OSError("UDP bridge is not started")
        host, port = self._host_transport.get_extra_info("sockname")
        return str(host), int(port)

    def _host_to_virtual(self, payload: bytes, host_sender: Address) -> None:
        self.host_peer_addr = _normalize_address(host_sender)
        if self.virtual_peer_addr is None:
            return
        asyncio.create_task(self.router.route(self.virtual_addr, self.virtual_peer_addr, payload))

    async def _virtual_to_host(self) -> None:
        assert self._virtual_socket is not None
        while not self._closed:
            payload, _ = await self._virtual_socket.recvfrom()
            if self._host_transport is not None and self.host_peer_addr is not None:
                if self.transform_to_host is not None:
                    payload = self.transform_to_host(payload)
                self._host_transport.sendto(payload, self.host_peer_addr)


class _BridgeProtocol(asyncio.DatagramProtocol):
    def __init__(self, bridge: UDPBridge) -> None:
        self.bridge = bridge

    def datagram_received(self, data: bytes, addr) -> None:
        host, port = addr
        self.bridge._host_to_virtual(data, (str(host), int(port)))


def _normalize_address(addr: Address) -> Address:
    ip, port = addr
    parsed = ipaddress.ip_address(ip)
    if parsed.version != 4:
        raise ValueError("only IPv4 is supported")
    if port < 0 or port > 65535:
        raise ValueError(f"invalid UDP port: {port}")
    return str(parsed), int(port)


def _payload_summary(payload: bytes) -> str:
    first = payload.splitlines()[0] if payload else b""
    try:
        text = first.decode("utf-8", errors="replace").strip()
    except UnicodeDecodeError:
        text = repr(first)
    if not text:
        return f"{len(payload)} bytes"
    return text[:160]


def _ether_ipv4_udp_frame(src: Address, dst: Address, payload: bytes) -> bytes:
    ethernet = b"\x02\x00\x00\x00\x00\x02" + b"\x02\x00\x00\x00\x00\x01" + struct.pack("!H", 0x0800)
    return ethernet + _ipv4_udp_packet(src, dst, payload)


def _ipv4_udp_packet(src: Address, dst: Address, payload: bytes) -> bytes:
    udp_length = 8 + len(payload)
    total_length = 20 + udp_length
    src_ip = socket.inet_aton(src[0])
    dst_ip = socket.inet_aton(dst[0])
    ip_header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45,
        0,
        total_length,
        0,
        0,
        64,
        socket.IPPROTO_UDP,
        0,
        src_ip,
        dst_ip,
    )
    ip_header = ip_header[:10] + struct.pack("!H", _checksum(ip_header)) + ip_header[12:]
    udp_header = struct.pack("!HHHH", src[1], dst[1], udp_length, 0)
    pseudo = src_ip + dst_ip + struct.pack("!BBH", 0, socket.IPPROTO_UDP, udp_length)
    udp_checksum = _checksum(pseudo + udp_header + payload)
    if udp_checksum == 0:
        udp_checksum = 0xFFFF
    udp_header = struct.pack("!HHHH", src[1], dst[1], udp_length, udp_checksum)
    return ip_header + udp_header + payload


def _checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = 0
    for index in range(0, len(data), 2):
        total += (data[index] << 8) + data[index + 1]
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF
