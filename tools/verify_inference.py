"""Exercise the real panel over loopback with 1–3 local, pinned GGUFs. Never downloads weights."""
import argparse
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tracegraph import assistant, service


def endpoint(engine, grammar, chat=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "-1"))
            if self.path != "/v1/chat/completions" or not 0 < size <= 4096:
                return self.send_error(400)
            request = json.loads(self.rfile.read(size))
            system, user = request["messages"]
            data = json.loads(user["content"])
            if set(data) != {"relationships", "candidates", "unresolved", "events", "topic"}:
                return self.send_error(400)
            prompt = (system["content"] + '\nKeep the input topic. Example: {"topic":"file","events":3}\n'
                      '{"topic":"file","priority":"chronological"}\n' + user["content"] + "\n")
            if chat:
                result = engine.create_chat_completion(messages=[system,user], grammar=grammar,
                    temperature=0, max_tokens=72, seed=9216)
                result["choices"][0]["text"] = result["choices"][0]["message"]["content"]
            else:
                result = engine.create_completion(prompt, grammar=grammar, temperature=0, max_tokens=72, seed=9216)
            body = json.dumps(dict(choices=[dict(message=dict(content=result["choices"][0]["text"]))],
                                   usage=result["usage"])).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
    return Handler


def run(weights,chat):
    import llama_cpp
    schema = {"type":"object", "properties":{
        "topic":{"type":"string","enum":list(assistant.EXAMPLES)},
        "priority":{"type":"string","enum":list(assistant.PRIORITIES)}},
        "required":["topic","priority"],"additionalProperties":False}
    env, specs, pins = {}, [], []
    with ExitStack() as stack:
        home = Path(stack.enter_context(TemporaryDirectory()))
        for i, (path, pin) in enumerate(weights):
            with open(path, "rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != pin:
                    raise ValueError("digest mismatch")
            start = time.monotonic()
            engine = llama_cpp.Llama(model_path=path,n_gpu_layers=0,n_threads=2,n_threads_batch=2,n_ctx=1024,seed=9216,verbose=False)
            stack.callback(engine.close)
            pins.append(dict(sha256=pin, load_ms=round((time.monotonic()-start)*1000,1)))
            grammar = llama_cpp.LlamaGrammar.from_json_schema(json.dumps(schema), verbose=False)
            server = stack.enter_context(HTTPServer(("127.0.0.1", 0), endpoint(engine, grammar, chat)))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            alias = ("deepseek","openai","glm")[i]
            env[f"TRACEGRAPH_{alias.upper()}_PORT"] = str(server.server_port)
            specs.append(alias+f":offline-{i}")
        env.update(TRACEGRAPH_AGENT_TIMEOUT="180",TRACEGRAPH_AGENT_MODELS=",".join(specs),TRACEGRAPH_AGENT_BYTES="8192")
        stack.enter_context(patch.dict(os.environ, env))
        info = service.dispatch(home,"demo",{})
        base = dict(case_id=info["case_id"])
        trace = service.dispatch(home,"trace",dict(base,seed=info["seed"],max_hops=7))
        stats = []
        for question in ("timeline","network","missing evidence"):
            start = time.monotonic()
            panel = service.dispatch(home,"insight",dict(base,run_id=trace["run_id"],section="panel",
                question=question,masked=False,model=True))["panel"]
            stats.append(dict(topic=panel["topic"], verified=panel["verified"],
                              elapsed_ms=round((time.monotonic()-start)*1000,2),
                              providers=panel["retrieval"]["providers"]))
        print(json.dumps(dict(chat=chat,llama_cpp=llama_cpp.__version__, weights=pins, trials=stats), indent=2))
        if not all(len(row["providers"])==len(weights) and row["verified"] and
                   all(p["output_tokens"] for p in row["providers"]) for row in stats):
            raise SystemExit("Missing inference or evidence check")


if __name__=="__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--weight", nargs=2, action="append", metavar=("GGUF","SHA256"), required=True)
    parser.add_argument("--chat", action="store_true")
    args = parser.parse_args()
    if len(args.weight)>3:
        parser.error("use up to three weights")
    run(args.weight,args.chat)
