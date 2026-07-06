from __future__ import annotations

import asyncio
import fcntl
import ipaddress
import os
import socket
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

IFF_NO_PI = 0x1000
IFF_TUN = 0x0001
TUNSETIFF = 0x400454CA


@dataclass(frozen=True)
class IPv4PacketEvent:
    kind: str
    src: str
    dst: str
    protocol: int
    size: int
    packet: bytes
    src_port: int | None = None
    dst_port: int | None = None
    reason: str | None = None
    timestamp: float = 0.0

    def line(self) -> str:
        proto = protocol_name(self.protocol)
        ports = ""
        if self.src_port is not None and self.dst_port is not None:
            ports = f":{self.src_port} -> {self.dst}:{self.dst_port}"
            return f"{self.src}{ports} {proto} {self.kind} {self.size} bytes".rstrip()
        reason = f" {self.reason}" if self.reason else ""
        return f"{self.src} -> {self.dst} {proto} {self.kind}{reason} {self.size} bytes".rstrip()


class IPv4PacketCapture:
    """Writes raw IPv4 packets to text, pcap, and optional live pcap pipe."""

    def __init__(self) -> None:
        self._text_path: Path | None = None
        self._pcap = None
        self._sinks: list[Callable[[IPv4PacketEvent], None]] = []

    def open_text(self, path: str | os.PathLike[str]) -> None:
        self._text_path = Path(path)
        self._text_path.parent.mkdir(parents=True, exist_ok=True)
        self._text_path.write_text("", encoding="utf-8")

    def open_pcap(self, path: str | os.PathLike[str]) -> None:
        pcap_path = Path(path)
        pcap_path.parent.mkdir(parents=True, exist_ok=True)
        self._pcap = pcap_path.open("wb")
        self._pcap.write(pcap_global_header())
        self._pcap.flush()

    def open_pcap_pipe(self, path: str | os.PathLike[str]) -> "IPv4PcapPipeSink":
        sink = IPv4PcapPipeSink(path)
        self.add_sink(sink)
        return sink

    def add_sink(self, sink: Callable[[IPv4PacketEvent], None]) -> None:
        self._sinks.append(sink)

    def record_packet(self, packet: bytes, *, kind: str = "forwarded", reason: str | None = None) -> IPv4PacketEvent:
        event = parse_ipv4_event(packet, kind=kind, reason=reason)
        if self._text_path is not None:
            with self._text_path.open("a", encoding="utf-8") as text:
                text.write(event.line() + "\n")
        if self._pcap is not None:
            self._write_pcap_record(self._pcap, event)
        for sink in self._sinks:
            sink(event)
        return event

    def close(self) -> None:
        if self._pcap is not None:
            self._pcap.close()
            self._pcap = None
        for sink in self._sinks:
            close = getattr(sink, "close", None)
            if close is not None:
                close()
        self._sinks.clear()

    def _write_pcap_record(self, output, event: IPv4PacketEvent) -> None:
        frame = ethernet_ipv4_frame(event.packet)
        output.write(pcap_record_header(event.timestamp, len(frame)))
        output.write(frame)
        output.flush()


class IPv4PcapPipeSink:
    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and not self.path.is_fifo():
            self.path.unlink()
        if not self.path.exists():
            os.mkfifo(self.path)
        self._fd: int | None = None

    def __call__(self, event: IPv4PacketEvent) -> None:
        fd = self._ensure_open()
        if fd is None:
            return
        frame = ethernet_ipv4_frame(event.packet)
        try:
            os.write(fd, pcap_record_header(event.timestamp, len(frame)) + frame)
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
            os.write(self._fd, pcap_global_header())
        except OSError:
            self.close()
            return None
        return self._fd


