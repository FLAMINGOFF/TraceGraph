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


# Paired synthetic questions, written before evaluation. Only the question
# string is sent to each model. The reference label is used after inference.
QUESTIONS = (
    ("timeline", "Arrange the events from earliest to latest.", "请按发生的先后顺序整理时间线。"),
    ("identity", "Which accounts logged in?", "哪些账户有登录记录？"),
    ("file", "Which documents were overwritten?", "哪些文件被覆盖了？"),
    ("network", "Which machines exchanged traffic?", "哪些主机有网络通信？"),
    ("process", "List the parent and child processes.", "列出父子进程的关系。"),
    ("gap", "Which evidence is still missing?", "还缺少哪些证据？"),
    ("review", "Which alerts should an analyst review?", "哪些告警需要复核？"),
    ("cause", "Trace this change to its upstream inputs.", "追溯这条观测的上游输入。"),
    ("impact", "What downstream changes were observed?", "这条观测之后有哪些下游影响？"),
)


def questions(pins):
    from tracegraph.insight_agent import _advice, _plan
    from collections import Counter
    totals=[Counter() for _ in range(1+len(pins))]
    rows=[]
    for expected,en,zh in QUESTIONS:
        for language,question in (("en",en),("zh",zh)):
            checks,_=_advice(question,True,_plan(question)[0],lambda:False,[])
            predictions=[item.get("topic") for item in checks]
            if len(predictions)!=len(totals):
                raise ValueError("Missing provider")
            for count,topic in zip(totals,predictions):
                count["matched" if topic==expected else "missing" if topic is None else "different"]+=1
            rows.append(dict(language=language,expected=expected,predictions=predictions))
    print(json.dumps(dict(providers=["rules"]+[x["sha256"] for x in pins],
                          totals=totals,trials=rows),indent=2))
    if any(t["missing"] for t in totals):
        raise SystemExit("Incomplete inference")


def endpoint(engine, grammar, chat=False, blind=False, council=False):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "-1"))
            if self.path != "/v1/chat/completions" or not 0 < size <= 4096:
                return self.send_error(400)
            request = json.loads(self.rfile.read(size))
            system, user = request["messages"]
            if council:
                data = json.loads(user["content"])
                if set(data) != {"role", "topic", "events", "unresolved", "concern", "state"}:
                    return self.send_error(400)
            elif blind:
                if user["content"] not in {q for _,a,b in QUESTIONS for q in (a,b)}:
                    return self.send_error(400)
            else:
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


def run(weights,chat,blind=False,council=False,gpu=False):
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
            engine = llama_cpp.Llama(model_path=path,n_gpu_layers=-1 if gpu else 0,n_threads=2,n_threads_batch=2,n_ctx=1024,seed=9216,verbose=False)
            stack.callback(engine.close)
            pins.append(dict(sha256=pin, load_ms=round((time.monotonic()-start)*1000,1)))
            grammar = llama_cpp.LlamaGrammar.from_json_schema(json.dumps(schema), verbose=False)
            server = stack.enter_context(HTTPServer(("127.0.0.1", 0), endpoint(engine, grammar, chat, blind, council)))
            Thread(target=server.serve_forever, daemon=True).start()
            stack.callback(server.shutdown)
            alias = ("deepseek","openai","glm")[i]
            env[f"TRACEGRAPH_{alias.upper()}_PORT"] = str(server.server_port)
            specs.append(alias+f":offline-{i}")
        env.update(TRACEGRAPH_AGENT_TIMEOUT="180",TRACEGRAPH_AGENT_MODELS=",".join(specs),TRACEGRAPH_AGENT_BYTES="8192")
        stack.enter_context(patch.dict(os.environ, env))
        if blind:
            return questions(pins)
        info = service.dispatch(home,"demo",{})
        base = dict(case_id=info["case_id"])
        trace = service.dispatch(home,"trace",dict(base,seed=info["seed"],max_hops=7))
        if council:
            report = service.dispatch(home, "v7", dict(base,run_id=trace["run_id"], section="council",
                                      action="review", masked=False, model=True))
            trials = [dict(role=item["role"], providers=item["providers"], agreed=item["agreed"],
                           verified=item["verified"], refs=len(item["refs"])) for item in report["roles"]]
            print(json.dumps(dict(backend=llama_cpp.__version__, gpu_requested=gpu, weights=pins,
                                  trials=trials, checks=report["checks"]),indent=2))
            if len(trials)!=6 or not all(len(t["providers"]) == len(weights) and
                    all(v["output_tokens"] for v in t["providers"]) and t["verified"]==t["refs"] for t in trials):
                raise SystemExit("Incomplete council")
            return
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
    parser.add_argument("--questions", action="store_true", help="classify 18 fixed questions without hints")
    parser.add_argument("--council", action="store_true", help="six independent aggregate-only prompts")
    parser.add_argument("--gpu", action="store_true", help="request layer offload on a compatible build")
    args = parser.parse_args()
    if args.council and args.questions:
        parser.error("choose one benchmark")
    if len(args.weight)>3:
        parser.error("use up to three weights")
    run(args.weight,args.chat or args.questions or args.council,args.questions,args.council,args.gpu)
