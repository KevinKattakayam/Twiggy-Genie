"""Bounded server-sent event delivery while a chat turn awaits upstream I/O."""

import asyncio
from contextlib import aclosing
from contextvars import ContextVar

from anyio import CancelScope


PUBLISH = ContextVar('chat_sse_publish', default=None)
HEARTBEAT_SECONDS = 5


async def keepalive(events):
    """Keep the turn in one producer task so nested MCP sessions close there."""
    queue = asyncio.Queue(maxsize=4)

    async def produce():
        token = PUBLISH.set(queue.put)
        try:
            async with aclosing(events):
                async for chunk in events:
                    await queue.put(chunk)
        finally:
            PUBLISH.reset(token)

    producer = asyncio.create_task(produce())
    read = None
    try:
        while True:
            if read is None:
                read = asyncio.create_task(queue.get())
            completed, _ = await asyncio.wait(
                (producer, read), timeout=HEARTBEAT_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if read.done() or (producer in completed and not queue.empty()):
                chunk = await read
                read = None
                yield chunk
            elif producer in completed:
                await producer
                return
            else:
                yield ': keep-alive\n\n'
    finally:
        pending = (producer,) if read is None else (producer, read)
        for task in pending:
            if not task.done():
                task.cancel()
        # Starlette may cancel its response task through an AnyIO cancel scope.
        # Wait for the producer's journal and MCP cleanup even on disconnect.
        with CancelScope(shield=True):
            await asyncio.gather(*pending, return_exceptions=True)
