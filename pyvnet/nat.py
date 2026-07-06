from __future__ import annotations

import asyncio
import socket
from dataclasses import dataclass
from typing import Callable, Protocol

from .core import Address, VirtualRouter, VirtualUDP


class UDPRewriteStrategy(Protocol):
    def set_nat_source(self, addr: Address) -> None:
        ...

    def to_real(self, payload: bytes) -> bytes:
        ...

    def to_host(self, payload: bytes) -> bytes:
        ...


class NoRewrite:
    def set_nat_source(self, addr: Address) -> None:
        return None

    def to_real(self, payload: bytes) -> bytes:
        return payload

    def to_host(self, payload: bytes) -> bytes:
        return payload


class SIPViaRewrite:
    """Rewrite top Via sent-by for UDP NAT and restore it on responses."""

    def __init__(self) -> None:
        self.nat_source: Address | None = None
        self._via_map: dict[bytes, bytes] = {}

    def set_nat_source(self, addr: Address) -> None:
        self.nat_source = addr

    def to_real(self, payload: bytes) -> bytes:
        if self.nat_source is None:
            return payload
        rewritten, original, replacement = rewrite_top_via_sent_by(payload, self.nat_source)
        if original is not None and replacement is not None:
            self._via_map[replacement] = original
        return rewritten

    def to_host(self, payload: bytes) -> bytes:
        for replacement, original in list(self._via_map.items()):
            if replacement in payload:
                return payload.replace(replacement, original, 1)
        return payload


class SIPRPortRewrite:
    """Add Via rport so SIP proxies send responses to the UDP NAT source."""

    def set_nat_source(self, addr: Address) -> None:
        return None

    def to_real(self, payload: bytes) -> bytes:
        return ensure_top_via_rport(payload)

    def to_host(self, payload: bytes) -> bytes:
        return payload


class SIPSDPRTPRewrite:
    """Rewrite SIP SDP bodies so RTP is carried through a paired RTP NAT."""

    def __init__(
        self,
        rtp_nat: "RTPEdgeNAT",
        *,
        rtcp_nat: "RTPEdgeNAT | None" = None,
        add_rport: bool = True,
    ) -> None:
        self.rtp_nat = rtp_nat
        self.rtcp_nat = rtcp_nat
        self.add_rport = add_rport
        self.host_contact_addr: Address | None = None
        self._contact_map: dict[Address, Address] = {}

    def set_nat_source(self, addr: Address) -> None:
        return None

    def set_host_contact(self, addr: Address) -> None:
        self.host_contact_addr = addr

    def to_real(self, payload: bytes) -> bytes:
        if self.add_rport:
            payload = ensure_top_via_rport(payload)
        if self.host_contact_addr is not None:
            original = self._contact_map.get(self.host_contact_addr)
            if original is not None:
                payload = rewrite_sip_request_uri_addr(payload, original)
        return rewrite_sdp_connection(
            payload,
            self.rtp_nat.config.virtual_host_addr,
            rtcp_replacement=self.rtcp_nat.config.virtual_host_addr if self.rtcp_nat is not None else None,
            on_original=self.rtp_nat.set_host_peer,
        )

    def to_host(self, payload: bytes) -> bytes:
        def set_real_service(addr: Address) -> None:
            if addr[0] != self.rtp_nat.config.virtual_service_addr[0]:
                return
            self.rtp_nat.set_real_service_addr(addr)
            if self.rtcp_nat is not None:
                self.rtcp_nat.set_real_service_addr((addr[0], addr[1] + 1))

        payload = rewrite_sdp_connection(
            payload,
            self.rtp_nat.host_sockname(),
            rtcp_replacement=self.rtcp_nat.host_sockname() if self.rtcp_nat is not None else None,
            on_original=set_real_service,
        )
        if self.host_contact_addr is not None:
            payload = rewrite_contact_addr(payload, self.host_contact_addr, on_original=self._remember_contact)
        return payload

    def _remember_contact(self, addr: Address) -> None:
        if self.host_contact_addr is not None:
            self._contact_map[self.host_contact_addr] = addr


