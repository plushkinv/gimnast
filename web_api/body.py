"""Bound the native request stream without changing aiohttp's request formats."""
import asyncio

from aiohttp import web


class LimitedPayload:
    def __init__(self, payload, limit: int, timeout: float):
        self.payload, self.limit, self.timeout = payload, limit, timeout
        self.consumed = 0

    def __getattr__(self, name):
        return getattr(self.payload, name)

    def __aiter__(self):
        return self

    async def __anext__(self):
        line = await self.readline()
        if not line:
            raise StopAsyncIteration
        return line

    async def iter_chunked(self, n):
        while data := await self.read(n):
            yield data

    async def iter_any(self):
        while data := await self.readany():
            yield data

    async def iter_chunks(self):
        while True:
            data, end = await self.readchunk()
            if not data and not end:
                return
            yield data, end

    def _count(self, data):
        self.consumed += len(data)
        if self.consumed > self.limit:
            raise web.HTTPRequestEntityTooLarge(max_size=self.limit, actual_size=self.consumed)
        return data

    async def _read(self, method, *args, **kwargs):
        return self._count(await asyncio.wait_for(getattr(self.payload, method)(*args, **kwargs), self.timeout))

    async def read(self, n=-1):
        if n < 0:
            chunks = []
            while chunk := await self.readany():
                chunks.append(chunk)
            return b"".join(chunks)
        return await self._read("read", min(n, self.limit + 1))

    async def readany(self):
        return await self._read("readany")

    async def readline(self, **kwargs):
        return await self._read("readline", **kwargs)

    async def readuntil(self, separator=b"\n", **kwargs):
        return await self._read("readuntil", separator, **kwargs)

    async def readexactly(self, n):
        if n > self.limit - self.consumed:
            raise web.HTTPRequestEntityTooLarge(max_size=self.limit, actual_size=self.consumed + n)
        return await self._read("readexactly", n)

    async def readchunk(self):
        data, end = await asyncio.wait_for(self.payload.readchunk(), self.timeout)
        return self._count(data), end

    def read_nowait(self, n=-1):
        return self._count(self.payload.read_nowait(n))

    def unread_data(self, data):
        # MultipartReader pushes boundary lookahead back into the same stream.
        self.consumed -= len(data)
        self.payload.unread_data(data)


def limited_request(request, policy):
    if request.content_length is not None and request.content_length > policy.max_body_bytes:
        raise web.HTTPRequestEntityTooLarge(max_size=policy.max_body_bytes, actual_size=request.content_length)
    clone = request.clone(client_max_size=policy.max_body_bytes)
    clone._payload = LimitedPayload(request.content, policy.max_body_bytes, policy.timeout_seconds)
    return clone
