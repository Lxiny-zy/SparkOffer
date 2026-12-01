"""Drain a bounded durable commit before its request releases locks or temp files."""

import asyncio
import logging

import anyio


async def await_durable_task(task: asyncio.Task):
    cancelled = False
    while not task.done():
        try:
            # AnyIO cancel scopes are level-triggered; asyncio Task.cancel()
            # can also be repeated independently. Never forward either to the
            # already-started filesystem/DB commit by awaiting it unshielded.
            with anyio.CancelScope(shield=True):
                await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        if not task.cancelled() and (error := task.exception()) is not None:
            logging.getLogger("uvicorn").error("Durable task failed after disconnect (%s)", type(error).__name__)
        raise asyncio.CancelledError
    return task.result()


async def finish_durable(coro):
    return await await_durable_task(asyncio.create_task(coro))
