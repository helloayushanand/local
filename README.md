# Local LLM workspace

Run open models on your own machine with [Ollama](https://ollama.com): a chat UI with long-term memory, an OpenAI-compatible gateway and a small benchmark script.

Built and tried on Windows 11 with an RTX 5050 Laptop GPU (8 GB VRAM) and 16 GB RAM.

## What's inside

| Path | What it does |
|---|---|
| `app/server.py`, `app/index.html` | Chat UI: streaming replies, saved chats, model picker, dark theme |
| `app/memory.py` | Memory across chats |
| `app/context.py` | Summarises long chats to fit the context window |
| `app/benchmark.py` | Measures load time, tokens/sec and GPU use |
| `gateway/` | OpenAI-compatible API in front of Ollama |
## Setup

You need Python 3.12 and Ollama. Commands are for PowerShell, run from the repository root, with `ollama` on your PATH and its server running.

```powershell
ollama pull qwen3.5:9b
ollama pull nomic-embed-text   # used by memory
```

## Chat UI

Uses only the Python standard library.

```powershell
python app\server.py
```

Open http://127.0.0.1:8000.

### Memory (experimental)

After each reply, the chat model picks out lasting facts from your message and adds, updates or removes memories. Identity and preference memories are sent with every message (newest 20). Other memories are sent only when relevant, matched by embedding similarity. You can also add and delete memories in the sidebar.

Small models can miss facts or save wrong ones, so check the list now and then. The next message can be sent once the memory update finishes.

### Long chats (experimental)

The context window is 8192 tokens (`NUM_CTX` in `app/memory.py`). Past about 70% of it, older messages are replaced by a running summary in what the model receives. The last 4 messages are sent word for word, and the originals stay in the database.

## Gateway

Needs an API key of at least 16 characters.

```powershell
uv venv --python 3.12
.\.venv\Scripts\Activate.ps1
uv pip install -r gateway\requirements.txt
$env:LLM_API_KEY = "replace-with-a-long-random-string"
uvicorn gateway.main:app --host 127.0.0.1 --port 8001
```

In a second terminal, with the same environment and key:

```powershell
python gateway\try_it.py coding
```

Endpoints: `/v1/chat/completions`, `/v1/models`, `/health`. So far only streaming chat in `coding` mode has been confirmed to work.

Use a mode name as the `model`. Modes are defined in `gateway/modes.json`:

| Mode | Model |
|---|---|
| `general` | `qwen3.5:9b` |
| `coding` | `qwen2.5-coder:7b` |
| `reasoning` | `deepseek-r1:8b` |
| `fast` | `qwen3.5:4b` |
| `extract` | `qwen3.5:9b`, JSON output |

Pull each model before using its mode.

## Benchmarks

```powershell
python app\benchmark.py qwen3.5:9b
```

Results are appended to `data/benchmarks.csv`. Measured with 400 tokens, thinking off, on the hardware above:

| Model | Tokens/sec | Size loaded | On GPU |
|---|---|---|---|
| `qwen3.5:4b` | 83.7 | 3.1 GB | 100% |
| `qwen2.5-coder:7b` | 66.2 | 4.8 GB | 100% |
| `deepseek-r1:8b` | 61.0 | 5.6 GB | 100% |
| `qwen3.5:9b` | 55.6 | 5.6 GB | 100% |
| `deepseek-r1:14b` | 9.4 | 10.0 GB | 62% |

These runs did not set a context length. In the chat UI at 8192, `qwen3.5:9b` takes 6.4 GB, runs 88% on the GPU and gave 42.8 tokens/sec on one longer reply.

## Security

Both servers are meant for local use and listen on `127.0.0.1` only. The chat UI has no login. Do not expose either one to the internet as it is.

Chats and memories are stored unencrypted in `data/chats.db`, which Git ignores.
