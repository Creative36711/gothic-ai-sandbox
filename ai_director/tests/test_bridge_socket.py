"""Сквозной контракт Python-моста с маленьким WS-клиентом, без игры и LLM."""
from __future__ import annotations

import pathlib
import tempfile
import unittest

from ai_director.bridge import serve
from ai_director.director import Director
from ai_director.llm import LlmReply, ScriptedLlm
from ai_director.memory import HashingEmbedder, Memory
from ai_director.simulator import seed
from ai_director.tts import TtsEngine
from ai_director.worldstate import WorldStateStore
from tools.ws_smoke import WsClient


class TestBridgeSocket(unittest.TestCase):
    def test_disconnect_result_reconciliation_and_duplicate_ack(self):
        with tempfile.TemporaryDirectory() as temp:
            root = pathlib.Path(temp)
            store = WorldStateStore(root / "world.sqlite3")
            seed(store)
            memory = Memory(store, HashingEmbedder(dim=64))
            client = ScriptedLlm([LlmReply(tool_calls=[{
                "id": "a", "function": {"name": "npc_say", "arguments": {
                    "npc_id": "NPC:2211", "text": "Привет."}}}])])
            director = Director(store, memory, client)
            server = serve(store, director, TtsEngine(cache_dir=root / "tts"), memory,
                           host="127.0.0.1", port=0, navigation_dir=root)
            port = server.server_address[1]
            hello = {"type": "hello", "profile_id": "profile", "capabilities": ["npc_say"]}
            first = second = None
            try:
                first = WsClient("127.0.0.1", port)
                first.send(hello)
                self.assertEqual(first.recv()["pending_cmd_ids"], [])
                first.send({"type": "event", "kind": "npc_focus", "world_name": "WORLD.ZEN",
                            "npc_id": "NPC:2211"})
                batch = first.recv()
                self.assertEqual(batch["type"], "commands")
                cmd_id = batch["commands"][0]["cmd_id"]
                self.assertEqual(store.recent_dialogues("NPC:2211"), [])
                first.close()
                first = None

                second = WsClient("127.0.0.1", port)
                second.send(hello)
                self.assertEqual(second.recv()["pending_cmd_ids"], [cmd_id])
                second.send({"type": "command_result", "cmd_id": cmd_id, "status": "ok"})
                line = second.recv()
                self.assertEqual((line["type"], line["cmd_id"]), ("dialog_line", cmd_id))
                second.send({"type": "command_result", "cmd_id": cmd_id, "status": "ok"})
                # Следующий запрос и ответ показывают, что дубликат не выдал ещё одну реплику.
                second.send({"type": "world_snapshot", "seq": 2, "world_name": "WORLD.ZEN"})
                self.assertEqual(second.recv(), {"type": "ack", "seq": 2})
                self.assertEqual(len(store.recent_dialogues("NPC:2211")), 1)
                self.assertEqual(store.pending_commands("profile"), [])
            finally:
                if first:
                    first.close()
                if second:
                    second.close()
                server.shutdown()
                server.server_close()
                store.close()


if __name__ == "__main__":
    unittest.main()
