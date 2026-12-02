"""A loopback TCP forwarder that counts only connections using the Windows proxy."""
import asyncio
from concurrent.futures import Future
import socket
import threading


class MeteredListener:
    def __init__(self, target):
        self.target = target
        self.uploaded = self.downloaded = 0
        self._ready = Future()
        self._thread = threading.Thread(target=self._run, name="system-proxy-traffic", daemon=True)
        self._thread.start()
        try:
            self.port = self._ready.result(timeout=5)
        except TimeoutError:
            self._ready.cancel()
            raise

    def _run(self):
        try:
            asyncio.run(self._serve())
        except Exception as error:
            if not self._ready.done():
                self._ready.set_exception(error)

    async def _serve(self):
        self._loop = asyncio.get_running_loop()
        self._stopped = asyncio.Event()
        sock = socket.socket()
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            sock.bind(("127.0.0.1", 0))
            server = await asyncio.start_server(self._forward, sock=sock)
            try:
                if self._ready.cancelled():
                    return
                self._ready.set_result(server.sockets[0].getsockname()[1])
                await self._stopped.wait()
            finally:
                # asyncio.run cancels live tunnels after _serve returns. Waiting
                # for every keep-alive connection here would deadlock shutdown.
                server.close()
        finally:
            sock.close()

    async def _copy(self, source, destination, *, upload):
        while chunk := await source.read(65536):
            destination.write(chunk)
            await destination.drain()
            if upload:
                self.uploaded += len(chunk)
            else:
                self.downloaded += len(chunk)
        destination.write_eof()

    async def _forward(self, client, to_client):
        to_proxy = None
        try:
            proxy, to_proxy = await asyncio.wait_for(asyncio.open_connection(*self.target), timeout=10)
            async with asyncio.TaskGroup() as group:
                group.create_task(self._copy(client, to_proxy, upload=True))
                group.create_task(self._copy(proxy, to_client, upload=False))
        except* (OSError, asyncio.CancelledError):
            pass  # Peer resets and listener shutdown both close this tunnel.
        finally:
            to_client.close()
            if to_proxy:
                to_proxy.close()

    def close(self):
        if self._thread.is_alive():
            self._loop.call_soon_threadsafe(self._stopped.set)
            self._thread.join(timeout=5)