@dataclass(frozen=True)
class UDPEdgeNATConfig:
    host_listen_addr: Address
    virtual_host_addr: Address
    virtual_service_addr: Address
    real_service_addr: Address
    host_net_name: str = "host"
    service_net_name: str = "service"


class UDPEdgeNAT:
    """Reusable UDP NAT between localhost clients, pyvnet, and a real UDP service."""

    def __init__(
        self,
        router: VirtualRouter,
        config: UDPEdgeNATConfig,
        *,
        rewrite: UDPRewriteStrategy | None = None,
    ) -> None:
        self.router = router
        self.config = config
        self.rewrite = rewrite or NoRewrite()
        self.host_peer_addr: Address | None = None
        self.host_transport: asyncio.DatagramTransport | None = None
        self.real_transport: asyncio.DatagramTransport | None = None
        self.virtual_host_socket: VirtualUDP | None = None
        self.virtual_service_socket: VirtualUDP | None = None
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        host_net = self.router._nets.get(self.config.virtual_host_addr[0])
        if host_net is None:
            host_net = self.router.create_net(self.config.host_net_name, ip=self.config.virtual_host_addr[0])
        service_net = self.router._nets.get(self.config.virtual_service_addr[0])
        if service_net is None:
            service_net = self.router.create_net(self.config.service_net_name, ip=self.config.virtual_service_addr[0])

        self.virtual_host_socket = await host_net.listen_udp(*self.config.virtual_host_addr)
        self.virtual_service_socket = await service_net.listen_udp(*self.config.virtual_service_addr)

        loop = asyncio.get_running_loop()
        host_transport, _ = await loop.create_datagram_endpoint(
            lambda: _HostProtocol(self),
            local_addr=self.config.host_listen_addr,
        )
        self.host_transport = host_transport

        real_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        real_sock.setblocking(False)
        real_sock.bind(("127.0.0.1", 0))
        self.rewrite.set_nat_source((str(real_sock.getsockname()[0]), int(real_sock.getsockname()[1])))
        real_transport, _ = await loop.create_datagram_endpoint(
            lambda: _RealProtocol(self),
            sock=real_sock,
        )
        self.real_transport = real_transport
        set_contact = getattr(self.rewrite, "set_host_contact", None)
        if set_contact is not None:
            set_contact(self.host_sockname())

        task = asyncio.create_task(self._virtual_service_to_real(), name="pyvnet-udp-edge-nat")
        self._tasks.append(task)
        self.router._track_task(task)

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self.host_transport is not None:
            self.host_transport.close()
            self.host_transport = None
        if self.real_transport is not None:
            self.real_transport.close()
            self.real_transport = None
        if self.virtual_host_socket is not None:
            self.virtual_host_socket.close()
            self.virtual_host_socket = None
        if self.virtual_service_socket is not None:
            self.virtual_service_socket.close()
            self.virtual_service_socket = None

    def host_sockname(self) -> Address:
        if self.host_transport is None:
            raise OSError("UDP edge NAT is not started")
        host, port = self.host_transport.get_extra_info("sockname")
        return str(host), int(port)

    async def host_to_virtual(self, payload: bytes, host_sender: Address) -> None:
        self.host_peer_addr = host_sender
        assert self.virtual_host_socket is not None
        payload = self.rewrite.to_real(payload)
        await self.router.route(self.config.virtual_host_addr, self.config.virtual_service_addr, payload)

    async def real_to_virtual(self, payload: bytes, real_sender: Address) -> None:
        assert self.virtual_service_socket is not None
        await self.virtual_service_socket.sendto(payload, self.config.virtual_host_addr)
        if self.host_transport is not None and self.host_peer_addr is not None:
            self.host_transport.sendto(self.rewrite.to_host(payload), self.host_peer_addr)

    async def _virtual_service_to_real(self) -> None:
        assert self.virtual_service_socket is not None
        while True:
            payload, _ = await self.virtual_service_socket.recvfrom()
            if self.real_transport is not None:
                self.real_transport.sendto(payload, self.config.real_service_addr)


