"""Model access. Three modes: http (OpenAI-compatible endpoint), files (an agent CLI answers), mock (tests)."""

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .util import est_tokens, fill, log, read_text, short_hash, write_text

RETRY_STATUS = (408, 429, 500, 502, 503, 504)
LOOPBACK = ("localhost", "127.0.0.1", "::1")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuses every redirect. urllib needs a handler class for this; it carries no state.

    A redirect would send the prompt, which holds source code, and the API key to an address the
    operator did not configure, and whatever that address answered would be stored as the model's.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"the endpoint answered with a redirect to {newurl}, and stdx does not follow redirects; "
            "set model.endpoint to the address that answers directly",
            headers,
            fp,
        )


def completion_text(data, keep_partial=False):
    """Return non-empty assistant content or raise when the endpoint returned an unusable completion.

    An answer cut off at the output limit is an error, unless keep_partial is set: then its complete
    lines are returned and the cut-off last line is dropped. Observe uses that, because each line
    is one finding and the questions left unanswered are asked again with fewer units.
    """
    choice = data["choices"][0]
    content = choice.get("message", {}).get("content")
    if choice.get("finish_reason") == "length":
        if not keep_partial:
            raise ValueError(
                "model response was truncated at the output token limit; increase call.max_output_tokens"
            )
        content = content.rsplit("\n", 1)[0] if isinstance(content, str) and "\n" in content else ""
        log("model answer was cut off at call.max_output_tokens; its complete lines are kept")
    if not isinstance(content, str) or not content.strip():
        raise ValueError("model endpoint returned empty content; check the endpoint response format")
    return content


def check_fits(ctx, stage, system, user):
    """Stop with advice when a prompt cannot fit the configured context window; return its token estimate."""
    size, budget = est_tokens(system) + est_tokens(user), ctx.prompt_budget
    if budget is not None and size > budget:
        raise SystemExit(
            f"{stage}: a prompt of about {size:,} tokens does not fit. model.context_tokens is "
            f"{ctx.cfg['model']['context_tokens']:,}, which leaves {budget:,} for the prompt after "
            "call.max_output_tokens and call.reasoning_tokens. Lower call.code_tokens (and call.max_unit_tokens), "
            "shorten your avoid seed list if this is the avoid stage, or raise model.context_tokens if the "
            "server really has a larger window."
        )
    return size


class HttpModel:
    """Calls POST {endpoint}/chat/completions with the standard library only."""

    def __init__(self, ctx):
        self.cfg = ctx.cfg["model"]
        self.call = ctx.cfg["call"]
        if not self.cfg["name"]:
            raise SystemExit("model.name is empty; set it in the config")
        proxy = self.cfg.get("proxy", "")
        proxies = {"http": proxy, "https": proxy} if proxy else {}
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler(proxies), NoRedirect())
        endpoint = urllib.parse.urlsplit(self.cfg["endpoint"])
        if endpoint.scheme == "http" and endpoint.hostname not in LOOPBACK:
            log(
                f"warning: model.endpoint uses plain http to {endpoint.hostname}; prompts carry source code and "
                "the API key unencrypted. Use https unless the network between is yours."
            )

    def complete(self, system, user, meta):
        body = json.dumps(
            {
                "temperature": self.call["temperature"],
                "max_tokens": self.call["max_output_tokens"],
                **self.cfg.get("extra_body", {}),
                "model": self.cfg["name"],
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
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
                with self.opener.open(request, timeout=self.cfg["timeout_s"]) as response:
                    data = json.load(response)
                return completion_text(data, keep_partial=meta.get("stage") == "observe")
            except urllib.error.HTTPError as error:
                if 300 <= error.code < 400:
                    raise RuntimeError(f"model endpoint HTTP {error.code}: {error.reason}") from error
                if error.code not in RETRY_STATUS or attempt == 2:
                    body = error.read().decode("utf-8", errors="replace")[:1000]
                    raise RuntimeError(f"model endpoint HTTP {error.code}: {body or error.reason}") from error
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
            content = read_text(answer)
            return content if content.strip() else None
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


def model_fingerprint(cfg):
    """Return a short hash of the settings that change what the model answers.

    It is part of every call id and cache key, so an answer from another model, or from the same
    model asked differently, is never reused.
    """
    model, call = cfg["model"], cfg["call"]
    extra = json.dumps(model.get("extra_body", {}), sort_keys=True)
    return short_hash(model["mode"], model["name"], call["temperature"], call["max_output_tokens"], extra)


def cached_complete(ctx, model, stage, system, user, meta, attempt=0):
    """Complete once per distinct prompt, model and attempt. The raw answer is kept under <stage>/raw/.

    A retry passes a higher attempt number, so it is asked afresh and not handed the answer that
    was just refused. Returns None when a files-mode answer is still outstanding.
    """
    key = short_hash(stage, system, user, model_fingerprint(ctx.cfg), attempt)
    path = ctx.p(f"{stage}/raw/{key}.txt")
    if path.exists():
        return read_text(path)
    check_fits(ctx, stage, system, user)
    try:
        text = model.complete(system, user, {**meta, "stage": stage, "id": f"{stage}-{key}"})
    except Exception as error:
        raise SystemExit(f"{stage}: model call failed: {error}") from error
    if text is None:
        return None
    if not text.strip():
        raise SystemExit("model returned an empty response; it was not cached")
    write_text(path, text)
    log(f"{stage}: model call {key} done", verbose=True)
    return text
