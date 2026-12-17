"""AI gateway: one place where every Gemini call goes through.

Why: the free Gemini tier often answers 503 "high demand" or 429 "quota".
Instead of failing the batch, the gateway
  1. retries the same model with a growing pause (2s, 6s),
  2. then falls back to the next model in GEMINI_MODELS,
  3. and only if all models fail, returns an error (n8n then logs it,
     and the posts are retried on the next run).
n8n sends the usual Gemini request body; the answer keeps Gemini's format,
plus the name of the model that actually answered.
"""
import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List

DEFAULT_MODELS = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-flash-lite-latest,gemini-3.5-flash"
RETRYABLE = {429, 500, 502, 503, 504}
PAUSES = [2, 6]          # seconds between attempts on the same model
REQUEST_TIMEOUT = 45     # seconds per single request


class AIUnavailable(Exception):
    def __init__(self, errors: List[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


def models() -> List[str]:
    return [m.strip() for m in os.getenv("GEMINI_MODELS", DEFAULT_MODELS).split(",") if m.strip()]


def _post(model: str, body: Dict) -> Dict:
    key = os.getenv("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        return json.load(r)


def generate(body: Dict, post: Callable[[str, Dict], Dict] = _post, sleep: Callable[[float], None] = time.sleep) -> Dict:
    errors = []
    for model in models():
        for attempt in range(len(PAUSES) + 1):
            try:
                answer = post(model, body)
                if not answer.get("candidates"):
                    raise ValueError(f"empty answer: {json.dumps(answer)[:200]}")
                answer["model"] = model
                answer["attempts"] = len(errors) + 1
                return answer
            except urllib.error.HTTPError as e:
                errors.append(f"{model}: HTTP {e.code}")
                if e.code not in RETRYABLE:
                    break                      # e.g. 404 model retired -> next model right away
            except Exception as e:             # timeout, network, empty answer
                errors.append(f"{model}: {type(e).__name__} {str(e)[:120]}")
            if attempt < len(PAUSES):
                sleep(PAUSES[attempt])
    raise AIUnavailable(errors)