class TunDevice:
    """Linux TUN device wrapper for pyvnet raw IPv4 bridges."""

    def __init__(self, name: str = "pyvnet0") -> None:
        self.requested_name = name
        self.fd: int | None = None
        self.name: str | None = None

    def open(self) -> str:
        fd = os.open("/dev/net/tun", os.O_RDWR | os.O_NONBLOCK)
        ifr = struct.pack("16sH", self.requested_name.encode("ascii"), IFF_TUN | IFF_NO_PI)
        result = fcntl.ioctl(fd, TUNSETIFF, ifr)
        self.fd = fd
        self.name = result[:16].split(b"\x00", 1)[0].decode("ascii")
        return self.name

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    async def read_packet(self) -> bytes:
        if self.fd is None:
            raise OSError("TUN device is not open")
        loop = asyncio.get_running_loop()
        while True:
            try:
                return os.read(self.fd, 65535)
            except BlockingIOError:
                await loop.run_in_executor(None, _wait_readable, self.fd)

    async def write_packet(self, packet: bytes) -> None:
        if self.fd is None:
            raise OSError("TUN device is not open")
        loop = asyncio.get_running_loop()
        while True:
            try:
                os.write(self.fd, packet)
                return
            except BlockingIOError:
                await loop.run_in_executor(None, _wait_writable, self.fd)


class TunIPv4Bridge:
    """Capture and optionally forward packets passing through a Linux TUN."""

    def __init__(
        self,
        *,
        name: str = "pyvnet0",
        capture: IPv4PacketCapture | None = None,
        forward: bool = False,
        allow_cidrs: tuple[str, ...] | list[str] = ("10.33.0.0/24", "10.34.0.0/24", "10.45.0.0/16", "10.46.0.0/16"),
    ) -> None:
        self.tun = TunDevice(name)
        self.capture = capture or IPv4PacketCapture()
        self.forward = forward
        self.allow_networks = [ipaddress.ip_network(cidr) for cidr in allow_cidrs]
        self._closed = False

    def open(self) -> str:
        return self.tun.open()

    async def run(self) -> None:
        while not self._closed:
            packet = await self.tun.read_packet()
            event = self.capture.record_packet(packet)
            if self.forward and self._allowed(event):
                await self.tun.write_packet(packet)

    def close(self) -> None:
        self._closed = True
        self.capture.close()
        self.tun.close()

    def _allowed(self, event: IPv4PacketEvent) -> bool:
        src = ipaddress.ip_address(event.src)
        dst = ipaddress.ip_address(event.dst)
        return any(src in network or dst in network for network in self.allow_networks)


def parse_ipv4_event(packet: bytes, *, kind: str = "forwarded", reason: str | None = None) -> IPv4PacketEvent:
    if len(packet) < 20:
        return IPv4PacketEvent(kind, "0.0.0.0", "0.0.0.0", 0, len(packet), packet, reason=reason, timestamp=time.time())
    version = packet[0] >> 4
    ihl = (packet[0] & 0x0F) * 4
    if version != 4 or ihl < 20 or len(packet) < ihl:
        return IPv4PacketEvent(kind, "0.0.0.0", "0.0.0.0", 0, len(packet), packet, reason="invalid-ipv4", timestamp=time.time())
    protocol = packet[9]
    src = socket.inet_ntoa(packet[12:16])
    dst = socket.inet_ntoa(packet[16:20])
    src_port = None
    dst_port = None
    if protocol in (socket.IPPROTO_TCP, socket.IPPROTO_UDP, socket.IPPROTO_SCTP) and len(packet) >= ihl + 4:
        src_port, dst_port = struct.unpack("!HH", packet[ihl : ihl + 4])
    return IPv4PacketEvent(kind, src, dst, protocol, len(packet), packet, src_port, dst_port, reason, time.time())


def ethernet_ipv4_frame(packet: bytes) -> bytes:
    ethernet = b"\x02\x00\x00\x00\x00\x02" + b"\x02\x00\x00\x00\x00\x01" + struct.pack("!H", 0x0800)
    return ethernet + packet


def pcap_global_header() -> bytes:
    return struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)


def pcap_record_header(timestamp: float, length: int) -> bytes:
    seconds = int(timestamp)
    usec = int((timestamp - seconds) * 1_000_000)
    return struct.pack("<IIII", seconds, usec, length, length)


def protocol_name(protocol: int) -> str:
    return {
        socket.IPPROTO_ICMP: "ICMP",
        socket.IPPROTO_TCP: "TCP",
        socket.IPPROTO_UDP: "UDP",
        socket.IPPROTO_SCTP: "SCTP",
    }.get(protocol, f"IP{protocol}")


def _wait_readable(fd: int) -> None:
    import select

    select.select([fd], [], [])


def _wait_writable(fd: int) -> None:
    import select

    select.select([], [fd], [])
