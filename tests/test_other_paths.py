"""Paths the demo does not exercise: the HTTP client, non-Python languages and large-file chunking."""

import json
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from stdx.cli import main
from stdx.config import Ctx, load_config
from stdx.model import HttpModel
from stdx.util import read_json, read_jsonl, read_text

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo"

C_FILE = """/* {name}: part of the sensor reader. */
#include <stdio.h>
#include "common.h"

#define MAX_READINGS 16

struct reading {{
    int sensor_id;
    int raw_value;
}};

int read_{name}(struct reading *out, int count)
{{
    // SAFETY: count is checked against MAX_READINGS by the caller.
    for (int i = 0; i < count; i++) {{
        out[i].raw_value = 0;
    }}
    return count;
}}
"""


class FakeEndpoint(BaseHTTPRequestHandler):
    seen, failures_left = [], 0

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeEndpoint.seen.append((self.path, self.headers.get("Authorization"), body))
        if FakeEndpoint.failures_left:
            FakeEndpoint.failures_left -= 1
            self.send_response(503)
            self.end_headers()
            return
        payload = json.dumps({"choices": [{"message": {"role": "assistant", "content": "A|U1|NAM-06|NA|-|-"}}]})
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(payload.encode())

    def log_message(self, *args):
        pass


class Tmp(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="stdx-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)


class HttpModelTest(Tmp):
    def test_sends_an_openai_style_request_and_retries_a_503(self):
        server = HTTPServer(("127.0.0.1", 0), FakeEndpoint)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        config = self.tmp / "stdx.toml"
        config.write_text(
            f'[[repos]]\nname = "a"\npath = "."\n[model]\nmode = "http"\nname = "small-model"\n'
            f'endpoint = "http://127.0.0.1:{server.server_port}/v1"\napi_key_env = "STDX_TEST_KEY"\n'
        )
        import os
        import stdx.model

        os.environ["STDX_TEST_KEY"] = "secret"
        self.addCleanup(os.environ.pop, "STDX_TEST_KEY")
        original_sleep, stdx.model.time.sleep = stdx.model.time.sleep, lambda seconds: None
        self.addCleanup(setattr, stdx.model.time, "sleep", original_sleep)
        FakeEndpoint.seen, FakeEndpoint.failures_left = [], 1
        model = HttpModel(Ctx(load_config(config), self.tmp / "work"))
        self.assertEqual(model.complete("system text", "user text", {}), "A|U1|NAM-06|NA|-|-")
        self.assertEqual(len(FakeEndpoint.seen), 2)
        path, auth, body = FakeEndpoint.seen[-1]
        self.assertEqual((path, auth), ("/v1/chat/completions", "Bearer secret"))
        self.assertEqual(body["model"], "small-model")
        self.assertEqual([m["role"] for m in body["messages"]], ["system", "user"])
        self.assertEqual((body["temperature"], body["max_tokens"]), (0, 2000))


class OtherLanguageTest(Tmp):
    def test_c_repo_runs_end_to_end_without_python_tooling(self):
        for repo in ("one", "two"):
            for name in ("temp", "humid", "press", "light"):
                target = self.tmp / repo / "src" / f"{name}_sensor.c"
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(C_FILE.format(name=name))
            (self.tmp / repo / "src" / "legacy.c").write_text("void old(char *d, char *s) { strcpy(d, s); }\n")
        config = self.tmp / "stdx.toml"
        config.write_text(
            "min_files_per_language = 3\nrecency_months = 0\n"
            '[[repos]]\nname = "one"\npath = "one"\n[[repos]]\nname = "two"\npath = "two"\n'
            '[thresholds]\nmin_evidence_units = 3\n[model]\nmode = "mock"\n'
        )
        self.assertEqual(main(["--config", str(config), "run-all", "--no-checkpoints"]), 0)
        self.assertEqual(main(["--config", str(config), "check"]), 0)
        work = self.tmp / "stdx-work"
        standard = read_text(work / "out" / "CODING_STANDARD.md")
        # the file-name case is script-measured for every language
        self.assertIn("#### NAM-05", standard)
        # function-name case is measured by script for C, so the model is not asked about it
        asked = {q for call in read_jsonl(work / "plan" / "calls.jsonl") for q in call["qids"]}
        self.assertNotIn("NAM-01", asked)
        nam01 = read_json(work / "tallies" / "tallies.json")["languages"]["c"]["NAM-01"]
        self.assertEqual((nam01["winner"], nam01["sources"]), ("snake_case", ["script"]))
        # the seeded strcpy ban is searched in C files and its two uses are listed
        self.assertIn("unbounded string copies (c) | Prohibited (declared), severity high", standard)
        self.assertIn("2 hits in 2 of 10 files", standard)
        outline = read_text(work / "plan" / "outline" / "one.txt")
        self.assertIn("struct reading", outline)
        self.assertIn('"common.h"', outline)


class ChunkingTest(Tmp):
    def test_large_files_are_chunked_and_anchors_still_resolve(self):
        shutil.copytree(DEMO / "repos", self.tmp / "repos")
        config = self.tmp / "stdx.toml"
        config.write_text(read_text(DEMO / "stdx.toml") + "\n[call]\nmax_unit_tokens = 120\n")
        self.assertEqual(main(["--config", str(config), "run-all", "--no-checkpoints"]), 0)
        units = read_jsonl(self.tmp / "work" / "plan" / "units.jsonl")
        chunked = [u for u in units if u["start"] > 1]
        self.assertTrue(chunked)
        self.assertTrue(any(u["header_end"] for u in chunked))
        self.assertEqual(read_jsonl(self.tmp / "work" / "obs" / "rejects.jsonl"), [])
        self.assertEqual(main(["--config", str(config), "check"]), 0)


if __name__ == "__main__":
    unittest.main()
