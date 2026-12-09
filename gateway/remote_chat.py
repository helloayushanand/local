"""Chat with a remote LLM gateway from any machine. Needs only Python 3.8+, no packages.

Copy this one file to the other machine, then:

    python remote_chat.py --url https://YOUR-LAPTOP.tailnet-name.ts.net --key YOUR_KEY

or set the values once and just run `python remote_chat.py`:

    Windows PowerShell:  $env:LLM_URL = "https://..."; $env:LLM_API_KEY = "..."
    Mac / Linux:         export LLM_URL=https://...; export LLM_API_KEY=...

In the chat:  /mode NAME  switch mode   /models  list modes   /clear  new chat   /quit  exit
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def call(url, key, path, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url + path, data=data, headers={
        "Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    return urllib.request.urlopen(req, timeout=300)


def error_text(e):
    try:
        return json.loads(e.read())["error"]["message"]
    except Exception:
        return f"HTTP {e.code}"


def list_modes(url, key):
    with call(url, key, "/v1/models") as r:
        return [m["id"] for m in json.load(r)["data"] if m.get("type", "chat") == "chat"]


def stream_reply(url, key, mode, messages):
    """Print the reply as it arrives and return the full text."""
    text, thinking = "", False
    with call(url, key, "/v1/chat/completions",
              {"model": mode, "messages": messages, "stream": True}) as r:
        for raw in r:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                break
            event = json.loads(data)
            if "error" in event:
                raise RuntimeError(event["error"]["message"])
            for choice in event.get("choices", []):
                delta = choice.get("delta", {})
                if delta.get("reasoning"):  # reasoning mode: show thoughts dimmed
                    if not thinking:
                        print("\033[2m", end="")
                        thinking = True
                    print(delta["reasoning"], end="", flush=True)
                if delta.get("content"):
                    if thinking:
                        print("\033[0m\n", end="")
                        thinking = False
                    print(delta["content"], end="", flush=True)
                    text += delta["content"]
    if thinking:
        print("\033[0m", end="")
    print()
    return text


def main():
    p = argparse.ArgumentParser(description="Chat with a remote LLM gateway")
    p.add_argument("--url", default=os.environ.get("LLM_URL"), help="gateway address")
    p.add_argument("--key", default=os.environ.get("LLM_API_KEY"), help="your API key")
    p.add_argument("--mode", default="general", help="mode name (default: general)")
    args = p.parse_args()
    if not args.url or not args.key:
        sys.exit("Need --url and --key (or LLM_URL and LLM_API_KEY). See the top of this file.")
    url = args.url.rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3]

    try:
        modes = list_modes(url, args.key)
    except urllib.error.HTTPError as e:
        sys.exit(f"Server answered: {error_text(e)}")
    except OSError as e:
        sys.exit(f"Cannot reach {url}: {e}\nIs the laptop on, the gateway running, and the tunnel up?")

    mode = args.mode
    print(f"Connected to {url}\nModes: {', '.join(modes)}   (using: {mode})   /quit to exit")
    messages = []
    while True:
        try:
            user = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not user:
            continue
        if user in ("/quit", "/exit"):
            break
        if user == "/models":
            print(", ".join(modes))
            continue
        if user == "/clear":
            messages = []
            print("New chat.")
            continue
        if user.startswith("/mode"):
            name = user[5:].strip()
            if name in modes:
                mode = name
                print(f"Mode: {mode}")
            else:
                print(f"Unknown mode. Choose from: {', '.join(modes)}")
            continue

        messages.append({"role": "user", "content": user})
        print(f"{mode}> ", end="", flush=True)
        try:
            reply = stream_reply(url, args.key, mode, messages)
        except urllib.error.HTTPError as e:
            print(f"\n[{error_text(e)}]")
            messages.pop()
            continue
        except (OSError, RuntimeError) as e:
            print(f"\n[{e}]")
            messages.pop()
            continue
        messages.append({"role": "assistant", "content": reply})


if __name__ == "__main__":
    main()
