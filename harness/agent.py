"""A small agent harness, built step by step.

Step 1: a chat loop in the terminal.
Step 2: one tool (read_file) and the agent loop.

    $env:LLM_API_KEY = "<a key from the portal>"
    python harness\\agent.py            # agent mode
    python harness\\agent.py coding     # any mode in gateway\\modes.json
"""
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

URL = os.environ.get("LLM_URL", "http://127.0.0.1:8001") + "/v1/chat/completions"
KEY = os.environ.get("LLM_API_KEY", "")
ROOT = Path.cwd().resolve()  # the tools may only look inside this folder
MAX_FILE_CHARS = 8000  # about 2000 tokens; a whole big file would fill the context
MAX_STEPS = 10  # model calls per question, so a confused model cannot loop forever
SYSTEM = ("You are a coding assistant working in the user's project folder. "
          "Use the read_file tool to look at files. Never guess what a file contains. "
          "Be concise.")


# --- Tools ---------------------------------------------------------------
# A tool is two things: a Python function, and a description the model reads.

def read_file(path):
    target = (ROOT / path).resolve()  # resolve() removes any ".." tricks
    if not target.is_relative_to(ROOT):
        return "Error: that path is outside the project folder."
    if target.name.startswith(".env") and target.name != ".env.example":
        return "Error: this file holds secrets and may not be read."
    if not target.is_file():
        return f"Error: no file at {path}"
    text = target.read_text(encoding="utf-8", errors="replace")
    if len(text) > MAX_FILE_CHARS:
        text = text[:MAX_FILE_CHARS] + "\n[file cut off here, it is longer]"
    return text


FUNCTIONS = {"read_file": read_file}

TOOLS = [{
    "type": "function",
    "function": {
        "name": "read_file",
        "description": "Read a text file in the project folder.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "Path relative to the project folder, e.g. README.md"}},
            "required": ["path"],
        },
    },
}]


def run_tool(call):
    """Run what the model asked for. Errors go back to the model as text,
    so it can correct itself instead of crashing the harness."""
    name, arguments = call["function"]["name"], call["function"]["arguments"]
    print(f"\n[tool] {name} {arguments}")
    if name not in FUNCTIONS:
        return f"Error: there is no tool called {name}"
    try:
        result = FUNCTIONS[name](**json.loads(arguments))
    except Exception as e:
        result = f"Error: {e}"
    print(f"[tool] returned {len(result)} characters")
    return result


# --- Talking to the model ------------------------------------------------

def ask(mode, messages):
    """Send the conversation and the tool descriptions to the model.
    Yields ("text", piece), ("tool_call", call) and ("usage", token counts)."""
    body = {"model": mode, "messages": messages, "tools": TOOLS, "stream": True,
            "stream_options": {"include_usage": True}}
    request = urllib.request.Request(URL, json.dumps(body).encode(), {
        "Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=300) as response:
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
    for _ in range(MAX_STEPS):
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
            messages.append({"role": "tool", "tool_call_id": call["id"],
                             "content": run_tool(call)})
        # ...and go round again, so the model can read the results.
    print(f"[stopped after {MAX_STEPS} steps]")


def main():
    if not KEY:
        sys.exit("Set LLM_API_KEY to a key from the portal first.")
    mode = sys.argv[1] if len(sys.argv) > 1 else "agent"

    # This list is the model's entire memory. It keeps nothing between requests,
    # so we send the whole list every time.
    messages = [{"role": "system", "content": SYSTEM}]

    print(f"Mode: {mode}. Folder: {ROOT}")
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
