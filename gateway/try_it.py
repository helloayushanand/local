"""Call the gateway like any OpenAI-style provider. Usage: python gateway/try_it.py [mode]"""
import os
import sys

from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8001/v1", api_key=os.environ["LLM_API_KEY"])
stream = client.chat.completions.create(
    model=sys.argv[1] if len(sys.argv) > 1 else "coding",
    messages=[{"role": "user", "content": "Write a binary search in Python."}],
    stream=True,
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
print()
