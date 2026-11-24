"""Model access. Three modes: http (OpenAI-compatible endpoint), files (an agent CLI answers), mock (tests)."""

import json
import os
import time
import urllib.error
import urllib.request

from .util import fill, log, read_text, short_hash, write_text

RETRY_STATUS = (408, 429, 500, 502, 503, 504)


class HttpModel:
    """Calls POST {endpoint}/chat/completions with the standard library only."""

    def __init__(self, ctx):
        self.cfg = ctx.cfg["model"]
        self.call = ctx.cfg["call"]
        if not self.cfg["name"]:
            raise SystemExit("model.name is empty; set it in the config")

    def complete(self, system, user, meta):
        body = json.dumps(
            {
                "model": self.cfg["name"],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "temperature": self.call["temperature"],
                "max_tokens": self.call["max_output_tokens"],
            }
        ).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        key = os.environ.get(self.cfg["api_key_env"], "")
        if key:
            headers["Authorization"] = f"Bearer {key}"
        request = urllib.request.Request(
            self.cfg["endpoint"].rstrip("/") + "/chat/completions", data=body, headers=headers
        )
        for attempt in range(3):
            try:
                with urllib.request.urlopen(request, timeout=self.cfg["timeout_s"]) as response:
                    data = json.load(response)
                return data["choices"][0]["message"]["content"] or ""
            except urllib.error.HTTPError as error:
                if error.code not in RETRY_STATUS or attempt == 2:
                    raise
            except (urllib.error.URLError, TimeoutError):
                if attempt == 2:
                    raise
            time.sleep(2**attempt * 2)
        return ""


class FilesModel:
    """Writes each prompt to calls/in/<id>.txt and reads the answer from calls/out/<id>.txt.

    Use this when an agent CLI, not this script, talks to the model. A call with no answer
    file yet returns None, and the stage reports how many answers it is waiting for.
    """

    def __init__(self, ctx):
        self.ctx = ctx

    def complete(self, system, user, meta):
        call_id = meta["id"]
        answer = self.ctx.p(f"calls/out/{call_id}.txt")
        if answer.exists():
            return read_text(answer)
        prompt = self.ctx.p(f"calls/in/{call_id}.txt")
        write_text(prompt, f"{system}\n\n{user}\n")
        wrapper = fill(self.ctx.prompt("agent_wrapper"), call_input_path=prompt, call_output_path=answer)
        write_text(self.ctx.p(f"calls/in/{call_id}.wrapper.txt"), wrapper + "\n")
        return None


def make_model(ctx):
    mode = ctx.cfg["model"]["mode"]
    if mode == "http":
        return HttpModel(ctx)
    if mode == "files":
        return FilesModel(ctx)
    from .mock import MockModel

    return MockModel(ctx)


def cached_complete(ctx, model, stage, system, user, meta):
    """Complete once per distinct prompt. The raw answer is kept under <stage>/raw/ so reruns are free.

    Returns None when a files-mode answer is still outstanding.
    """
    key = short_hash(stage, system, user)
    path = ctx.p(f"{stage}/raw/{key}.txt")
    if path.exists():
        return read_text(path)
    text = model.complete(system, user, {**meta, "stage": stage, "id": f"{stage}-{key}"})
    if text is None:
        return None
    write_text(path, text)
    log(f"{stage}: model call {key} done", verbose=True)
    return text
