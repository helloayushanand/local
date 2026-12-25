# Local LLM workspace

Run open models on your own computer with [Ollama](https://ollama.com), and let other people use them. This repo has four parts:

- **Gateway** (`gateway/`): an OpenAI-compatible API in front of Ollama, with users, API keys, limits and usage tracking.
- **Portal** (`gateway/admin.py`): a local web page where the host adds users and creates their keys.
- **Chat app** (`app/`): a chat interface that connects to a gateway with an address and an API key. It keeps chats and memory per user, on the user's own computer. In its own window it is called [Karigar](#karigar-desktop-app-and-file-tools).
- **Harness** (`harness/`): the tools that let a model find, read and create files, used by the chat app's `agent` mode and by a small terminal agent.

Built and tried on Windows 11 with an RTX 5050 Laptop GPU (8 GB VRAM) and 16 GB RAM. The commands below are PowerShell, run from the repository root.

## How the pieces fit

```
 Host's computer (has the GPU)                      Anyone's computer
┌──────────────────────────────────────┐        ┌─────────────────────────────┐
│  Ollama  ◄──  Gateway (port 8001)  ◄─┼── API ─┤  Chat app (port 8000)       │
│  (models)     users, keys, limits    │  key   │  chats + memory saved here  │
│                  ▲                   │        │                             │
│     Portal (port 8002, local only)   │        │  Your own scripts           │
│     add users, create keys           │        │  (same address, same key)   │
└──────────────────────────────────────┘        └─────────────────────────────┘
```

The host runs Ollama, the gateway and the portal. Everyone else, including the host when using the chat, runs only the chat app and connects to the gateway with an API key.

## Which part is for me?

| You are... | Read |
|---|---|
| Someone who was **given an address and an API key** | [Using the chat app](#using-the-chat-app), then [Using the API from code](#using-the-api-from-code) |
| Wanting a **desktop window**, or a model that can **work with files** | [Karigar: desktop app and file tools](#karigar-desktop-app-and-file-tools) |
| The **host** who wants to share models | [Hosting the gateway](#hosting-the-gateway), then [Sharing it over the internet](#sharing-it-over-the-internet) |
| Looking for exact endpoints, limits and error codes | [API reference](#api-reference) |
| Something is not working | [Troubleshooting](#troubleshooting) |

## What's in the repo

| Path | What it does |
|---|---|
| `app/server.py`, `app/index.html` | The chat app: connect box, saved chats per user, mode picker, dark theme |
| `app/backend.py` | The chat app's only connection to the gateway (chat, embeddings, who-am-I) |
| `app/memory.py` | Long-term memory, per user |
| `app/context.py` | Summarises long chats so they fit the model's context window |
| `app/desktop.py`, `app/icon.py`, `install.cmd` | Karigar: the chat app in its own window, its icon, and the desktop shortcut |
| `harness/tools.py`, `harness/documents.py` | The file tools, and Word and PDF reading and writing |
| `harness/agent.py` | A terminal agent that uses the same tools, small enough to read and learn from |
| `documents/` | Uploaded and created documents. Git ignores it |
| `app/benchmark.py` | Measures load time, tokens/sec and GPU use. Talks to Ollama directly, so it needs Ollama on the same computer |
| `gateway/main.py` | The gateway (FastAPI), port 8001 |
| `gateway/keys.py` | Users, keys and usage, stored in SQLite |
| `gateway/admin.py`, `admin.html`, `login.html` | The portal, port 8002 |
| `gateway/modes.json` | The modes (named model setups) the gateway offers |
| `gateway/remote_chat.py` | A one-file terminal chat. Copy it to any computer with Python |
| `gateway/try_it.py` | A small test script that streams a reply through the gateway |
| `data/` | Created at runtime: databases and the optional saved connection. Git ignores it |

---

## Using the chat app

For people who were given a gateway address and an API key.

### What you need

- Python 3.9 or newer. For plain chat in a browser there is nothing to install. The desktop window and Word or PDF files need a few packages: see [Karigar](#karigar-desktop-app-and-file-tools).
- The **gateway address** and your **API key** (it starts with `llm-`). The host gives you both.

### Start it

```powershell
python app\server.py
```

Open http://127.0.0.1:8000 in your browser. Keep the terminal open while you use it. Press Ctrl+C in the terminal to stop it.

### Connect

The first time, a box asks for two things:

| Field | What to enter |
|---|---|
| Gateway address | The address you were given, for example `https://name.tailnet.ts.net`. If the gateway runs on this same computer: `http://127.0.0.1:8001`. Do not add `/v1` or any path |
| API key | Your key, starting with `llm-` |

"Remember on this computer" saves the address and key in `data/connection.json` so you skip this box next time. The key is stored as plain text, so tick it only on a computer you trust. Without it, you connect again each time you start the app.

Plain `http://` is accepted only for localhost, your home or office network, and Tailscale addresses. Any address on the open internet must start with `https://`, so your key is encrypted on the way.

### Using it

- **Mode menu:** the modes the gateway offers, such as `general`, `coding`, `reasoning`, `fast`. Each is a different model or setup. The host decides which exist.
- **Thinking:** shows the model's reasoning before the answer, for models that support it. It is off by default.
- **Chats:** one list per user. Your chats are saved on your computer in `data/chats.db`. If a second person connects with their own key on the same computer, they see their own list, not yours.
- **Memory (sidebar):** facts the app has learned about you, such as your name or preferences. You can add your own ("Remember that...") and delete any entry. Details are in [Memory](#memory).
- **Context meter:** how full the model's window is. See [Long chats](#long-chats).
- **Use from code:** shows copy-ready Python and curl examples with your gateway address already filled in.
- **Disconnect:** forgets the key and shows the connect box again. Your chats stay on your computer and come back when you reconnect as the same user.

### Memory

After each reply, the model reads your message and decides whether to add, update or delete a memory. It is told to save only lasting facts about you, your preferences and your projects, and to skip questions, one-off tasks, small talk and secrets.

- Memories of kind `identity` and `preference` are sent with every message (the newest 20).
- Other kinds (`project`, `other`) are sent only when they are similar to your message. Similarity is measured with an embedding model, using the top 5 matches above a score of 0.55. That threshold is an untested starting value.
- Updating a memory keeps the old version inactive rather than overwriting it. Deleting one in the sidebar removes it and its older versions for good.
- Small models miss facts and sometimes save wrong ones. Check the list now and then.
- Each message makes several gateway requests (memory lookup, the reply, the memory update). They all count against your key's per-minute limit. Your next message waits until the memory update finishes.

### Long chats

Every mode has a context window (`num_ctx` in `gateway/modes.json`). When a chat uses more than about 70% of it, older messages are replaced by a short running summary in what the model receives. The newest 4 messages are always sent word for word. Your original messages stay in the database and on screen. A note in the chat marks where the summary begins.

### Where your data is

| File | Contents |
|---|---|
| `data/chats.db` | Your chats, summaries and memories, unencrypted |
| `data/connection.json` | Address and key, only if you ticked "Remember" |

To start over, stop the app and delete the file. To back up, copy `data/chats.db`.

---

## Karigar: desktop app and file tools

Karigar is the chat app in its own window. It has been set up and tried on Windows only.

### Set it up

With [uv](https://docs.astral.sh/uv/) installed, run this once from the repository root:

```powershell
uv venv --python 3.12
uv pip install pywebview -r harness\requirements.txt
```

If you host the gateway, you already have `.venv`, so skip the first line. Then double-click `install.cmd` to put a **Karigar** icon on your desktop.

On the host's computer, where `ollama\ollama.exe` is inside this folder, opening Karigar also starts Ollama and the gateway if they are not running. A gateway that Karigar started stops when you close the window, so start it by hand if other people need it. On every other computer Karigar starts neither, and connects to the address you enter.

If Karigar does not open, look in `data\desktop.log`.

### Working with files

Choose the **`agent`** mode. It is the only mode that can use files, and the host's gateway must offer it. The model can then:

| Ask it to... | Tool it uses |
|---|---|
| Show what is in a folder | `list_files` |
| Find where something is mentioned | `search_files` |
| Read a file, long ones in parts | `read_file` |
| Summarise a whole file | `summarize_file` |
| Create a `.docx`, `.pdf`, `.md` or `.txt` file | `create_document` |

Each tool call is shown above the answer; click it to see what the model was given.

- **Upload:** the 📎 button takes `.docx`, `.pdf`, `.txt`, `.md` and `.csv` files up to 20 MB, saves them in `documents\` and switches to `agent` mode.
- **Preview:** a created document opens in a side panel. **Open file** opens it in Word or your PDF viewer.
- **Saved files:** nothing is ever overwritten; a second `report.docx` becomes `report-2.docx`. Deleting a chat does not delete its files.

### What the model can see

The tools can read files anywhere in this repository folder, except `data/`, `.env`, `.git`, `.venv`, `models/`, `ollama/`, `node_modules/` and `__pycache__/`. They cannot read outside it. Whatever the model reads is sent to the gateway, so **the host can see it**. The only thing the model can write is a new file in `documents/`.

### Limits

- Scanned PDFs and images cannot be read, and neither can old `.doc` files.
- Created documents have headings, lists and paragraphs, but no tables, images or styling. A reply is at most 2048 tokens, so they are short.
- Created PDFs may not show Hindi and other non-Latin scripts.
- Tool results are not saved with the chat, so a follow-up question may read the file again.
- Summarising a long file makes up to 13 requests, which count against your key's per-minute limit. Very long files are only partly summarised, and the summary says so.
- Search matches words, not meaning.

### Terminal agent

The same tools work in a terminal (document tools need the packages above):

```powershell
$env:LLM_API_KEY = "llm-your-key"
python harness\agent.py
```

It connects to `http://127.0.0.1:8001`; set `$env:LLM_URL` for another address.

---

## Using the API from code

You can use the same address and key from your own scripts. The gateway speaks the OpenAI API, so most tools that support an "OpenAI-compatible provider" work.

| Setting | Value |
|---|---|
| Base URL | Your address plus `/v1`, for example `https://name.tailnet.ts.net/v1` |
| API key | Your key |
| Model | A mode name, such as `general` |

Keep the key out of your code. Put it in an environment variable:

```powershell
$env:LLM_API_KEY = "llm-your-key"        # PowerShell (this window only)
```
```bash
export LLM_API_KEY="llm-your-key"        # macOS / Linux
```

### Python with the OpenAI library

```powershell
pip install openai
```

```python
import os
from openai import OpenAI

client = OpenAI(base_url="https://YOUR-ADDRESS/v1", api_key=os.environ["LLM_API_KEY"])

# One complete reply
reply = client.chat.completions.create(
    model="general",
    messages=[{"role": "user", "content": "Explain recursion in two sentences."}],
)
print(reply.choices[0].message.content)

# Streaming
for chunk in client.chat.completions.create(
        model="coding", stream=True,
        messages=[{"role": "user", "content": "Write a binary search in Python."}]):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
```

### Python with no packages

```python
import json, os, urllib.request

request = urllib.request.Request(
    "https://YOUR-ADDRESS/v1/chat/completions",
    json.dumps({"model": "general", "messages": [{"role": "user", "content": "Hello"}]}).encode(),
    {"Authorization": "Bearer " + os.environ["LLM_API_KEY"], "Content-Type": "application/json"},
)
print(json.load(urllib.request.urlopen(request))["choices"][0]["message"]["content"])
```

### curl (macOS, Linux, Git Bash)

```bash
curl https://YOUR-ADDRESS/v1/chat/completions \
  -H "Authorization: Bearer $LLM_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "general", "messages": [{"role": "user", "content": "Hello"}]}'
```

In Windows PowerShell, `curl` is an alias for another command. Use the Python examples, or `curl.exe`.

### Structured output

Ask for JSON that follows a schema:

```python
reply = client.chat.completions.create(
    model="extract",
    messages=[{"role": "user", "content": "Ana, 31, lives in Pune."}],
    response_format={"type": "json_schema", "json_schema": {"name": "person", "schema": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "age": {"type": "integer"}, "city": {"type": "string"}},
        "required": ["name", "age", "city"]}}},
)
```

### Terminal chat on any computer

`gateway/remote_chat.py` is a single file with no dependencies. Copy it to any computer with Python 3.8 or newer:

```powershell
python remote_chat.py --url https://YOUR-ADDRESS --key llm-your-key
```

Or set `LLM_URL` and `LLM_API_KEY` first and run `python remote_chat.py`. Inside the chat: `/mode NAME` switches mode, `/models` lists modes, `/clear` starts a new chat, `/quit` exits.

---

## Hosting the gateway

For the person who owns the GPU and wants to share the models.

### What you need

- Windows 11 (the only system this has been tried on), Python 3.12, [Ollama](https://ollama.com) and a GPU with enough memory for the models you serve. An 8 GB GPU runs 7 to 9 billion parameter models at 4-bit well. See [Benchmarks](#benchmarks).
- Optional but recommended: [uv](https://docs.astral.sh/uv/) for the Python environment. Plain `python -m venv` also works.

For best speed on a laptop, plug in the charger and set both Windows and the maker's utility (such as NitroSense) to performance mode. This made a large difference in testing.

### 1. Install the gateway's packages

```powershell
uv venv --python 3.12
.\.venv\Scripts\Activate.ps1
uv pip install -r gateway\requirements.txt
```

Without uv:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r gateway\requirements.txt
```

The prompt shows `(.venv)` or `(local)` when the environment is active. Activate it in every new terminal you use for the gateway or portal.

### 2. Pull the models

Make sure Ollama is running, then pull each model that a mode in `gateway/modes.json` uses, plus the embedding model that memory needs:

```powershell
ollama pull qwen3.5:9b
ollama pull qwen2.5-coder:7b
ollama pull deepseek-r1:8b
ollama pull qwen3.5:4b
ollama pull nomic-embed-text
```

You only need the ones for modes you keep. Without `nomic-embed-text`, memory still works but falls back to the newest memories instead of the most relevant ones.

### 3. Set the portal login

Create a file called `.env` in the repository root:

```
PORTAL_USER=your-name
PORTAL_PASSWORD=a-long-password-8-or-more-characters
```

Git ignores this file. The portal will not start without it.

### 4. Start the three programs

Use a separate terminal for each, with the environment active in the last two.

| Program | Command | Address |
|---|---|---|
| Ollama | `ollama serve` (or start the Ollama app) | `127.0.0.1:11434` |
| Gateway | `uvicorn gateway.main:app --host 127.0.0.1 --port 8001` | `127.0.0.1:8001` |
| Portal | `uvicorn gateway.admin:app --host 127.0.0.1 --port 8002` | `127.0.0.1:8002` |

Opening http://127.0.0.1:8001 in a browser shows "Not Found". That is normal: the gateway has no web page, only API paths. To check it is alive, open http://127.0.0.1:8001/health, which should show `{"status":"ok"}`.

### 5. Add a user and create a key

Open http://127.0.0.1:8002 and sign in with the login from `.env`.

1. Under **Users**, type a name and click **Add user**. Use one user per person.
2. Under **API keys**, pick the user, give the key a label (for example `laptop` or `script`) and set the limits.
3. Click **Create key** and copy the key. **It is shown once.** Only a hash is stored, so a lost key cannot be recovered; revoke it and make a new one.
4. Send the person the key and your gateway address by a private channel.

Key settings:

| Setting | Range | Meaning |
|---|---|---|
| Valid for (days) | 1 to 365 | The key stops working after this |
| Requests per minute | 1 to 120 | Counted over the last minute. The chat app makes about 4 to 5 requests per message, so 30 is a comfortable start |
| Tokens per day | 100 to 10,000,000 | Prompt plus output tokens over the last 24 hours |

Managing people:

- **Disable** a user to stop all of their keys at once. **Enable** brings them back.
- **Revoke** a single key. This cannot be undone.
- The usage tables show requests and tokens by day, by model, and the 50 most recent requests, for everyone, one user or one key.
- Keys created before users existed were migrated automatically: each old key name became a user.

### 6. Test it

From a terminal with the environment active, using a key from the portal:

```powershell
$env:LLM_API_KEY = "llm-your-key"
python gateway\try_it.py coding
```

This streams a reply from the `coding` mode. Then try the chat app (see [Using the chat app](#using-the-chat-app)) with address `http://127.0.0.1:8001`.

`LLM_API_KEY` is read by the client scripts (`try_it.py`, `remote_chat.py`, `harness/agent.py`). The gateway itself checks keys against its database, so a key you make up will be rejected.

### Choosing the modes

Callers never name a model directly. They use a mode, and `gateway/modes.json` maps modes to models. The file is read on every request, so edits apply without a restart.

```json
{
  "coding": {
    "model": "qwen2.5-coder:7b",
    "think": false,
    "system": "You are a careful coding assistant. Give correct, runnable code and keep explanations short.",
    "options": {"temperature": 0.1, "num_ctx": 8192}
  }
}
```

| Field | Meaning |
|---|---|
| `model` | The Ollama model to run |
| `think` | Whether reasoning is on by default. A caller can override it |
| `system` | A default system prompt, used only when the request has no system message |
| `options` | Ollama options such as `temperature` and `num_ctx` (the context window). The chat app reads `num_ctx` to size its meter and summaries |
| `format` | `"json"` or a JSON schema, to force structured output |

Current modes (starting values, not yet tuned):

| Mode | Model | Context | Notes |
|---|---|---|---|
| `general` | `qwen3.5:9b` | 4096 | |
| `agent` | `qwen3.5:9b` | 8192 | Low temperature. Karigar gives the model file tools in this mode |
| `coding` | `qwen2.5-coder:7b` | 8192 | Low temperature, coding prompt |
| `reasoning` | `deepseek-r1:8b` | 4096 | Thinking on |
| `fast` | `qwen3.5:4b` | 4096 | Quickest |
| `extract` | `qwen3.5:9b` | 4096 | JSON output |

Longer windows use more video memory. Measured with `qwen3.5:9b`: at 8192 it takes 6.4 GB and runs about 88% on the GPU. Keep an eye on `ollama ps` for the GPU share.

Because there is one GPU, the gateway runs one generation at a time. Switching between different models makes Ollama unload and reload them, which can take 10 to 20 seconds or more.

---

## Sharing it over the internet

Everything listens on `127.0.0.1`, so nobody else can reach it until you add a tunnel. Never use router port forwarding: it exposes your home address, often fails behind carrier networks and gives no encryption. [Tailscale](https://tailscale.com) is the suggested way.

**Expose only the gateway (port 8001).** Never expose the portal (8002), the chat app (8000) or Ollama (11434). The portal even refuses requests that arrive through a tunnel.

### Option A: private (recommended to start)

Only people you invite to your Tailscale network can reach it.

1. Install Tailscale on your computer and sign in.
2. Run `tailscale serve --bg 8001`. This gives an `https://` address that works only inside your network. Your gateway stays on `127.0.0.1`. (Command options differ between Tailscale versions: check `tailscale serve --help`.)
3. Invite your friend to your network (or share the machine with them) and have them install Tailscale and sign in.
4. They enter that address in the chat app.

### Option B: public

Anyone with the address can try it, but they still need an API key.

1. In the Tailscale admin page (https://login.tailscale.com/admin/dns), turn on MagicDNS and HTTPS certificates.
2. Run `tailscale funnel --bg 8001`. It prints your public `https://...ts.net` address.

### Finding your address

The address looks like `https://your-laptop.tailnet-name.ts.net`. The serve and funnel commands print it. You can also read it from `tailscale status` or from https://login.tailscale.com/admin/machines.

### Before opening it up

- Complete the local tests in [Hosting the gateway](#hosting-the-gateway).
- Give each person their own key and set limits you are comfortable with.
- Keep the computer awake, plugged in and in performance mode, or the service goes down.
- Tell users that you can see their requests.
- Check the [Security](#security) notes.

---

## API reference

Base URL: your address, then `/v1`. Send `Authorization: Bearer YOUR_KEY` on every request except `/health`.

| Endpoint | Method | What it does |
|---|---|---|
| `/v1/chat/completions` | POST | Chat, with or without streaming |
| `/v1/embeddings` | POST | Text to vectors, model `embed` |
| `/v1/models` | GET | The modes you can use, with `type` and `context_length` |
| `/v1/me` | GET | Who the key belongs to, plus its limits and expiry |
| `/health` | GET | Whether the gateway can reach Ollama. No key needed |

There are no web pages and no automatic documentation pages on the gateway.

### Chat request fields

| Field | Notes |
|---|---|
| `model` | Required. A mode name |
| `messages` | Required. Roles `system`, `developer`, `user`, `assistant`, `tool`. Text only: images and other content types are refused |
| `stream`, `stream_options` | `stream: true` sends server-sent events. `stream_options.include_usage` adds a final usage chunk |
| `temperature`, `top_p`, `top_k`, `min_p`, `repeat_penalty`, `presence_penalty`, `frequency_penalty`, `seed` | Override the mode's options |
| `max_tokens`, `max_completion_tokens` | Capped at 2048 whatever you ask for |
| `stop` | A string or a list of strings |
| `think`, `reasoning_effort` | `think` is true or false. `reasoning_effort` is `none`, `low`, `medium` or `high`; `none` turns thinking off. Models that cannot think ignore it |
| `response_format` | `{"type": "text"}`, `{"type": "json_object"}` or `{"type": "json_schema", "json_schema": {"schema": {...}}}` |
| `tools` | OpenAI-style function definitions. The reply may contain `tool_calls`; answer each with a `tool` message. The model must support tools |
| `user` | Accepted and ignored |

Unknown fields are rejected with a 400 error instead of being silently ignored, so a mistyped setting never goes unnoticed. Image input is not supported.

Reasoning text appears in a `reasoning` field next to `content`, in both normal and streamed replies.

### Embeddings

```json
{"model": "embed", "input": "text to embed"}
```

`input` is one string or a list. At most 16 texts of at most 8000 characters each.

### Limits

| Limit | Value |
|---|---|
| Request size | 200,000 bytes, and `Content-Length` must be sent |
| Reply length | 2048 tokens |
| Time per request | 300 seconds |
| Queue | 1 generating, up to 3 more waiting. Further requests get 429 |
| Per key | At most 2 requests waiting or running at once |
| Wrong keys | 10 failed attempts per minute per address, then 429 for a minute |
| Per key, set in the portal | Requests per minute, tokens per day, expiry |

### Errors

Errors look like `{"error": {"message": "..."}}`.

| Status | Meaning | What to do |
|---|---|---|
| 400 | The request is invalid, or has an unknown field | Read the message; it names the field |
| 401 | Key missing, wrong, expired or revoked, or its user is disabled | Check the key, or ask the host |
| 404 | Unknown mode | Use a name from `/v1/models` |
| 411 / 413 | No `Content-Length`, or the request is too large | Send a smaller body |
| 429 | Rate limit, daily token limit, queue full, too many simultaneous requests or too many wrong keys | Wait and retry. The message says which |
| 502 | The gateway cannot reach Ollama, or the model failed | Tell the host to check Ollama |

When streaming, an error after the reply has started arrives as a final `data: {"error": ...}` event.

---

## Security

- All servers listen on `127.0.0.1` only. The **chat app** has no login of its own and the **portal** is for the host alone: never expose either one. Only the gateway (8001) is designed to be reached through a tunnel.
- The chat app rejects requests from other websites and other host names, so a web page you visit cannot read your chats. The portal does the same, and also refuses requests that carry a tunnel header.
- Keys are stored only as hashes. A key is shown once, when created. Treat keys like passwords: do not post them, commit them or paste them into chats.
- Plain `http://` is allowed only for localhost, local network and Tailscale addresses. For anything else the chat app insists on `https://`.
- Chats and memories are stored **unencrypted** in `data/chats.db` on the computer running the chat app. A saved connection (`data/connection.json`) holds the key in plain text. Git ignores both. Use "Remember" only on computers you trust.
- **The host can see every request** that goes through the gateway: all prompts and replies, because the models run on the host's computer. Do not send secrets you would not show the host.
- Failed-key throttling by address assumes the tunnel adds the caller's address in an `X-Forwarded-For` header. If yours does not, all callers share one counter, so heavy wrong-key traffic from one person could lock out others for a minute. The per-key limits and the key's own secrecy still protect the models.
- If a key leaks, revoke it in the portal and create a new one. If a person should lose access, disable their user.

---

## Troubleshooting

| What you see | Likely cause and fix |
|---|---|
| Browser at `127.0.0.1:8001` shows "Not Found" | Normal. The gateway has no home page. Try `/health` |
| Browser at `127.0.0.1:8000` says "refused to connect" | The chat app is not running. Start it with `python app\server.py` |
| "Cannot reach the gateway" in the connect box | The address is wrong, the gateway is not running, the host's computer is asleep or offline, or the tunnel is down |
| "Use https:// for addresses on the internet" | Replace `http://` with `https://` in the address |
| "Invalid, expired or revoked API key" | Wrong key, a revoked or expired key, or the user is disabled. Ask the host |
| "Rate limit reached" | Too many requests in a minute. The chat app uses several per message. Wait, or ask for a higher limit |
| "Daily token limit reached" | The key used its tokens over the last 24 hours. Wait, or ask for more |
| "Server is busy" | The queue is full. Try again in a moment |
| "Only 2 simultaneous requests per key" | Close other windows or scripts using the same key |
| Warning "Embedding failed" | `ollama pull nomic-embed-text` on the host. Memory still works with the newest memories |
| "Unknown mode" | The mode is not in the host's `gateway/modes.json`. Pick another |
| Error 502 or "Model server error" | Ollama is not running on the host, or the model for that mode was never pulled |
| The first reply takes 10 to 30 seconds | The model is loading. Later replies are fast while it stays loaded (the gateway keeps it for 30 minutes) |
| Replies are very slow (a few tokens per second) | Host: charger in, Windows and maker utility on performance mode. Check `ollama ps`: if the model is not 100% on the GPU, use a smaller model or a shorter `num_ctx` |
| Portal says "Set PORTAL_USER and PORTAL_PASSWORD" | Create `.env` as described in [step 3](#3-set-the-portal-login) |
| Portal page gives "forbidden" | Open it as `http://127.0.0.1:8002` exactly, and not through a tunnel |
| `export` is not recognized | That is a bash command. In PowerShell: `$env:LLM_API_KEY = "..."` |
| `uvicorn` is not recognized | Activate the environment first: `.\.venv\Scripts\Activate.ps1` |

---

## Benchmarks

```powershell
python app\benchmark.py qwen3.5:9b
```

This runs on the same computer as Ollama and appends results to `data/benchmarks.csv`. Measured with 400 tokens, thinking off, on the hardware above:

| Model | Tokens/sec | Size loaded | On GPU |
|---|---|---|---|
| `qwen3.5:4b` | 83.7 | 3.1 GB | 100% |
| `qwen2.5-coder:7b` | 66.2 | 4.8 GB | 100% |
| `deepseek-r1:8b` | 61.0 | 5.6 GB | 100% |
| `qwen3.5:9b` | 55.6 | 5.6 GB | 100% |
| `deepseek-r1:14b` | 9.4 | 10.0 GB | 62% |

These runs did not set a context length. At a context of 8192, `qwen3.5:9b` takes 6.4 GB, runs 88% on the GPU and gave 42.8 tokens/sec on one longer reply. About 10 tokens/sec is a reasonable floor for comfortable use, so on an 8 GB GPU the practical limit is around 9 billion parameters.

---

## Known limits and status

- Karigar and the file tools are new and only lightly tested.
- The gateway, chat app and key system were built step by step. A streaming chat in `coding` mode was confirmed working. The **users system, the portal's user pages, the chat app's connection to the gateway, embeddings and per-user chats are new and have not been fully tested.** Expect rough edges and report them.
- Memory and summaries use the same mode as the chat, so a small model may extract facts poorly or write weak summaries.
- When memory or a summary is present, the app sends its own system message, so the mode's default `system` prompt is not added for that request.
- Chats are saved on the computer that runs the chat app, so they do not follow a user to another computer.
- One GPU means one generation at a time. Many simultaneous users will queue or get "Server is busy".
- Only tried on Windows 11. The chat app should work anywhere with Python 3.9+, but that is untested.
