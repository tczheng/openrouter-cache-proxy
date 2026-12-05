"""Optional: check the official openai Python SDK works through the proxy (needs `pip install openai`).
Usage: python sdk_client_test.py <proxy_port>"""
import sys, json
from openai import OpenAI
port = int(sys.argv[1])
c = OpenAI(base_url="http://127.0.0.1:%d/v1" % port, api_key="sk-or-test")
tools = [{"type": "function", "function": {"name": "read_file", "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}]
msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "read it"}]
r = c.chat.completions.create(model="anthropic/claude-sonnet-5", messages=msgs, tools=tools)
print("non-stream:", r.choices[0].message.content, r.usage.prompt_tokens_details.cached_tokens)
args, name, usage = "", None, None
for ch in c.chat.completions.create(model="anthropic/claude-sonnet-5", messages=msgs, tools=tools, stream=True, extra_body={"mock_delay": 0.05}):
    if ch.usage: usage = ch.usage
    for choice in ch.choices:
        for tc in choice.delta.tool_calls or []:
            name = name or tc.function.name
            args += tc.function.arguments or ""
print("stream tool call:", name, json.loads(args), "usage cached:", usage.prompt_tokens_details.cached_tokens if usage else None)
print("models:", [m.id for m in c.models.list().data])
try:
    c.chat.completions.create(model="anthropic/ratelimit", messages=msgs, max_retries=0) if False else c.with_options(max_retries=0).chat.completions.create(model="anthropic/ratelimit", messages=msgs)
except Exception as e:
    print("error class:", type(e).__name__, getattr(e, "status_code", None))
