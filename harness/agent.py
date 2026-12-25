"""A small agent harness, built step by step. The tools are in tools.py.

Step 1: a chat loop in the terminal.
Step 2: one tool (read_file) and the agent loop.
Step 3: finding files (list_files, search_files) and reading long files in parts.

    $env:LLM_API_KEY = "<a key from the portal>"
    python harness\\agent.py            # agent mode
    python harness\\agent.py coding     # any mode in gateway\\modes.json
"""
import json
import os
import sys
import urllib.error
import urllib.request

import tools

URL = os.environ.get("LLM_URL", "http://127.0.0.1:8001") + "/v1/chat/completions"
KEY = os.environ.get("LLM_API_KEY", "")
CONTEXT = 8192  # num_ctx of the agent mode in gateway\modes.json


def open_request(body):
    request = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    return urllib.request.urlopen(request, timeout=300)


def ask_once(mode, prompt):
    """One reply to one prompt, with no history and no tools. Used for summarising."""
    body = {"model": mode, "messages": [{"role": "user", "content": prompt}], "max_tokens": 700}
    with open_request(body) as response:
        return json.load(response)["choices"][0]["message"].get("content") or ""


# --- Talking to the model ------------------------------------------------

def ask(mode, messages):
    """Send the conversation and the tool descriptions to the model.
    Yields ("text", piece), ("tool_call", call) and ("usage", token counts)."""
    body = {"model": mode, "messages": messages, "tools": tools.TOOLS, "stream": True,
            "stream_options": {"include_usage": True}}
    with open_request(body) as response:
        # A streamed reply is a series of lines that look like: data: {...json...}
        for raw in response:
            line = raw.decode().strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                return
            event = json.loads(data)
            if "error" in event:
                raise RuntimeError(event["error"]["message"])
            if event.get("usage"):
                yield "usage", event["usage"]
            for choice in event.get("choices", []):
                delta = choice["delta"]
                if delta.get("content"):
                    yield "text", delta["content"]
                # Our gateway sends each tool call whole. Some providers send it in pieces.
                for call in delta.get("tool_calls", []):
                    yield "tool_call", {"id": call["id"], "type": "function",
                                        "function": call["function"]}


# --- The agent loop ------------------------------------------------------

def run_turn(mode, messages):
    """Call the model until it answers without asking for a tool."""
    for _ in range(tools.MAX_STEPS):
        tools.trim(messages, CONTEXT)
        reply, calls, usage = "", [], None
        print()
        for kind, value in ask(mode, messages):
            if kind == "text":
                reply += value
                print(value, end="", flush=True)
            elif kind == "tool_call":
                calls.append(value)
            else:
                usage = value
        if usage:
            print(f"\n[sent {usage['prompt_tokens']} tokens, "
                  f"received {usage['completion_tokens']}]")

        message = {"role": "assistant", "content": reply}
        if calls:
            message["tool_calls"] = calls
        messages.append(message)

        if not calls:
            return  # a normal answer: the turn is over
        for call in calls:
            print(f"\n[tool] {call['function']['name']} {call['function']['arguments']}")
            result = tools.run(call, lambda prompt: ask_once(mode, prompt), print)
            print(f"[tool] returned {len(result)} characters")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})
        # ...and go round again, so the model can read the results.
    print(f"[stopped after {tools.MAX_STEPS} steps]")


def main():
    if not KEY:
        sys.exit("Set LLM_API_KEY to a key from the portal first.")
    mode = sys.argv[1] if len(sys.argv) > 1 else "agent"

    # This list is the model's entire memory. It keeps nothing between requests,
    # so we send the whole list every time.
    messages = [{"role": "system", "content": tools.SYSTEM}]

    print(f"Mode: {mode}. Folder: {tools.ROOT}")
    print("/history shows what is sent, /clear forgets, /exit quits.")
    while True:
        try:
            text = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not text:
            continue
        if text == "/exit":
            break
        if text == "/clear":
            del messages[1:]  # keep the system prompt
            print("Conversation cleared.")
            continue
        if text == "/history":
            print(json.dumps(messages, indent=2))
            continue

        start = len(messages)
        messages.append({"role": "user", "content": text})
        try:
            run_turn(mode, messages)
            continue
        except KeyboardInterrupt:
            print(" [stopped]")
        except urllib.error.HTTPError as e:
            print("Gateway refused:", e.read().decode())
        except (OSError, RuntimeError) as e:
            print("Error:", e)
        del messages[start:]  # forget the unfinished turn, so history stays valid


if __name__ == "__main__":
    main()
