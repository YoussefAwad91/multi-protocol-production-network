import asyncio
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from production_gateway.links.udp_link import UdpInspectionLink  # noqa: E402


class _Receiver(asyncio.DatagramProtocol):
    def __init__(self) -> None:
        self.messages: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, _addr) -> None:
        self.messages.put_nowait(data)


class UdpInspectionLinkTests(unittest.IsolatedAsyncioTestCase):
    async def test_hello_establishes_peer_and_outbound_messages_are_delivered(self):
        events = []
        link = UdpInspectionLink(
            "B", "127.0.0.1", 0, events.append, lambda *_args: None
        )
        await link.start()
        receiver = _Receiver()
        client, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            lambda: receiver, local_addr=("127.0.0.1", 0)
        )
        try:
            gateway_addr = link._transport.get_extra_info("sockname")
            client.sendto(
                json.dumps({"v": 1, "t": "hello", "dev": "B", "ses": "B-test"}).encode(),
                gateway_addr,
            )
            for _ in range(50):
                if link.connected:
                    break
                await asyncio.sleep(0.01)
            self.assertTrue(link.connected)
            link.send_message({"v": 1, "t": "cfg", "mid": "M-test"})
            sent = await asyncio.wait_for(receiver.messages.get(), timeout=1)
            self.assertEqual(json.loads(sent)["mid"], "M-test")
            self.assertIn(("link_connected", "B", "B-test"), events)
            self.assertIn(("link_delivered", "B", "M-test"), events)
        finally:
            client.close()
            await link.stop()


if __name__ == "__main__":
    unittest.main()
