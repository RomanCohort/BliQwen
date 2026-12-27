"""No bot startup, external messages, user data, real model calls or live storage."""
import ast
import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from concurrent.futures import ThreadPoolExecutor

import gemma_tasks as g

ROOT = Path(__file__).resolve().parents[1]


def functions(file, names, env):
    tree = ast.parse((ROOT / file).read_text(encoding="utf8"))
    tree.body = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    exec(compile(tree, file, "exec"), env)
    return env


def result(text, reason="stop"):
    return {"model": g.MODEL, "usage": {"prompt_tokens": 6, "completion_tokens": 2},
            "choices": [{"finish_reason": reason, "message": {"content": text}}]}


class TestRoutes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.enterContext(patch.object(g, "DATA", Path(self.dir.name)))
        self.busy = self.enterContext(patch.object(g, "_busy", return_value=False))
        self.post = self.enterContext(patch.object(g, "_post"))
        self.log = self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.old = Mock(return_value=("fallback", 3, 4))

    def test_thread(self):
        self.post.return_value = result("用户在学习弹琴")
        env = functions("ai.py", ["compress_thread"], dict(
            THREAD_COMPRESS_THRESHOLD=8, npu=g, OR_CHAT_MODEL="occamy",
            claude_chat=self.old, log_cost=Mock()))
        docs = list("一二三四五六七八九")
        self.assertEqual(env["compress_thread"](docs), ("用户在学习弹琴", docs[-4:]))
        self.old.assert_not_called()
        self.assertNotIn("用户在", self.log.getvalue())
        self.assertIn('"output_tokens":2', self.log.getvalue())

    def test_timeout_cooldown(self):
        self.post.side_effect = g.requests.Timeout()
        for _ in range(2):
            self.assertEqual(g.route("thread", "input", 20, "occamy", self.old), self.old.return_value)
        self.post.assert_called_once()
        self.assertEqual(self.old.call_count, 2)

    def test_invalid_and_truncated(self):
        for raw in [result(""), result("正常内容但被截断", "length"), result("?????"),
                    result("no verdict"), {}, dict(result("MATCH\n一段有效的内容"), model="other")]:
            self.post.return_value = raw
            self.assertEqual(g.route("subtitle", "x", 20, "occamy", self.old)[0], "fallback")

    def test_memory_facts(self):
        src = "用户甲说：我不喝咖啡。 | 机器人回复：我喜欢喝咖啡"
        obj = dict(summary="聊了咖啡偏好和习惯", tags=["饮食"], user_facts=["我不喝咖啡"])
        self.post.return_value = result("```json\n"+json.dumps(obj)+"\n```")
        self.assertEqual(json.loads(g.attempt("memory", src, 400)[0]), obj)
        for bad in [["我喜欢喝咖啡"], ["喝咖啡"], "错", [2]]:
            self.post.return_value = result(json.dumps(dict(obj, user_facts=bad)))
            self.assertIsNone(g.attempt("memory", src, 400))

    def test_bad_memory_never_replaces_history(self):
        self.post.return_value = result("{}")
        save, update = Mock(), Mock()
        env = functions("ai.py", ["compress_user_memory"], dict(
            npu=g, OR_CHAT_MODEL="occamy", claude_chat=self.old, log_cost=Mock(),
            save_json=save, update_user_profile=update, USER_MEMORY_COMPRESS_THRESHOLD=2,
            USER_MEMORY_KEEP_RECENT=1, json=json, _get_bot_info=lambda: {"bot_name":"bot"}))
        records = [dict(text="用户说：测试", user_id="1", rpid=i) for i in range(4)]
        for bad in ["no json", "{}", "[]", '{"summary":"摘要","tags":3}']:
            self.old.return_value = bad, 1, 2
            self.assertIs(env["compress_user_memory"](records, "1", "甲"), records)
        save.assert_not_called()
        update.assert_not_called()

    def test_prefilter_conservative(self):
        for txt, expected in [("SKIP",True),("KEEP",False),("skip",False),("SKIP now",False),("",False)]:
            self.post.return_value = result(txt)
            self.assertEqual(g.skip_video({"up_mid":"1"},"描述",[]),expected)
        self.post.reset_mock()
        self.assertFalse(g.skip_video({"up_mid":"1"},"描述",[1]))
        self.post.assert_not_called()

    def test_unsupported_and_disabled(self):
        self.assertIsNone(g.attempt("reply","x",50))
        self.assertIsNone(g.attempt("cover",[{"type":"image_url","image_url":{"url":"http://invalid"}}],50))
        (g.DATA/"gemma.disabled").touch()
        self.assertFalse(g.skip_video({},"描述",[]))
        self.post.assert_not_called()

    def test_busy(self):
        self.busy.return_value=True
        with patch.dict(g.LIMITS, thread=(0,1)):
            self.assertIsNone(g.attempt("thread","x",100))
        self.post.assert_not_called()

    def test_serial(self):
        events=[]
        def work(*args):
            events.append("start")
            time.sleep(.05)
            events.append("end")
            return result("这是一个线程摘要")
        self.post.side_effect=work
        with ThreadPoolExecutor(2) as pool:
            self.assertTrue(all(pool.map(lambda _: g.attempt("thread","x",100),range(2))))
        self.assertEqual(events,["start","end"]*2)

    def test_subtitle_gate(self):
        save = Mock()
        env=functions("Proactive.py",["analyze_video"],dict(npu=g,OR_CHAT_MODEL="occamy",
            _api_json=lambda *a,**k:{"data":{"cid":1}},_fetch_subtitle=lambda *args:"原字幕",
            _save_transcript=save))
        self.post.return_value=result("MISMATCH\n这段字幕与视频不相符")
        self.assertFalse(env["analyze_video"]("id","标题","简介")[1])
        save.assert_not_called()
        self.post.return_value=result("MATCH\n今天介绍如何制作茶饮")
        self.assertTrue(env["analyze_video"]("id","标题","简介")[1])
        save.assert_called_once()

    def test_no_router_in_public_reply_or_personality(self):
        for file,names in [("ai.py",["generate_reply_and_score","maybe_evolve_personality"]),
                           ("Proactive.py",["generate_proactive_comment","evaluate_video"])]:
            tree=ast.parse((ROOT/file).read_text(encoding="utf8"))
            for node in tree.body:
                if isinstance(node,ast.FunctionDef) and node.name in names:
                    calls=[ast.unparse(n.func) for n in ast.walk(node) if isinstance(n,ast.Call)]
                    self.assertFalse(set(calls)&{"npu.route","npu.attempt","npu.skip_video"})

