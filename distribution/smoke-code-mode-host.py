"""Run JavaScript through the packaged Code Mode host's gRPC stdio transport."""

import argparse
import asyncio
import struct
from collections import defaultdict
from io import BytesIO
from pathlib import Path

from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import (
    DataReceived,
    ResponseReceived,
    StreamEnded,
    StreamReset,
    TrailersReceived,
)

SERVICE = "/codex.code_mode.v1.CodeModeHost"
FRAME_HEADER = struct.Struct(">BI")
MAX_MESSAGE_BYTES = 64 * 1024


def encode_varint(value: int) -> bytes:
    data = bytearray()
    while value > 127:
        data.append((value & 127) | 128)
        value >>= 7
    data.append(value)
    return bytes(data)


def string_field(number: int, value: bytes) -> bytes:
    return encode_varint((number << 3) | 2) + encode_varint(len(value)) + value


def read_varint(stream: BytesIO) -> int:
    value = 0
    for shift in range(0, 70, 7):
        octet = stream.read(1)
        if not octet:
            break
        value |= (octet[0] & 127) << shift
        if not octet[0] & 128:
            return value
    raise RuntimeError("Invalid protobuf varint from Code Mode host")


def message_fields(data: bytes) -> dict[int, list[bytes]]:
    """Read the length-delimited fields used by the smoke RPCs."""
    fields = defaultdict(list)
    stream = BytesIO(data)
    while stream.tell() < len(data):
        tag = read_varint(stream)
        number, wire_type = tag >> 3, tag & 7
        if wire_type == 0:
            read_varint(stream)
        elif wire_type == 2:
            size = read_varint(stream)
            value = stream.read(size)
            if len(value) != size:
                raise RuntimeError("Truncated protobuf field from Code Mode host")
            fields[number].append(value)
        else:
            raise RuntimeError(f"Unexpected protobuf wire type {wire_type}")
    return fields


class StdioGrpc:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer
        self.connection = H2Connection(config=H2Configuration(header_encoding="utf-8"))
        self.connection.initiate_connection()
        self.buffers: dict[int, bytearray] = defaultdict(bytearray)
        self.succeeded: set[int] = set()
        self.ended: set[int] = set()

    async def flush(self):
        self.writer.write(self.connection.data_to_send())
        await self.writer.drain()

    async def send(self, method: str, message: bytes) -> int:
        stream = self.connection.get_next_available_stream_id()
        self.connection.send_headers(
            stream,
            [
                (":method", "POST"),
                (":scheme", "http"),
                (":authority", "localhost"),
                (":path", f"{SERVICE}/{method}"),
                ("content-type", "application/grpc"),
                ("te", "trailers"),
            ],
        )
        self.connection.send_data(
            stream, FRAME_HEADER.pack(0, len(message)) + message, end_stream=True
        )
        await self.flush()
        return stream

    async def pump(self):
        data = await self.reader.read(65536)
        if not data:
            raise RuntimeError("Code Mode host closed its HTTP/2 connection")
        for event in self.connection.receive_data(data):
            if isinstance(event, DataReceived):
                self.buffers[event.stream_id].extend(event.data)
                self.connection.acknowledge_received_data(
                    event.flow_controlled_length, event.stream_id
                )
            elif isinstance(event, (ResponseReceived, TrailersReceived)):
                headers = dict(event.headers)
                if headers.get(":status", "200") != "200":
                    raise RuntimeError(
                        f"Code Mode host returned HTTP {headers[':status']}"
                    )
                if "grpc-status" in headers:
                    status = headers["grpc-status"]
                    if status != "0":
                        raise RuntimeError(
                            f"Code Mode RPC failed with status {status}: {headers}"
                        )
                    self.succeeded.add(event.stream_id)
            elif isinstance(event, StreamEnded):
                self.ended.add(event.stream_id)
            elif isinstance(event, StreamReset):
                raise RuntimeError(f"Code Mode host reset stream {event.stream_id}")
        await self.flush()

    async def receive(self, stream: int) -> bytes:
        buffer = self.buffers[stream]
        while True:
            if len(buffer) >= FRAME_HEADER.size:
                compressed, size = FRAME_HEADER.unpack_from(buffer)
                if compressed or size > MAX_MESSAGE_BYTES:
                    raise RuntimeError(
                        f"Invalid Code Mode gRPC message size or encoding: {size}"
                    )
                end = FRAME_HEADER.size + size
                if len(buffer) >= end:
                    message = bytes(buffer[FRAME_HEADER.size : end])
                    del buffer[:end]
                    return message
            if stream in self.ended:
                raise RuntimeError("Code Mode RPC ended before its expected message")
            await self.pump()

    async def finish(self, stream: int):
        while stream not in self.ended:
            await self.pump()
        if stream not in self.succeeded or self.buffers[stream]:
            raise RuntimeError(
                "Code Mode RPC ended without a successful status and complete data"
            )


async def exercise_host(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    # Field numbers follow codex.code_mode.v1.proto from the pinned upstream checkout.
    host = StdioGrpc(reader, writer)
    session_stream = await host.send("OpenSession", b"")
    opened = message_fields(await host.receive(session_stream))[1][0]
    session_id = message_fields(opened)[1][0]
    if not session_id:
        raise RuntimeError("Code Mode host opened a session without an ID")

    session = string_field(1, session_id)
    execution_id = b"distribution-smoke"
    execute_stream = await host.send(
        "Execute",
        session
        + string_field(2, execution_id)
        + string_field(3, b"smoke")
        + string_field(
            4, b'text(6 * 7); text(new Intl.NumberFormat("en-US").format(1234567.89));'
        ),
    )
    started = message_fields(message_fields(await host.receive(execute_stream))[1][0])
    if started[1] != [execution_id] or not started[2][0]:
        raise RuntimeError("Code Mode host reported an unexpected execution")
    outcome = message_fields(message_fields(await host.receive(execute_stream))[2][0])
    if outcome[1] != started[2] or outcome[5] != [b""]:
        raise RuntimeError(
            f"Code Mode JavaScript execution did not complete successfully: {outcome}"
        )
    output = [
        message_fields(message_fields(item)[1][0])[1][0].decode() for item in outcome[2]
    ]
    if output != ["42", "1,234,567.89"]:
        raise RuntimeError(f"Unexpected Code Mode JavaScript and ICU output: {output}")
    await host.finish(execute_stream)
    closed = message_fields(message_fields(await host.receive(session_stream))[5][0])
    if closed[1] != [execution_id] or closed[2] != started[2]:
        raise RuntimeError("Code Mode host closed an unexpected execution cell")

    close_stream = await host.send("CloseSession", session)
    if await host.receive(close_stream) != b"":
        raise RuntimeError("Code Mode host returned an unexpected close response")
    await host.finish(close_stream)
    await host.finish(session_stream)


async def smoke(binary: Path):
    process = await asyncio.create_subprocess_exec(
        str(binary.resolve()),
        "--listen",
        "grpc+stdio://",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(45):
            await exercise_host(process.stdout, process.stdin)
            process.stdin.close()
            if await process.wait() != 0:
                raise RuntimeError(f"Host exited with status {process.returncode}")
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    print("Code Mode host passed: gRPC session, JavaScript, ICU, and shutdown")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    asyncio.run(smoke(parser.parse_args().binary))
