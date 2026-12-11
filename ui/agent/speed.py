"""How fast does the loaded model read a prompt? (once per model, on the first message)

A model whose experts are mostly read from a slow disk can take minutes for a prompt that another model reads in seconds (measured:
Qwen4 about 70 tokens a second, Qwen3-Coder-30B-A3B about 4 on the same machine). The agent sends such a model a leaner prompt and
asks its tools for less. The speed comes from one small request nothing has seen before (random words, so no prefix cache can answer
it), `max_tokens=1`, so its time is the time to read the prompt.
"""
import os
import random
import time

CALIBRATION_CHARS = 700            # about 170 tokens: 3 s on a fast model, under a minute on a very slow one
OVERHEAD_S = 0.3                   # the request itself and the one token it produces
WORDS = ("river stone lamp window garden paper engine silver forest bridge cloud market mirror winter copper harbor ladder "
         "violet kettle meadow anchor candle pepper island velvet thunder marble button orchard saddle feather pocket lantern "
         "compass blanket granite whistle meadow carpet bottle ribbon quarry saucer timber walnut yellow zipper").split()


def text(nonce):
    rng = random.Random(nonce)
    out, size = [], 0
    while size < CALIBRATION_CHARS:
        w = rng.choice(WORDS) + str(rng.randrange(100, 999))
        out.append(w)
        size += len(w) + 1
    return "Reference list, ignore it and answer with one word: " + " ".join(out)


def forced():
    """COLI_AGENT_SLOW=1 / 0 decides without measuring; anything else: measure"""
    v = os.environ.get("COLI_AGENT_SLOW")
    return v == "1" if v in ("0", "1") else None


def measure(client, cancel):
    """prompt tokens a second of the loaded model, on a prompt it cannot have cached"""
    prompt = text(os.urandom(8).hex())
    start = time.time()
    reply = client.chat([{"role": "user", "content": prompt}], None, cancel, max_tokens=1, temperature=0.0)
    wall = time.time() - start
    tokens = (reply.get("usage") or {}).get("prompt_tokens") or len(prompt) // 4
    return tokens / max(wall - OVERHEAD_S, 0.05)


def describe(tps):
    return "about %d tokens a second" % max(int(round(tps)), 1)
