"""Session metadata must not change Jest inputs or invalidate accepted evidence."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import test_batch_mode as batches
import test_mutation_proof as proofs


class SessionEnvironment(unittest.TestCase):
    def test_runtime_ignores_only_the_two_qwen_ids(self):
        case = batches.BatchMode()
        self.addCleanup(case.doCleanups)
        case.setUp()
        io = batches.runner.io
        inputs = {"NODE_ENV": "test", "QWEN_CODE_MODEL": "model-a", "QWEN_CODE_SESSION_ID_SUFFIX": "keep"}
        with mock.patch.dict(os.environ, inputs, clear=True):
            reference = io.runtime(case.root)
            for ids in ({"QWEN_CODE_SESSION_ID": "chat-a"}, {"QWEN_CODE_PROMPT_ID": "prompt-a"},
                        {"QWEN_CODE_SESSION_ID": "chat-b", "QWEN_CODE_PROMPT_ID": "prompt-b"},
                        {"QWEN_CODE_SESSION_ID": "", "QWEN_CODE_PROMPT_ID": ""}):
                with self.subTest(ids=ids), mock.patch.dict(os.environ, ids):
                    self.assertEqual(io.environment(), inputs)
                    self.assertEqual(io.runtime(case.root), reference)
            for name in inputs:
                with self.subTest(changed=name), mock.patch.dict(os.environ, {name: "changed"}):
                    self.assertNotEqual(io.runtime(case.root), reference)
            with mock.patch.dict(os.environ, NODE_OPTIONS="--trace-warnings", QWEN_CODE_SESSION_ID="chat-b"):
                with self.assertRaisesRegex(ValueError, "without injected options"):
                    io.runtime(case.root)

    def test_mutation_child_gets_application_inputs_without_session_metadata(self):
        inputs = {"NODE_ENV": "test", "QWEN_CODE_MODEL": "model-a"}
        ids = {"QWEN_CODE_SESSION_ID": "chat-a", "QWEN_CODE_PROMPT_ID": "prompt-a",
               "GIGACODE_TOOL_CALL_ID": "tool-a"}
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {**inputs, **ids}, clear=True):
            root = Path(tmp).resolve()
            log = root / "child.json"
            program = ("import json, os, sys\n"
                       "print(json.dumps({k: os.environ[k] for k in sys.argv[1:] if k in os.environ}))")
            code, _ = batches.runner.io.timed_process(
                [sys.executable, "-IB", "-c", program, *inputs, *ids], root, log, timeout=10)
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(log.read_text()), inputs)
            self.assertEqual(dict(os.environ), {**inputs, **ids})

    def test_apply_and_review_survive_a_new_chat_but_reject_a_changed_application_input(self):
        case = proofs.ProofTests()
        self.addCleanup(case.doCleanups)
        case.setUp()
        with mock.patch.dict(os.environ, NODE_ENV="test", QWEN_CODE_SESSION_ID="chat-a",
                             QWEN_CODE_PROMPT_ID="prompt-a"):
            run, _ = case.run_batch(case.spec["groups"], combine=True)
            state = case.state()
            Path(state["delivery"]["draft"]).write_text(
                "done\nFixture only\nqa-batch: " + run + "\n" + proofs.run_evidence(case.task))
            os.environ["QWEN_CODE_PROMPT_ID"] = "prompt-b"
            case.flow.deliver(state, state["delivery"]["key"], case.flow.timing(None))
            os.environ["QWEN_CODE_SESSION_ID"] = "chat-b"
            info, _ = case.review.prepare(case.root, None)
            self.assertTrue(info["evidence_ok"], info)
            with mock.patch.dict(os.environ, NODE_ENV="production"):
                rejected, _ = case.review.prepare(case.root, None)
                self.assertFalse(rejected["evidence_ok"])
                self.assertEqual(rejected["diagnostic"]["components"], ["process"])
            self.assertTrue(case.review.prepare(case.root, None)[0]["evidence_ok"])