class _HostProtocol(asyncio.DatagramProtocol):
    def __init__(self, nat: UDPEdgeNAT) -> None:
        self.nat = nat

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.create_task(self.nat.host_to_virtual(data, (str(addr[0]), int(addr[1]))))


class _RealProtocol(asyncio.DatagramProtocol):
    def __init__(self, nat: UDPEdgeNAT) -> None:
        self.nat = nat

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.create_task(self.nat.real_to_virtual(data, (str(addr[0]), int(addr[1]))))


class RTPEdgeNAT:
    """Reusable dynamic RTP NAT for SDP-negotiated media ports."""

    def __init__(
        self,
        router: VirtualRouter,
        config: UDPEdgeNATConfig,
        *,
        real_port_offset: int = 0,
    ) -> None:
        self.router = router
        self.config = config
        self.real_port_offset = real_port_offset
        self.host_peer_addr: Address | None = None
        self.virtual_service_addr: Address = config.virtual_service_addr
        self.real_service_addr: Address | None = config.real_service_addr if config.real_service_addr[1] else None
        self.host_transport: asyncio.DatagramTransport | None = None
        self.real_transport: asyncio.DatagramTransport | None = None
        self.virtual_host_socket: VirtualUDP | None = None
        self.virtual_service_socket: VirtualUDP | None = None
        self._tasks: list[asyncio.Task[None]] = []

    async def start(self) -> None:
        host_net = self.router._nets.get(self.config.virtual_host_addr[0])
        if host_net is None:
            host_net = self.router.create_net(self.config.host_net_name, ip=self.config.virtual_host_addr[0])
        service_net = self.router._nets.get(self.config.virtual_service_addr[0])
        if service_net is None:
            service_net = self.router.create_net(self.config.service_net_name, ip=self.config.virtual_service_addr[0])

        self.virtual_host_socket = await host_net.listen_udp(*self.config.virtual_host_addr)
        self.virtual_service_socket = await service_net.listen_udp(*self.config.virtual_service_addr)

        loop = asyncio.get_running_loop()
        host_transport, _ = await loop.create_datagram_endpoint(
            lambda: _RTPHostProtocol(self),
            local_addr=self.config.host_listen_addr,
        )
        self.host_transport = host_transport

        real_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        real_sock.setblocking(False)
        real_sock.bind(("127.0.0.1", 0))
        real_transport, _ = await loop.create_datagram_endpoint(
            lambda: _RTPRealProtocol(self),
            sock=real_sock,
        )
        self.real_transport = real_transport

        task = asyncio.create_task(self._virtual_service_to_real(), name="pyvnet-rtp-edge-nat")
        self._tasks.append(task)
        self.router._track_task(task)

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        if self.host_transport is not None:
            self.host_transport.close()
            self.host_transport = None
        if self.real_transport is not None:
            self.real_transport.close()
            self.real_transport = None
        if self.virtual_host_socket is not None:
            self.virtual_host_socket.close()
            self.virtual_host_socket = None
        if self.virtual_service_socket is not None:
            self.virtual_service_socket.close()
            self.virtual_service_socket = None

    def host_sockname(self) -> Address:
        if self.host_transport is None:
            raise OSError("RTP edge NAT is not started")
        host, port = self.host_transport.get_extra_info("sockname")
        return str(host), int(port)

    def set_host_peer(self, addr: Address) -> None:
        self.host_peer_addr = addr

    def set_real_service_addr(self, addr: Address) -> None:
        # rtpengine media ports are published on localhost for the host bridge.
        self._set_virtual_service_addr(addr)
        self.real_service_addr = ("127.0.0.1", addr[1] + self.real_port_offset)

    def _set_virtual_service_addr(self, addr: Address) -> None:
        if addr == self.virtual_service_addr:
            return
        service_net = self.router._nets.get(addr[0])
        if service_net is None:
            service_net = self.router.create_net(self.config.service_net_name, ip=addr[0])
        if self.virtual_service_socket is not None:
            self.virtual_service_socket.close()
        self.virtual_service_addr = addr
        self.virtual_service_socket = self.router.bind_udp(service_net, addr)
        task = asyncio.create_task(self._virtual_service_to_real(), name="pyvnet-rtp-edge-nat")
        self._tasks.append(task)
        self.router._track_task(task)

    async def host_to_virtual(self, payload: bytes, host_sender: Address) -> None:
        self.host_peer_addr = host_sender
        assert self.virtual_host_socket is not None
        await self.router.route(self.config.virtual_host_addr, self.virtual_service_addr, payload)

    async def real_to_virtual(self, payload: bytes, real_sender: Address) -> None:
        virtual_sender = self._virtual_addr_from_real_sender(real_sender)
        await self.router.route(virtual_sender, self.config.virtual_host_addr, payload)
        if self.host_transport is not None and self.host_peer_addr is not None:
            self.host_transport.sendto(payload, self.host_peer_addr)

    def _virtual_addr_from_real_sender(self, real_sender: Address) -> Address:
        if self.real_port_offset and real_sender[1] >= self.real_port_offset:
            port = real_sender[1] - self.real_port_offset
        else:
            port = self.virtual_service_addr[1]
        return self.virtual_service_addr[0], port

    async def _virtual_service_to_real(self) -> None:
        assert self.virtual_service_socket is not None
        sock = self.virtual_service_socket
        while True:
            try:
                payload, _ = await sock.recvfrom()
            except OSError:
                return
            if self.real_transport is not None and self.real_service_addr is not None:
                self.real_transport.sendto(payload, self.real_service_addr)


