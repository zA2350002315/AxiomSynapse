import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from app.models.llm_registry import _adapter_for_entry
from synapse_agent import OpenAICompatibleAdapter


def test_responses_registration_selects_responses_protocol():
    adapter = _adapter_for_entry({"provider": "demo", "model": "example"},
                                 {"demo": {"base_url": "https://example.invalid/v1", "wire_api": "responses"}})
    assert isinstance(adapter, OpenAICompatibleAdapter)
    assert adapter._litellm_model() == "openai/responses/example"


def test_responses_runtime_uses_responses_endpoint(monkeypatch):
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            response = {"id": "resp_test", "object": "response", "created_at": 1,
                        "model": "example", "status": "completed", "output": [{"type": "message",
                        "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": "hello", "annotations": []}]}],
                        "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}}
            raw = json.dumps(response).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        adapter = _adapter_for_entry({"provider": "demo", "model": "example"},
            {"demo": {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "wire_api": "responses", "api_key": "local-test"}})
        raw = adapter._post(adapter._build_payload([{"role": "user", "content": "hi"}], {}, stream=False))
        assert calls[0][0] == "/v1/responses"
        assert raw["choices"][0]["message"]["content"] == "hello"
    finally:
        server.shutdown(); server.server_close()


def test_responses_roundtrips_function_call_and_result(monkeypatch):
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            output = ([{"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "lookup",
                        "arguments": '{"q":"x"}', "status": "completed"}] if len(calls) == 1 else
                      [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                        "content": [{"type": "output_text", "text": "done", "annotations": []}]}])
            payload = {"id": "resp_test", "object": "response", "created_at": 1, "model": "example",
                       "status": "completed", "output": output,
                       "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}}
            raw = json.dumps(payload).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        adapter = _adapter_for_entry({"provider": "demo", "model": "example"},
            {"demo": {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "wire_api": "responses", "api_key": "test"}})
        messages = [{"role": "user", "content": "hi"}]
        tools = [{"type": "function", "function": {"name": "lookup", "description": "lookup", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]
        first = adapter._post(adapter._build_payload(messages, {"tools": tools}, stream=False))
        assistant = first["choices"][0]["message"]
        assert assistant["tool_calls"][0]["function"]["name"] == "lookup"
        messages += [assistant, {"role": "tool", "tool_call_id": assistant["tool_calls"][0]["id"], "content": "found"}]
        second = adapter._post(adapter._build_payload(messages, {"tools": tools}, stream=False))
        assert second["choices"][0]["message"]["content"] == "done"
        assert all(path == "/v1/responses" for path, _ in calls)
        assert any(item.get("type") == "function_call_output" and item.get("call_id") == assistant["tool_calls"][0]["id"] for item in calls[1][1]["input"]), calls[1][1]["input"]
    finally:
        server.shutdown(); server.server_close()


def test_responses_stream_delivers_text_from_responses_endpoint(monkeypatch):
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, body))
            completed = {"id": "resp_test", "object": "response", "created_at": 1, "model": "gpt-4.1", "status": "completed", "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant", "content": [{"type": "output_text", "text": "hello", "annotations": []}]}], "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}}
            events = [{"type": "response.created", "response": {**completed, "status": "in_progress", "output": []}},
                      {"type": "response.output_text.delta", "item_id": "msg_1", "output_index": 0, "content_index": 0, "delta": "hello"},
                      {"type": "response.completed", "response": completed}]
            raw = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()
            self.send_response(200); self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        adapter = _adapter_for_entry({"provider": "demo", "model": "gpt-4.1"},
            {"demo": {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "wire_api": "responses", "api_key": "test"}})
        tokens = []
        result = adapter._stream_post(adapter._build_payload([{"role": "user", "content": "hi"}], {}, stream=True), tokens.append)
        assert calls[0][0] == "/v1/responses" and calls[0][1]["stream"] is True
        assert result["content"] == "hello" and ''.join(tokens) == "hello"
    finally:
        server.shutdown(); server.server_close()


def test_responses_stream_preserves_tool_call(monkeypatch):
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args): pass
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            item = {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "lookup", "arguments": "", "status": "in_progress"}
            completed_item = {**item, "arguments": '{"q":"x"}', "status": "completed"}
            response = {"id": "resp_test", "object": "response", "created_at": 1, "model": "gpt-4.1", "status": "completed", "output": [completed_item], "usage": {"input_tokens": 3, "output_tokens": 1, "total_tokens": 4}}
            events = [{"type": "response.created", "response": {**response, "status": "in_progress", "output": []}},
                      {"type": "response.output_item.added", "output_index": 0, "item": item},
                      {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 0, "delta": '{"q":"x"}'},
                      {"type": "response.output_item.done", "output_index": 0, "item": completed_item},
                      {"type": "response.completed", "response": response}]
            raw = ''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n' for e in events).encode()
            self.send_response(200); self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        adapter = _adapter_for_entry({"provider": "demo", "model": "gpt-4.1"},
            {"demo": {"base_url": f"http://127.0.0.1:{server.server_port}/v1", "wire_api": "responses", "api_key": "test"}})
        tools = [{"type": "function", "function": {"name": "lookup", "description": "lookup", "parameters": {"type": "object", "properties": {"q": {"type": "string"}}}}}]
        result = adapter._stream_post(adapter._build_payload([{"role": "user", "content": "hi"}], {"tools": tools}, stream=True), None)
        call = result["tool_calls"][0]
        assert call["function"]["name"] == "lookup"
        assert json.loads(call["function"]["arguments"]) == {"q": "x"}
        assert call["id"]
    finally:
        server.shutdown(); server.server_close()
