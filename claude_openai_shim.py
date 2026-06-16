# claude_openai_shim.py
# OpenAI Chat Completions  <->  Anthropic Messages 翻译层
# 让 AI_StackChan_Ex 以为在调 ChatGPT，实际调用 Claude
#
# 运行：
#   pip install flask requests
#   python claude_openai_shim.py        # 监听 0.0.0.0:8787
# 建议前面套 HTTPS 反代（Caddy / nginx），固件用 https://你的域名/v1/chat/completions

import json
import time
import requests
from flask import Flask, request, Response

# ---- 上游 Claude（复用你已跑通的中转站）----
ANTHROPIC_BASE     = "http://124.222.217.100/cch"
ANTHROPIC_PATH     = "/v1/messages"
ANTHROPIC_KEY      = "sk-fc67129eb6f83d5061efdf4df78a5294"          # x-api-key 的值
ANTHROPIC_VERSION  = "2023-06-01"
USER_AGENT         = "claude-cli/2.1.158 (external, cli)"
CLAUDE_MODEL       = "claude-opus-4-8"         # 想更快更省可换 claude-haiku-4-5
DEFAULT_MAX_TOKENS = 1024

app = Flask(__name__)


def to_anthropic(openai_body):
    system_parts = []
    msgs = []
    for m in openai_body.get("messages", []):
        role = m.get("role")
        content = m.get("content", "")
        if isinstance(content, list):  # 多模态数组只取文本
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        if role == "system":
            system_parts.append(content)
        elif role in ("user", "assistant"):
            msgs.append({"role": role, "content": content})
    body = {
        "model": CLAUDE_MODEL,
        "max_tokens": int(openai_body.get("max_tokens") or DEFAULT_MAX_TOKENS),
        "messages": msgs or [{"role": "user", "content": ""}],
    }
    if system_parts:
        body["system"] = "\n".join(system_parts)
    return body


def call_claude(anthropic_body):
    headers = {
        "x-api-key": ANTHROPIC_KEY,
        "User-Agent": USER_AGENT,
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }
    r = requests.post(ANTHROPIC_BASE + ANTHROPIC_PATH,
                      headers=headers, json=anthropic_body, timeout=60)
    r.raise_for_status()
    data = r.json()
    text = "".join(b.get("text", "") for b in data.get("content", [])
                   if b.get("type") == "text")
    stop = data.get("stop_reason", "end_turn")
    finish = "length" if stop == "max_tokens" else "stop"
    return text, finish, data.get("usage", {})


def openai_full(text, finish, usage, model):
    return {
        "id": "chatcmpl-shim",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{
            "index": 0,
            "message": {"role": "assistant", "content": text},
            "finish_reason": finish,
        }],
        "usage": {
            "prompt_tokens": usage.get("input_tokens", 0),
            "completion_tokens": usage.get("output_tokens", 0),
            "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
        },
    }


@app.route("/v1/chat/completions", methods=["POST"])
def chat():
    openai_body = request.get_json(force=True)
    model = openai_body.get("model", "gpt-3.5-turbo")
    stream = bool(openai_body.get("stream"))
    try:
        text, finish, usage = call_claude(to_anthropic(openai_body))
    except Exception as e:
        return {"error": {"message": str(e)}}, 502

    if not stream:
        return openai_full(text, finish, usage, model)

    # 伪流式：一次拿全文，再按 OpenAI SSE 分块吐出（固件若用 stream:true 也兼容）
    def gen():
        base = {"id": "chatcmpl-shim", "object": "chat.completion.chunk",
                "created": int(time.time()), "model": model}
        first = dict(base, choices=[{"index": 0, "delta": {"role": "assistant"},
                                     "finish_reason": None}])
        yield "data: " + json.dumps(first) + "\n\n"
        body = dict(base, choices=[{"index": 0, "delta": {"content": text},
                                    "finish_reason": None}])
        yield "data: " + json.dumps(body) + "\n\n"
        last = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": finish}])
        yield "data: " + json.dumps(last) + "\n\n"
        yield "data: [DONE]\n\n"
    return Response(gen(), mimetype="text/event-stream")


@app.route("/v1/models", methods=["GET"])
def models():  # 有些固件会先查模型列表，给个占位
    return {"object": "list", "data": [{"id": "gpt-3.5-turbo", "object": "model"}]}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8787)