class _RTPHostProtocol(asyncio.DatagramProtocol):
    def __init__(self, nat: RTPEdgeNAT) -> None:
        self.nat = nat

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.create_task(self.nat.host_to_virtual(data, (str(addr[0]), int(addr[1]))))


class _RTPRealProtocol(asyncio.DatagramProtocol):
    def __init__(self, nat: RTPEdgeNAT) -> None:
        self.nat = nat

    def datagram_received(self, data: bytes, addr) -> None:
        asyncio.create_task(self.nat.real_to_virtual(data, (str(addr[0]), int(addr[1]))))


def rewrite_top_via_sent_by(data: bytes, sent_by: Address) -> tuple[bytes, bytes | None, bytes | None]:
    lines = data.split(b"\r\n")
    for index, line in enumerate(lines):
        if not line.lower().startswith(b"via:"):
            continue
        try:
            prefix, rest = line.split(b" ", 1)
        except ValueError:
            return data, None, None
        parts = rest.split(b";", 1)
        via_tokens = parts[0].split()
        if len(via_tokens) < 2:
            return data, None, None
        original = via_tokens[1]
        replacement = f"{sent_by[0]}:{sent_by[1]}".encode()
        via_tokens[1] = replacement
        parts[0] = b" ".join(via_tokens)
        lines[index] = prefix + b" " + b";".join(parts)
        return b"\r\n".join(lines), original, replacement
    return data, None, None


def ensure_top_via_rport(data: bytes) -> bytes:
    lines = data.split(b"\r\n")
    for index, line in enumerate(lines):
        if not line.lower().startswith(b"via:"):
            continue
        lower = line.lower()
        if b";rport" in lower:
            return data
        lines[index] = line + b";rport"
        return b"\r\n".join(lines)
    return data


def rewrite_contact_addr(
    data: bytes,
    replacement: Address,
    *,
    on_original: Callable[[Address], None] | None = None,
) -> bytes:
    if not data.startswith(b"SIP/2.0"):
        return data
    header, separator, body = data.partition(b"\r\n\r\n")
    if not separator:
        return data

    lines = header.split(b"\r\n")
    rewritten = False
    for index, line in enumerate(lines):
        if not line.lower().startswith(b"contact:"):
            continue
        prefix, value = line.split(b":", 1)
        original = _sip_uri_hostport(value)
        if original is not None and on_original is not None:
            on_original(original)
        lines[index] = prefix + b":" + _rewrite_sip_uri_hostport(value, replacement)
        rewritten = True

    if not rewritten:
        return data
    return b"\r\n".join(lines) + separator + body


def rewrite_sip_request_uri_addr(data: bytes, replacement: Address) -> bytes:
    line, separator, rest = data.partition(b"\r\n")
    if not separator:
        return data
    parts = line.split(b" ", 2)
    if len(parts) != 3 or not parts[1].startswith(b"sip:"):
        return data
    parts[1] = _rewrite_sip_uri_hostport(parts[1], replacement).strip()
    return b" ".join(parts) + separator + rest


def _sip_uri_hostport(value: bytes) -> Address | None:
    start = value.find(b"sip:")
    if start < 0:
        return None
    host_start = value.find(b"@", start)
    if host_start < 0:
        host_start = start + len(b"sip:")
    else:
        host_start += 1
    host_end = host_start
    while host_end < len(value) and value[host_end] not in b";> \t\r\n":
        host_end += 1
    hostport = value[host_start:host_end]
    if not hostport:
        return None
    if b":" in hostport:
        host, port = hostport.rsplit(b":", 1)
        try:
            return host.decode("ascii"), int(port)
        except ValueError:
            return None
    try:
        return hostport.decode("ascii"), 5060
    except UnicodeDecodeError:
        return None


def _rewrite_sip_uri_hostport(value: bytes, replacement: Address) -> bytes:
    start = value.find(b"sip:")
    if start < 0:
        return value
    host_start = value.find(b"@", start)
    if host_start < 0:
        host_start = start + len(b"sip:")
    else:
        host_start += 1
    host_end = host_start
    while host_end < len(value) and value[host_end] not in b";> \t\r\n":
        host_end += 1
    return value[:host_start] + f"{replacement[0]}:{replacement[1]}".encode() + value[host_end:]


def rewrite_sdp_connection(
    data: bytes,
    replacement: Address,
    *,
    rtcp_replacement: Address | None = None,
    on_original: Callable[[Address], None] | None = None,
) -> bytes:
    header, separator, body = data.partition(b"\r\n\r\n")
    if not separator or b"m=audio " not in body:
        return data

    lines = body.split(b"\r\n")
    original_ip: str | None = None
    original_port: int | None = None
    rewritten = False
    for index, line in enumerate(lines):
        lower = line.lower()
        if lower.startswith(b"c=in ip4 "):
            parts = line.split()
            if len(parts) >= 3:
                original_ip = parts[2].decode("ascii", errors="ignore")
                lines[index] = b"c=IN IP4 " + replacement[0].encode()
                rewritten = True
        elif lower.startswith(b"m=audio "):
            parts = line.split()
            if len(parts) >= 2:
                try:
                    original_port = int(parts[1])
                except ValueError:
                    continue
                parts[1] = str(replacement[1]).encode()
                lines[index] = b" ".join(parts)
                rewritten = True
        elif rtcp_replacement is not None and lower.startswith(b"a=rtcp:"):
            parts = line.split(b":", 1)
            if len(parts) == 2:
                lines[index] = b"a=rtcp:" + str(rtcp_replacement[1]).encode()
                rewritten = True

    if not rewritten:
        return data

    if on_original is not None and original_ip is not None and original_port is not None:
        on_original((original_ip, original_port))

    body = b"\r\n".join(lines)
    return _replace_content_length(header + separator + body)


def _replace_content_length(data: bytes) -> bytes:
    header, separator, body = data.partition(b"\r\n\r\n")
    if not separator:
        return data
    lines = header.split(b"\r\n")
    content_length = str(len(body)).encode()
    for index, line in enumerate(lines):
        lower = line.lower()
        if lower.startswith(b"content-length:") or lower.startswith(b"l:"):
            name = line.split(b":", 1)[0]
            lines[index] = name + b": " + content_length
            return b"\r\n".join(lines) + separator + body
    return b"\r\n".join(lines + [b"Content-Length: " + content_length]) + separator + body
