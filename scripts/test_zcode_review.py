"""Tests of scripts/zcode_review.py: the material of the review, the result of the model, the handover between the
two jobs of the workflow and the publication. Run: python3 -B scripts/test_zcode_review.py"""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import yaml
except ImportError:
    yaml = None

import zcode_review as zcode

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "fin-assist/example"
DIFF = b"""diff --git a/app/a.kt b/app/a.kt
index 111..222 100644
--- a/app/a.kt
+++ b/app/a.kt
@@ -10,3 +10,4 @@ fun a() {
 keep
-old
 keep2
+added1
+added2
@@ -30,2 +32,3 @@ fun b() {
+first
 keep3
 keep4
\\ No newline at end of file
diff --git a/app/gone.kt b/app/gone.kt
deleted file mode 100644
index 333..0000000
--- a/app/gone.kt
+++ /dev/null
@@ -1,2 +0,0 @@
-a
-b
diff --git a/app/bin b/app/bin
index 444..555 100644
Binary files a/app/bin and b/app/bin differ
diff --git a/app/old.kt b/app/new.kt
similarity index 90%
rename from app/old.kt
rename to app/new.kt
--- a/app/old.kt
+++ b/app/new.kt
@@ -1 +1 @@
-x
+y
"""

TASK = {"number": 7, "headRefOid": "b" * 40, "baseRefOid": "c" * 40, "baseRefName": "main", "state": "OPEN"}


class ChangedLinesTests(unittest.TestCase):
    def test_added_and_context_lines_of_the_new_version(self):
        self.assertEqual(zcode.changed_lines(DIFF), {
            "app/a.kt": {10, 11, 12, 13, 32, 33, 34},
            "app/new.kt": {1},
        })

    def test_added_line_that_looks_like_a_file_header(self):
        diff = b"--- a/x\n+++ b/x\n@@ -1 +1,2 @@\n keep\n+++ b/inside-the-hunk\n"
        self.assertEqual(zcode.changed_lines(diff), {"x": {1, 2}})

    def test_quoted_paths_and_the_tab_git_adds_after_a_path_with_spaces(self):
        diff = b'--- /dev/null\n+++ "b/a\\tb.kt"\n@@ -0,0 +1 @@\n+1\n' \
               b'--- /dev/null\n+++ "b/\\320\\241.kt"\n@@ -0,0 +1 @@\n+1\n' \
               b'--- /dev/null\n+++ b/my file.md\t\n@@ -0,0 +1 @@\n+1\n' \
               b'--- /dev/null\n+++ "b/\\320\\241 f.md"\t\n@@ -0,0 +1 @@\n+1\n'
        self.assertEqual(zcode.changed_lines(diff), {
            "a\tb.kt": {1}, "С.kt": {1}, "my file.md": {1}, "С f.md": {1}})


class ValidateReviewTests(unittest.TestCase):
    def test_valid_result(self):
        summary, comments, dropped = zcode.validate_review({
            "summary": "  ok  ",
            "comments": [{"path": " a.kt ", "line": 3, "body": " тело "},
                         {"path": "a.kt", "line": 3, "body": " тело "},
                         {"path": "b.kt", "line": True, "body": "x"},
                         {"path": "", "line": 1, "body": "x"},
                         {"path": "c.kt", "line": 1, "body": "   "},
                         "строка"],
        })
        self.assertEqual(summary, "ok")
        self.assertEqual(comments, [{"path": "a.kt", "line": 3, "body": "тело"}])
        self.assertEqual(dropped, ["no line number in the new file", "no path", "empty body", "no path"])

    def test_rejects_wrong_shape(self):
        for data in ({}, {"summary": ""}, {"summary": "s", "comments": {}},
                     {"summary": "s", "comments": [], "extra": 1}, "текст"):
            with self.subTest(data=data), self.assertRaises(zcode.ReviewError):
                zcode.validate_review(data)

    def test_limits(self):
        comments = [{"path": "a.kt", "line": 1, "body": "x" * 9000}] * (zcode.MAX_COMMENTS + 2)
        summary, kept, dropped = zcode.validate_review({"summary": "s" * 70000, "comments": comments})
        self.assertEqual(len(kept), 1, "identical comments are posted once")
        self.assertEqual(len(kept[0]["body"]), zcode.MAX_COMMENT_CHARS)
        self.assertTrue(kept[0]["body"].endswith("…"), "a finding that was cut says so")
        self.assertEqual(len(summary), 70000, "the summary is not cut here: build_review() shortens it visibly")

        comments = [{"path": "a.kt", "line": n, "body": "x"} for n in range(1, zcode.MAX_COMMENTS + 3)]
        _, kept, dropped = zcode.validate_review({"summary": "s", "comments": comments})
        self.assertEqual(len(kept), zcode.MAX_COMMENTS)
        self.assertEqual(dropped, ["over the limit of {}".format(zcode.MAX_COMMENTS)] * 2)

    def test_a_path_longer_than_any_file_path_is_dropped(self):
        summary, comments, dropped = zcode.validate_review({"summary": "s", "comments": [
            {"path": "a.kt", "line": 1, "body": "ok"},
            {"path": "p" * (zcode.MAX_PATH_CHARS + 1), "line": 1, "body": "x"}]})
        self.assertEqual([comment["path"] for comment in comments], ["a.kt"])
        self.assertEqual(dropped, ["path too long"])

    def test_neither_a_mention_nor_a_hidden_comment_reaches_the_pull_request(self):
        # The model read the text of the pull request: a mention would notify the user named after it, and an HTML
        # comment would be invisible in Markdown.
        summary, comments, _ = zcode.validate_review({"summary": "спросите @avtomon <!-- правду", "comments": [
            {"path": "a.kt", "line": 1, "body": "@everyone смотрит; <!-- скрыто; 2 < 3 <!---"}]})
        self.assertEqual(summary, "спросите ＠avtomon &lt;!-- правду")
        self.assertEqual(comments, [{"path": "a.kt", "line": 1,
                                     "body": "＠everyone смотрит; &lt;!-- скрыто; 2 < 3 &lt;!---"}])

    def test_the_cut_of_a_long_finding_stays_within_the_limit_after_neutralizing(self):
        body = "<!--" * 1000
        _, comments, _ = zcode.validate_review({"summary": "s", "comments": [{"path": "a.kt", "line": 1, "body": body}]})
        self.assertLessEqual(len(comments[0]["body"]), zcode.MAX_COMMENT_CHARS)
        self.assertNotIn("<!--", comments[0]["body"])


class BuildReviewTests(unittest.TestCase):
    def test_inline_only_on_changed_lines_and_the_rest_in_the_body(self):
        summary = "сводка"
        comments = [{"path": "a.kt", "line": 11, "body": "на строке"},
                    {"path": "a.kt", "line": 999, "body": "вне diff"},
                    {"path": "no.kt", "line": 1, "body": "нет файла"}]
        payload, extra = zcode.build_review(TASK, summary, comments, {"a.kt": {11}}, ["empty body"])
        self.assertEqual(extra, [])
        self.assertEqual(payload["commit_id"], "b" * 40)
        self.assertEqual(payload["event"], "COMMENT")
        self.assertEqual(payload["comments"], [{"path": "a.kt", "line": 11, "side": "RIGHT", "body": "на строке"}])
        self.assertIn("сводка", payload["body"])
        self.assertIn("отброшено: empty body — 1", payload["body"])
        self.assertIn("**Замечания вне изменённых строк**", payload["body"])
        self.assertIn("- `a.kt:999` — вне diff", payload["body"])
        self.assertIn("- `no.kt:1` — нет файла", payload["body"])
        self.assertTrue(payload["body"].endswith("базового коммита._"))

    def test_no_inline_key_without_comments_and_body_is_bounded(self):
        payload, extra = zcode.build_review(TASK, "s" * (zcode.MAX_BODY_CHARS + 500), [], {}, [])
        self.assertEqual(extra, [])
        self.assertNotIn("comments", payload)
        self.assertEqual(len(payload["body"]), zcode.MAX_BODY_CHARS)
        self.assertTrue(payload["body"].startswith("…"))
        self.assertTrue(payload["body"].endswith("базового коммита._"))

    def test_the_summary_gives_way_before_a_finding(self):
        comments = [{"path": "a.kt", "line": 999, "body": "вне diff"}]
        payload, extra = zcode.build_review(TASK, "s" * 50000, comments, {}, [])
        self.assertEqual(extra, [])
        self.assertIn("- `a.kt:999` — вне diff", payload["body"])
        self.assertTrue(payload["body"].endswith("базового коммита._"))

    def test_long_findings_outside_the_diff_go_into_separate_comments(self):
        comments = [{"path": "a.kt", "line": 999, "body": "вне diff {}: {}".format(n, "x" * zcode.MAX_COMMENT_CHARS)}
                    for n in range(1, 13)]
        payload, extra = zcode.build_review(TASK, "сводка", comments, {}, [])
        self.assertNotIn("comments", payload)
        self.assertLessEqual(len(payload["body"]), zcode.MAX_BODY_CHARS)
        self.assertIn("следующими комментариями", payload["body"])
        self.assertTrue(payload["body"].endswith("базового коммита._"))
        self.assertGreater(len(extra), 1)
        for body in extra:
            self.assertLessEqual(len(body), zcode.MAX_BODY_CHARS)
        for comment in comments:
            self.assertIn("- `a.kt:999` — {}".format(comment["body"]), "\n\n".join(extra))

    def test_pack_never_cuts_a_block(self):
        blocks = ["a" * 30, "b" * 30, "c" * 30]
        self.assertEqual(zcode.pack(blocks, "H\n", 63), ["H\n" + "a" * 30, "H\n" + "b" * 30, "H\n" + "c" * 30])
        self.assertEqual(zcode.pack(blocks, "H\n", 64), ["H\n" + "a" * 30 + "\n\n" + "b" * 30, "H\n" + "c" * 30])
        self.assertEqual(zcode.pack(blocks, "H\n", 1000), ["H\n" + "\n\n".join(blocks)])
        self.assertEqual(zcode.pack([], "H\n"), [])


class PromptTests(unittest.TestCase):
    def test_every_placeholder_is_filled(self):
        with self.assertRaises(zcode.ReviewError):
            zcode.render_prompt("{{A}} {{B}}", {"A": "1"})
        self.assertEqual(zcode.render_prompt("{{A}} {{B}}!", {"A": r"C:\dir", "B": "\n"}), "C:\\dir \n!")

    def test_repository_prompt_has_only_known_placeholders(self):
        template = (ROOT / "scripts" / "zcode_review_prompt.md").read_text(encoding="utf-8")
        names = set(re.findall("[{]{2}([A-Z_]+)[}]{2}", template))
        self.assertEqual(names, {"OWNER", "REPO", "REPO_DIR", "BASE", "BASE_SHA", "WORK_DIR", "RULES_FILE",
                                 "CONTRACTS_LINE", "SKILLS_SOURCE", "SPECIAL", "OUT_FILE"})

    def test_focus(self):
        self.assertEqual(zcode.focus_paragraph(""), "")
        self.assertEqual(zcode.focus_paragraph("@zcode"), "")
        paragraph = zcode.focus_paragraph("@zcode проверь\n`таймер`\n")
        self.assertTrue(paragraph.startswith("5. Особое внимание из запроса"))
        self.assertIn("\n\n> проверь\n> `таймер`\n", paragraph)
        self.assertNotIn("@zcode", paragraph.split(":\n", 1)[1])
        paragraph = zcode.focus_paragraph("\n".join(str(n) for n in range(60)))
        self.assertEqual(paragraph.count("\n> "), 41, "forty quoted lines and a visible mark of the cut")
        self.assertTrue(paragraph.endswith("> …\n"))


class HasContractsTests(unittest.TestCase):
    def test_only_a_complete_clone_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            self.assertFalse(zcode.has_contracts(work))
            (work / "contracts" / ".git").mkdir(parents=True)
            self.assertFalse(zcode.has_contracts(work))
            (work / "contracts" / "docs").mkdir()
            self.assertTrue(zcode.has_contracts(work))


class AgentEnvironmentTests(unittest.TestCase):
    def test_nothing_inherited_and_no_working_token(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(
                zcode.os.environ, {"GITHUB_TOKEN": "secret", "PATH": "/somewhere", "AWS_SECRET": "x",
                                   "ZCODE_REVIEW_PROVIDER_CONFIG": "/given.json"}, clear=True):
            env = zcode.agent_environment(Path(tmp), Path(tmp) / "zcode")
            tmpdir_created = Path(env["TMPDIR"]).is_dir()
        self.assertEqual(set(env), {
            "GH_TOKEN", "GITHUB_TOKEN", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM", "GIT_TERMINAL_PROMPT", "HOME",
            "LANG", "LOGNAME", "PATH", "SHELL", "TMPDIR", "USER", "ZCODE_BUILTIN_PROVIDER_CONFIG_FILE",
            "ZCODE_PERSONAL_PROVIDER_CONFIG_FILE"})
        self.assertEqual(env["GITHUB_TOKEN"], zcode.NO_TOKEN)
        self.assertEqual(env["GH_TOKEN"], zcode.NO_TOKEN)
        self.assertEqual(env["PATH"], "/usr/bin:/bin:/usr/sbin:/sbin")
        self.assertTrue(tmpdir_created)

    def test_provider_configuration_of_the_newest_app_version(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            for version in ("3.17.2", "10.0.1", "4.0.0"):
                folder = home / "v2" / "runtime" / "provider" / "darwin-x86_64" / version / "endpoint-1"
                folder.mkdir(parents=True)
                (folder / "zcode-builtin.json").write_text("{}")
            self.assertTrue(zcode.newest_provider_config(home).endswith("/10.0.1/endpoint-1/zcode-builtin.json"))
            with mock.patch.dict(zcode.os.environ, {"ZCODE_REVIEW_PROVIDER_CONFIG": "/given.json"}, clear=True):
                env = zcode.agent_environment(home, home)
                self.assertEqual(env["ZCODE_BUILTIN_PROVIDER_CONFIG_FILE"], "/given.json")
            with tempfile.TemporaryDirectory() as empty, self.assertRaises(zcode.ReviewError):
                zcode.newest_provider_config(Path(empty))

    def test_denied_tools(self):
        self.assertEqual(len(zcode.DENIED_TOOLS), len(set(zcode.DENIED_TOOLS)))
        self.assertTrue({"Read", "Bash"}.isdisjoint(zcode.DENIED_TOOLS))
        # Everything ZCode 0.18.3 offers on the owner's machine except the two the review needs, named here so that
        # a new tool of a later version is noticed: it is not in the list and stays available until it is added.
        for name in ("Edit", "Write", "Agent", "Skill", "WebFetch", "WebSearch", "ToolSearch", "AskUserQuestion",
                     "TodoWrite", "EvalWorkflowSnippet", "CreateWorkflow", "GetWorkflowRun", "SaveWorkflow",
                     "mcp__node_repl__js", "mcp__youtrack__create_issue", "mcp__atlassian__updateConfluencePage",
                     "mcp__plugin_documents_documents__open_document", "mcp__plugin_pdf_pdf__open_document",
                     "mcp__plugin_presentations_presentations__open_document",
                     "mcp__plugin_spreadsheets_spreadsheets__open_document",
                     "mcp__plugin_image-search_image_search__search_image",
                     "mcp__plugin_android-emulator_android-emulator__android_start_emulator"):
            self.assertIn(name, zcode.DENIED_TOOLS)


FORK = "d" * 40  # the commit the pull request branched from


def fake_git(checkout, *args, workflow_token=False):
    """Stands in for Git: the checkout is at the head, the common ancestor is found at once, and the diff is the
    fixture. The calls are kept in `fake_git.calls` for assertions."""
    fake_git.calls.append(args)
    if args[:2] == ("rev-parse", "HEAD"):
        return (TASK["headRefOid"] + "\n").encode()
    if args[0] == "fetch":
        return b""
    if args[0] == "merge-base":
        return (FORK + "\n").encode()
    if args[0] == "diff":
        return DIFF
    if args[0] == "show":
        return b"# rules\n" if args[1].endswith("AGENTS.md") else b"no"
    raise AssertionError("unexpected git call: {}".format(args))


fake_git.calls = []


class PrepareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "tools" / "scripts").mkdir(parents=True)
        shutil.copy(ROOT / "scripts" / "zcode_review_prompt.md",
                    root / "tools" / "scripts" / "zcode_review_prompt.md")
        self.work = root / "work"
        self.args = types.SimpleNamespace(pr="7", repository=REPOSITORY, checkout=str(root / "pr"),
                                          tools=str(root / "tools"), work=str(self.work), focus="",
                                          comment_author="", comment_association="")
        fake_git.calls = []

    def prepare(self, git=fake_git, task=TASK, association="MEMBER", comment=("", "")):
        self.args.comment_author, self.args.comment_association = comment
        answers = [json.dumps(task), association]
        with mock.patch.object(zcode, "gh", side_effect=lambda *args: answers.pop(0)), \
                mock.patch.object(zcode, "git", side_effect=git), redirect_stdout(io.StringIO()):
            return zcode.prepare(self.args)

    def test_collects_the_material_and_renders_the_prompt(self):
        (self.work / "contracts" / "docs").mkdir(parents=True)
        self.args.focus = "@zcode проверь таймер"
        self.assertEqual(self.prepare(), 0)
        self.assertEqual((self.work / "pr.diff").read_bytes(), DIFF)
        self.assertEqual((self.work / "rules.md").read_bytes(), b"# rules\n")
        self.assertEqual(json.loads((self.work / "task.json").read_text(encoding="utf-8")), TASK)
        prompt = (self.work / "prompt.md").read_text(encoding="utf-8")
        self.assertNotIn("{{", prompt)
        self.assertIn(str(Path(self.args.checkout).resolve()), prompt)
        self.assertIn("файл `AGENTS.md` из базового коммита", prompt)
        self.assertIn("/contracts` — репозиторий `fin-assist/contracts`", prompt)
        self.assertIn("> проверь таймер", prompt)

    def test_without_contracts_and_focus(self):
        self.assertEqual(self.prepare(), 0)
        prompt = (self.work / "prompt.md").read_text(encoding="utf-8")
        self.assertNotIn("fin-assist/contracts", prompt)
        self.assertNotIn("Особое внимание", prompt)

    def test_the_result_of_an_earlier_run_does_not_survive(self):
        self.work.mkdir()
        for name in (zcode.RESULT_FILE, zcode.REVIEW_FILE, zcode.FAILURE_FILE):
            (self.work / name).write_text("устарело", encoding="utf-8")
        self.assertEqual(self.prepare(), 0)
        for name in (zcode.RESULT_FILE, zcode.REVIEW_FILE, zcode.FAILURE_FILE):
            self.assertFalse((self.work / name).exists(), name)

    def test_the_diff_and_the_rules_come_from_the_common_ancestor(self):
        self.assertEqual(self.prepare(), 0)
        self.assertIn(("merge-base", TASK["baseRefOid"], TASK["headRefOid"]), fake_git.calls)
        self.assertIn(("diff", "--no-color", "--no-textconv", FORK, TASK["headRefOid"]), fake_git.calls)
        self.assertIn(("show", FORK + ":AGENTS.md"), fake_git.calls)
        fetch = next(call for call in fake_git.calls if call[0] == "fetch")
        self.assertEqual(fetch[1:5], ("--no-tags", "--quiet", "--depth", "50"))
        prompt = (self.work / "prompt.md").read_text(encoding="utf-8")
        self.assertIn(FORK, prompt)
        self.assertNotIn(TASK["baseRefOid"], prompt)

    def test_the_skills_come_from_the_head_unless_the_repository_takes_them_from_the_base(self):
        checkout = Path(self.args.checkout).resolve()
        with mock.patch.dict(os.environ):
            os.environ.pop("ZCODE_REVIEW_SKILLS_REVISION", None)
            self.assertEqual(self.prepare(), 0)
            prompt = (self.work / "prompt.md").read_text(encoding="utf-8")
            self.assertIn("Каталог и файлы навыков читай в HEAD PR.", prompt)
            self.assertNotIn("из базового коммита командой", prompt)
            with mock.patch.dict(os.environ, {"ZCODE_REVIEW_SKILLS_REVISION": "base"}):
                self.assertEqual(self.prepare(), 0)
            prompt = (self.work / "prompt.md").read_text(encoding="utf-8")
            self.assertIn("читай из базового коммита командой `git -C {} show {}:<путь>`".format(checkout, FORK),
                          prompt)
            self.assertIn("только материал diff", prompt)
            self.assertNotIn("читай в HEAD PR", prompt)
            self.assertNotIn("{{", prompt)
            self.assertNotIn(TASK["baseRefOid"], prompt)

    def test_an_unknown_revision_of_the_skills_is_refused(self):
        with mock.patch.dict(os.environ, {"ZCODE_REVIEW_SKILLS_REVISION": "main"}):
            with self.assertRaises(zcode.ReviewError) as refused:
                self.prepare()
        self.assertIn("main", str(refused.exception))
        self.assertFalse((self.work / "prompt.md").exists())

    def test_the_history_is_deepened_until_the_common_ancestor_is_found(self):
        attempts = []

        def far_away(checkout, *args, workflow_token=False):
            if args[0] == "merge-base":
                attempts.append(1)
                if len(attempts) < 3:
                    raise zcode.ReviewError("git merge-base failed")
            return fake_git(checkout, *args)

        def never(checkout, *args, workflow_token=False):
            if args[0] == "merge-base":
                raise zcode.ReviewError("git merge-base failed")
            return fake_git(checkout, *args)

        self.assertEqual(self.prepare(git=far_away), 0)
        depths = [call[call.index("--depth") + 1] for call in fake_git.calls if call[0] == "fetch"]
        self.assertEqual(depths, ["50", "100", "200"])
        with self.assertRaisesRegex(zcode.ReviewError, "branched from is not found"):
            self.prepare(git=never)
        depths = [call[call.index("--depth") + 1] for call in fake_git.calls if call[0] == "fetch"]
        self.assertEqual(depths[-1], "1600")

    def test_refuses_a_checkout_that_is_not_at_the_head(self):
        def stale(checkout, *args, workflow_token=False):
            return (TASK["baseRefOid"] + "\n").encode() if args[:2] == ("rev-parse", "HEAD") \
                else fake_git(checkout, *args)
        with self.assertRaisesRegex(zcode.ReviewError, "pull request head is"):
            self.prepare(git=stale)

    def test_refuses_an_empty_diff(self):
        def empty(checkout, *args, workflow_token=False):
            return b"" if args[0] == "diff" else fake_git(checkout, *args)
        with self.assertRaisesRegex(zcode.ReviewError, "diff .* is empty"):
            self.prepare(git=empty)

    def test_refuses_a_pull_request_without_rules_in_its_base(self):
        def no_rules(checkout, *args, workflow_token=False):
            if args[0] == "show":
                raise zcode.ReviewError("git show failed")
            return fake_git(checkout, *args)
        with self.assertRaisesRegex(zcode.ReviewError, "neither AGENTS.md nor README.md"):
            self.prepare(git=no_rules)

    def test_refuses_short_commit_ids(self):
        task = dict(TASK, headRefOid="9560356")
        with self.assertRaisesRegex(zcode.ReviewError, "full head and base commit ids"):
            self.prepare(task=task)

    def test_refuses_a_pull_request_that_is_no_longer_open(self):
        for state in ("MERGED", "CLOSED", None):
            with self.subTest(state=state), self.assertRaisesRegex(zcode.ReviewError, "no longer takes a review"):
                self.prepare(task=dict(TASK, state=state))

    def test_only_the_pull_requests_of_the_owner_and_of_the_members_are_reviewed(self):
        for association in ("NONE", "CONTRIBUTOR", "FIRST_TIME_CONTRIBUTOR", "COLLABORATOR"):
            with self.subTest(association=association), self.assertRaisesRegex(zcode.ReviewError, "opened by"):
                self.prepare(association=association)
        self.assertEqual(self.prepare(association="OWNER"), 0)

    def test_the_one_who_asked_for_the_review_is_trusted_on_their_own_pull_request(self):
        # The token of the job does not see a private membership in the organization: GitHub reports it as
        # CONTRIBUTOR.
        task = dict(TASK, author={"login": "avtomon"})
        for association in ("MEMBER", "OWNER"):
            with self.subTest(comment_association=association):
                self.assertEqual(
                    self.prepare(task=task, association="CONTRIBUTOR", comment=("avtomon", association)), 0)

    def test_the_one_who_asked_vouches_for_nobody_else_and_needs_a_trusted_association(self):
        task = dict(TASK, author={"login": "avtomon"})
        for comment in (("someone-else", "MEMBER"), ("avtomon", "CONTRIBUTOR"), ("avtomon", "")):
            with self.subTest(comment=comment), self.assertRaisesRegex(zcode.ReviewError, "opened by avtomon"):
                self.prepare(task=task, association="CONTRIBUTOR", comment=comment)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        (self.work / "prompt.md").write_text("промпт", encoding="utf-8")
        self.args = types.SimpleNamespace(work=str(self.work), timeout=5)

    def test_the_model_runs_restricted_from_an_empty_directory(self):
        seen = {}

        def agent(argv, env, cwd, work, timeout):
            seen.update(argv=argv, env=env, cwd=cwd, timeout=timeout)
            (Path(work) / zcode.RESULT_FILE).write_text("{}", encoding="utf-8")
            return 0

        with mock.patch.object(zcode, "run_agent", side_effect=agent), \
                mock.patch.dict(zcode.os.environ, {"ZCODE_REVIEW_PROVIDER_CONFIG": "/p.json",
                                                   "ZCODE_REVIEW_DENY_TOOLS": "NewTool, Other"}, clear=True), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(zcode.review(self.args), 0)
        self.assertEqual(seen["cwd"], self.work.resolve() / "agent")
        self.assertEqual(list((self.work / "agent").iterdir()), [])
        self.assertEqual(seen["timeout"], 5)
        self.assertEqual(seen["argv"][-1].split(" ")[-2:], ["NewTool", "Other"])
        self.assertEqual(seen["argv"][:2], ["/usr/local/bin/node",
                                            "/Applications/ZCode.app/Contents/Resources/glm/zcode.cjs"])
        for flag in ("--mode", "yolo", "--no-color", "--toolsearch-mode", "off", "--disallowed-tools"):
            self.assertIn(flag, seen["argv"])
        self.assertEqual(seen["env"]["GH_TOKEN"], zcode.NO_TOKEN)
        self.assertEqual(seen["env"]["GITHUB_TOKEN"], zcode.NO_TOKEN)
        self.assertNotIn("GH_CONFIG_DIR", seen["env"])

    def test_a_result_too_large_is_an_error(self):
        (self.work / zcode.RESULT_FILE).write_text('{"summary": "слишком длинная сводка"}', encoding="utf-8")
        with mock.patch.object(zcode, "run_agent", return_value=0), \
                mock.patch.dict(zcode.os.environ, {"ZCODE_REVIEW_PROVIDER_CONFIG": "/p.json"}, clear=True), \
                redirect_stdout(io.StringIO()), mock.patch.object(zcode, "MAX_RESULT_BYTES", 10):
            with self.assertRaisesRegex(zcode.ReviewError, "larger than"):
                zcode.review(self.args)

    def test_no_result_is_an_error(self):
        with mock.patch.object(zcode, "run_agent", return_value=3), \
                mock.patch.dict(zcode.os.environ, {"ZCODE_REVIEW_PROVIDER_CONFIG": "/p.json"}, clear=True), \
                redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(zcode.ReviewError, "wrote no"):
                zcode.review(self.args)

    def test_the_prompt_has_to_be_prepared_first(self):
        (self.work / "prompt.md").unlink()
        with mock.patch.object(zcode, "run_agent") as agent, self.assertRaisesRegex(
                zcode.ReviewError, "run prepare first"):
            zcode.review(self.args)
        agent.assert_not_called()


class ProcessWrapperTests(unittest.TestCase):
    def test_run_agent_captures_the_output_and_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            code = zcode.run_agent(["/bin/sh", "-c", "echo out; echo err >&2; exit 4"], {}, work, work, 30)
            self.assertEqual(code, 4)
            self.assertEqual((work / "stdout.txt").read_bytes(), b"out\n")
            self.assertEqual((work / "stderr.txt").read_bytes(), b"err\n")

    def test_run_agent_stops_the_whole_process_group_on_timeout(self):
        marker = "zcode-review-test-{}".format(os.getpid())
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            started = time.monotonic()
            code = zcode.run_agent(["/bin/sh", "-c", "trap '' TERM; sleep 60 # " + marker], {}, work, work, 1)
            self.assertEqual(code, 124)
            self.assertLess(time.monotonic() - started, 20)
        time.sleep(0.5)
        result = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), "", "the stopped model left a child behind")

    def background_child_is_gone(self, script, timeout):
        """Runs a command that starts a child in the background and records its pid in $PIDFILE. Returns the exit
        code once that child is gone, and fails while it is still running."""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pid_file = work / "child.pid"
            code = zcode.run_agent(["/bin/sh", "-c", script], {"PIDFILE": str(pid_file)}, work, work, timeout)
            pid = int(pid_file.read_text())
        for _ in range(30):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return code
            time.sleep(0.1)
        self.fail("the child the command started in the background (pid {}) is still running".format(pid))

    def test_run_agent_stops_a_child_that_outlives_its_parent(self):
        # The parent dies on TERM at once; the child ignores TERM and would outlive it.
        code = self.background_child_is_gone('(trap "" TERM; sleep 60) & echo $! > "$PIDFILE"; wait', 1)
        self.assertEqual(code, 124)

    def test_run_agent_stops_what_the_model_left_in_the_background(self):
        code = self.background_child_is_gone('(sleep 60) & echo $! > "$PIDFILE"', 30)
        self.assertEqual(code, 0)

    def test_post_sends_json_through_a_real_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            received = folder / "received.json"
            (folder / "gh").write_text('#!/bin/sh\n/bin/cat > "{}"\n'.format(received), encoding="utf-8")
            (folder / "gh").chmod(0o755)
            with mock.patch.dict(zcode.os.environ, {"PATH": str(folder)}):
                zcode.post("x", {"a": "Привет", "b": ["я", "ты"]})
            self.assertEqual(json.loads(received.read_text(encoding="utf-8")), {"a": "Привет", "b": ["я", "ты"]})

    def test_a_command_that_does_not_finish_is_an_error_of_its_own(self):
        stalled = subprocess.TimeoutExpired(cmd=["gh"], timeout=120)
        with mock.patch.object(zcode.subprocess, "run", side_effect=stalled):
            with self.assertRaisesRegex(zcode.ReviewError, "`gh pr view` did not finish: TimeoutExpired"):
                zcode.gh("pr", "view", "7")
            with self.assertRaisesRegex(zcode.ReviewError, "`gh api POST x` did not finish: TimeoutExpired"):
                zcode.post("x", {"a": 1})
            with self.assertRaisesRegex(zcode.ReviewError, "`git rev-parse` did not finish: TimeoutExpired"):
                zcode.git(Path("."), "rev-parse", "HEAD")
        with mock.patch.object(zcode.subprocess, "run", side_effect=OSError("no such file")), \
                self.assertRaisesRegex(zcode.ReviewError, "did not finish: OSError"):
            zcode.gh("pr", "view", "7")

    def test_git_runs_without_the_user_s_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            created = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test",
                                      "commit", "--allow-empty", "-qm", "init"], capture_output=True)
            self.assertEqual(created.returncode, 0, created.stderr)
            with mock.patch.dict(zcode.os.environ, {"GIT_DIR": "/nonexistent", "GIT_CONFIG": "/nonexistent",
                                                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.bare",
                                                    "GIT_CONFIG_VALUE_0": "true"}):
                head = zcode.git(repo, "rev-parse", "HEAD").decode().strip()
            self.assertRegex(head, "[0-9a-f]{40}")
            with self.assertRaisesRegex(zcode.ReviewError, "`git rev-parse` failed"):
                zcode.git(repo, "rev-parse", "no-such-revision")
            with self.assertRaisesRegex(zcode.ReviewError, "`git show` failed"):
                zcode.git(repo, "show", "HEAD:README.md")

    def test_gh_and_post_report_a_failure(self):
        failed = subprocess.CompletedProcess(["gh"], 1, "", " HTTP 401: Bad credentials \n")
        with mock.patch.object(zcode.subprocess, "run", return_value=failed) as run:
            with self.assertRaisesRegex(zcode.ReviewError, "`gh pr view` failed: HTTP 401"):
                zcode.gh("pr", "view", "7")
            with self.assertRaisesRegex(zcode.ReviewError, "`gh api POST x` failed"):
                zcode.post("x", {"a": 1})
        self.assertEqual(run.call_args_list[1].args[0], ["gh", "api", "-X", "POST", "x", "--input", "-"])
        self.assertEqual(json.loads(run.call_args_list[1].kwargs["input"]), {"a": 1})

    def test_ok_output(self):
        ok = subprocess.CompletedProcess(["gh"], 0, "out", "")
        with mock.patch.object(zcode.subprocess, "run", return_value=ok):
            self.assertEqual(zcode.gh("pr", "view", "7"), "out")


class CollectTests(unittest.TestCase):
    """`collect` is the last step of the job on the runner: it may not post, so what can be posted is written for
    the publishing job, and whatever is wrong is written as the reason to show."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        (self.work / "task.json").write_text(json.dumps(TASK), encoding="utf-8")
        (self.work / "pr.diff").write_bytes(DIFF)
        self.args = types.SimpleNamespace(work=str(self.work))

    def collect(self, result=None):
        if result is not None:
            (self.work / zcode.RESULT_FILE).write_text(
                result if isinstance(result, str) else json.dumps(result, ensure_ascii=False), encoding="utf-8")
        err = io.StringIO()
        with redirect_stderr(err):
            code = zcode.collect(self.args)
        return code, err.getvalue()

    def read_failure(self):
        return (self.work / zcode.FAILURE_FILE).read_text(encoding="utf-8")

    def test_the_result_becomes_one_line_for_the_publishing_job(self):
        code, err = self.collect({"summary": "сводка", "comments": [
            {"path": "app/a.kt", "line": 12, "body": "на строке"},
            {"path": "app/a.kt", "line": 5, "body": "вне diff"}]})
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertFalse((self.work / zcode.FAILURE_FILE).exists())
        raw = (self.work / zcode.REVIEW_FILE).read_bytes()
        self.assertEqual(raw.count(b"\n"), 1, "one line, and it ends with a newline: the workflow hands the file "
                                              "over between two markers that stand on lines of their own")
        self.assertTrue(raw.endswith(b"\n"))
        review, extra = json.loads(raw)["review"], json.loads(raw)["comments"]
        self.assertEqual(review["commit_id"], TASK["headRefOid"])
        self.assertEqual(review["event"], "COMMENT")
        self.assertEqual(review["comments"], [{"path": "app/a.kt", "line": 12, "side": "RIGHT", "body": "на строке"}])
        self.assertIn("- `app/a.kt:5` — вне diff", review["body"])
        self.assertTrue(review["body"].endswith("базового коммита._"))
        self.assertEqual(extra, [])

    def test_long_findings_outside_the_diff_travel_as_comments_after_the_review(self):
        comments = [{"path": "a.kt", "line": 999, "body": "вне diff {}: {}".format(n, "x" * zcode.MAX_COMMENT_CHARS)}
                    for n in range(1, 13)]
        code, _ = self.collect({"summary": "сводка", "comments": comments})
        self.assertEqual(code, 0)
        review, extra = json.loads((self.work / zcode.REVIEW_FILE).read_text(encoding="utf-8")).values()
        self.assertNotIn("comments", review)
        self.assertGreater(len(extra), 1)
        for body in extra:
            self.assertLessEqual(len(body), zcode.MAX_BODY_CHARS)
        for comment in comments:
            # validate_review cuts a body to its limit and marks the cut; that is the only difference
            text = comment["body"][:zcode.MAX_COMMENT_CHARS - 1] + "…"
            self.assertIn("- `a.kt:999` — " + text, "\n\n".join(extra))

    def test_an_unusable_result_fails_the_step_and_keeps_the_reason(self):
        for result, reason in ((None, "нет файла zcode-review.json"), ("не json", "корректным JSON"),
                               ("[]", "not an object"), ('{"summary": ""}', "`summary` is missing"),
                               ('{"summary": "s", "comments": {}}', "`comments` is not a list")):
            with self.subTest(result=result):
                for stale in (zcode.RESULT_FILE, zcode.REVIEW_FILE, zcode.FAILURE_FILE):
                    (self.work / stale).unlink(missing_ok=True)
                code, err = self.collect(result)
                self.assertEqual(code, 1, "a review that is not published is a failed step")
                kept = self.read_failure()
                self.assertIn(reason, kept)
                self.assertTrue(kept.endswith("\n"), "the reason is one line that ends with a newline")
                self.assertNotIn("\n", kept[:-1])
                self.assertIn(reason, err)
                self.assertFalse((self.work / zcode.REVIEW_FILE).exists())

    def test_the_reason_of_an_earlier_step_wins_over_a_missing_file(self):
        (self.work / "task.json").unlink()
        reason = "the model wrote no zcode-review.json (exit code 124)\n"
        (self.work / zcode.FAILURE_FILE).write_text(reason, encoding="utf-8")
        code, _ = self.collect(None)
        self.assertEqual(code, 1)
        self.assertEqual(self.read_failure(), reason, "the reason of the earlier step is handed over as it is")

    def test_a_missing_file_is_named_without_its_path(self):
        # The text goes to a public pull request: the path on the runner stays in the job log.
        (self.work / "task.json").unlink()
        code, _ = self.collect({"summary": "s", "comments": []})
        self.assertEqual(code, 1)
        self.assertEqual(self.read_failure(),
                         "нет файла task.json (шаг подготовки или ревью не завершился)\n")

    def test_a_result_too_large_for_the_handover_fails_visibly(self):
        with mock.patch.object(zcode, "MAX_HANDOFF_BYTES", 10):
            code, _ = self.collect({"summary": "s", "comments": []})
        self.assertEqual(code, 1)
        self.assertIn("не помещается в передачу между заданиями", self.read_failure())
        self.assertFalse((self.work / zcode.REVIEW_FILE).exists())

    def test_a_long_review_fits_into_the_handover_and_a_longer_one_fails_visibly(self):
        # The workflow passes the result as one string of the environment of the publishing runner, which holds at
        # most 128 KiB: a review up to MAX_HANDOFF_BYTES travels whole, a larger one is refused with the reason.
        def findings(count):
            return [{"path": "a.kt", "line": 999, "body": "замечание {:02d}: {}".format(n, "ж" * 6000)}
                    for n in range(1, count + 1)]

        code, _ = self.collect({"summary": "ж" * 5000, "comments": findings(8)})
        self.assertEqual(code, 0)
        raw = (self.work / zcode.REVIEW_FILE).read_bytes()
        self.assertLessEqual(len(raw), zcode.MAX_HANDOFF_BYTES + 1)
        self.assertEqual(json.loads(raw)["review"]["commit_id"], TASK["headRefOid"])
        code, _ = self.collect({"summary": "сводка", "comments": findings(20)})
        self.assertEqual(code, 1, "twenty long findings do not fit into one string of the environment")
        self.assertIn("не помещается в передачу между заданиями", self.read_failure())
        self.assertIn(str(zcode.MAX_HANDOFF_BYTES), self.read_failure())

    def test_the_size_of_the_handover_is_taken_in_bytes_and_not_in_signs(self):
        # The limit belongs to bytes, as the environment does: this result is 382 signs and 579 bytes in UTF-8,
        # because Cyrillic takes two bytes.
        with mock.patch.object(zcode, "MAX_HANDOFF_BYTES", 500):
            code, _ = self.collect({"summary": "ж" * 150, "comments": []})
        self.assertEqual(code, 1, "579 bytes do not fit into 500")
        with mock.patch.object(zcode, "MAX_HANDOFF_BYTES", 600):
            code, _ = self.collect({"summary": "ж" * 150, "comments": []})
        self.assertEqual(code, 0)

    def test_the_reason_is_cut_and_made_one_line(self):
        with mock.patch.object(zcode, "validate_review", side_effect=zcode.ReviewError("строка\n   вторая  " + "д" * 1000)):
            code, _ = self.collect({"summary": "s", "comments": []})
        self.assertEqual(code, 1)
        kept = self.read_failure()
        self.assertEqual(kept, "строка вторая " + "д" * (zcode.MAX_REASON_CHARS - 14) + "\n")


class PublishTests(unittest.TestCase):
    """`publish` runs in the second job, on a GitHub-hosted runner: it finds what the first job handed over and
    posts it, or says why there is nothing to post."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.args = types.SimpleNamespace(pr=7, repository=REPOSITORY, work=str(self.work),
                                          run_url="https://example.test/run/1", dry_run=True)

    def hand_over(self, review=None, failure=None):
        """What the publishing job finds in its work directory. The workflow writes both files even when the first
        job left nothing, so they are written as empty files when there is no text."""
        for name, text in ((zcode.REVIEW_FILE, review), (zcode.FAILURE_FILE, failure)):
            if not isinstance(text, str):
                text = "" if text is None else json.dumps(text, ensure_ascii=False)
            (self.work / name).write_text(text, encoding="utf-8")

    def from_model(self, data):
        """The handover as `collect` writes it for a result of the model."""
        summary, comments, dropped = zcode.validate_review(data)
        payload, extra = zcode.build_review(TASK, summary, comments, zcode.changed_lines(DIFF), dropped)
        self.hand_over(review={"review": payload, "comments": extra})

    def publish(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = zcode.publish(self.args)
        return code, out.getvalue()

    def review_payload(self, body="сводка"):
        return {"commit_id": TASK["headRefOid"], "event": "COMMENT", "body": body}

    def test_posts_the_review_and_then_the_comments_after_it(self):
        self.args.dry_run = False
        payload = dict(self.review_payload(), comments=[{"path": "app/a.kt", "line": 12, "side": "RIGHT", "body": "x"}])
        self.hand_over(review={"review": payload, "comments": ["первый", "второй"]})
        with mock.patch.object(zcode, "post") as post:
            code, _ = self.publish()
        self.assertEqual(code, 0)
        self.assertEqual(post.call_args_list, [
            mock.call("repos/fin-assist/example/pulls/7/reviews", payload),
            mock.call("repos/fin-assist/example/issues/7/comments", {"body": "первый"}),
            mock.call("repos/fin-assist/example/issues/7/comments", {"body": "второй"}),
        ])

    def test_a_review_with_nothing_after_it_is_posted_once(self):
        self.args.dry_run = False
        payload = self.review_payload()
        self.hand_over(review={"review": payload, "comments": []})
        with mock.patch.object(zcode, "post") as post:
            self.assertEqual(self.publish()[0], 0)
        post.assert_called_once_with("repos/fin-assist/example/pulls/7/reviews", payload)

    def test_the_review_wins_when_a_reason_arrived_as_well(self):
        self.args.dry_run = False
        payload = self.review_payload()
        self.hand_over(review={"review": payload, "comments": []}, failure="устаревшая причина")
        with mock.patch.object(zcode, "post") as post:
            self.assertEqual(self.publish()[0], 0)
        post.assert_called_once_with("repos/fin-assist/example/pulls/7/reviews", payload)

    def test_dry_run_prints_the_review_and_the_comments_after_it(self):
        self.hand_over(review={"review": self.review_payload(), "comments": ["за рецензией"]}, failure="не печатается")
        code, out = self.publish()
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.split("\n--- отдельный комментарий ---\n")[0]), self.review_payload())
        self.assertIn("--- отдельный комментарий ---\nза рецензией", out)
        self.assertNotIn("не печатается", out)

    def test_a_rejected_review_becomes_a_comment_that_keeps_the_inline_findings(self):
        self.args.dry_run = False
        self.from_model({"summary": "сводка", "comments": [{"path": "app/a.kt", "line": 12, "body": "на строке"}]})
        answers = [zcode.ReviewError("422 line must be part of the diff"), None]
        with mock.patch.object(zcode, "post", side_effect=answers) as post, redirect_stdout(io.StringIO()):
            code, _ = self.publish()
        self.assertEqual(code, 0)
        self.assertEqual(post.call_count, 2)
        endpoint, payload = post.call_args_list[1].args
        self.assertEqual(endpoint, "repos/fin-assist/example/issues/7/comments")
        self.assertIn("**Замечания к изменённым строкам**", payload["body"])
        self.assertIn("- `app/a.kt:12` — на строке", payload["body"])
        self.assertIn("Inline-замечания не отправлены: 422 line must be part of the diff", payload["body"])
        self.assertLessEqual(len(payload["body"]), zcode.MAX_BODY_CHARS)

    def test_the_fallback_fits_into_one_comment_when_it_can(self):
        payload = {"body": "сводка", "comments": [{"path": "a.kt", "line": 1, "body": "важно"}]}
        self.assertEqual(zcode.plain_comments(payload, "причина"), [
            "сводка\n\n---\n**Замечания к изменённым строкам**:\n\n- `a.kt:1` — важно"
            "\n\n---\n_Inline-замечания не отправлены: причина._"])
        self.assertEqual(zcode.plain_comments({"body": "сводка"}, "причина"),
                         ["сводка\n\n---\n_Inline-замечания не отправлены: причина._"])

    def test_the_fallback_never_cuts_the_body_of_the_review(self):
        body = "с" * (zcode.MAX_BODY_CHARS - 10)
        payload = {"body": body, "comments": [{"path": "a.kt", "line": 1, "body": "важно"}]}
        bodies = zcode.plain_comments(payload, "причина")
        self.assertEqual(bodies[0], body)
        self.assertTrue(bodies[1].startswith("---\n_Inline-замечания не отправлены: причина._"))
        self.assertIn("- `a.kt:1` — важно", bodies[1])
        self.assertEqual(zcode.plain_comments({"body": body}, "причина"),
                         [body, "---\n_Inline-замечания не отправлены: причина._"])

    def test_the_fallback_puts_the_note_before_the_findings(self):
        payload = {"body": "с" * 100,
                   "comments": [{"path": "a.kt", "line": n, "body": "x" * zcode.MAX_COMMENT_CHARS}
                                for n in range(1, 13)]}
        bodies = zcode.plain_comments(payload, "причина")
        self.assertEqual(bodies[0], payload["body"] + "\n\n---\n_Inline-замечания не отправлены: причина._")
        self.assertTrue(bodies[1].startswith("---\n**Замечания к изменённым строкам**"))
        for n in range(1, 13):
            self.assertIn("- `a.kt:{}` — {}".format(n, "x" * zcode.MAX_COMMENT_CHARS), "\n\n".join(bodies))

    def test_many_long_findings_are_split_into_several_comments_and_none_is_cut(self):
        comments = [{"path": "a.kt", "line": n, "body": "замечание {}: {}".format(n, "x" * zcode.MAX_COMMENT_CHARS)}
                    for n in range(1, 13)]
        bodies = zcode.plain_comments({"body": "сводка", "comments": comments}, "причина")
        self.assertGreater(len(bodies), 1)
        for body in bodies:
            self.assertLessEqual(len(body), zcode.MAX_BODY_CHARS)
        for comment in comments:
            self.assertIn("- `a.kt:{}` — {}".format(comment["line"], comment["body"]), "\n\n".join(bodies))

    def test_a_rejected_review_with_many_findings_posts_them_all(self):
        self.args.dry_run = False
        comments = [{"path": "app/a.kt", "line": 10, "body": "тело {}: {}".format(n, "y" * zcode.MAX_COMMENT_CHARS)}
                    for n in range(1, 13)]
        self.from_model({"summary": "сводка", "comments": comments})
        posted = []

        def record(endpoint, payload):
            if endpoint.endswith("/reviews"):
                raise zcode.ReviewError("422 line must be part of the diff")
            posted.append(payload["body"])

        with mock.patch.object(zcode, "post", side_effect=record), redirect_stdout(io.StringIO()):
            self.assertEqual(self.publish()[0], 0)
        self.assertGreater(len(posted), 1)
        for comment in comments:
            # validate_review cuts a body to its limit and marks the cut; that is the only difference
            text = comment["body"][:zcode.MAX_COMMENT_CHARS - 1] + "…"
            self.assertIn("- `app/a.kt:10` — " + text, "\n\n".join(posted))

    def test_long_findings_outside_the_diff_are_all_posted(self):
        self.args.dry_run = False
        comments = [{"path": "app/a.kt", "line": 999, "body": "вне diff {}: {}".format(n, "y" * zcode.MAX_COMMENT_CHARS)}
                    for n in range(1, 13)]
        self.from_model({"summary": "сводка", "comments": comments})
        with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
            self.assertEqual(self.publish()[0], 0)
        calls = post.call_args_list
        self.assertTrue(calls[0].args[0].endswith("/pulls/7/reviews"))
        self.assertGreater(len(calls), 2)
        self.assertTrue(all(call.args[0].endswith("/issues/7/comments") for call in calls[1:]))
        for call in calls:
            self.assertLessEqual(len(call.args[1]["body"]), zcode.MAX_BODY_CHARS)
        posted = "\n\n".join(call.args[1]["body"] for call in calls[1:])
        for comment in comments:
            text = comment["body"][:zcode.MAX_COMMENT_CHARS - 1] + "…"
            self.assertIn("- `app/a.kt:999` — " + text, posted)

    def test_a_rejected_review_posts_the_findings_outside_the_diff_too(self):
        self.args.dry_run = False
        self.from_model({"summary": "сводка", "comments": [
            {"path": "app/a.kt", "line": 12, "body": "на строке"},
            {"path": "app/a.kt", "line": 999, "body": "вне diff"}]})
        posted = []

        def record(endpoint, payload):
            if endpoint.endswith("/reviews"):
                raise zcode.ReviewError("422 line must be part of the diff")
            posted.append(payload["body"])

        with mock.patch.object(zcode, "post", side_effect=record), redirect_stdout(io.StringIO()):
            self.assertEqual(self.publish()[0], 0)
        self.assertEqual(len(posted), 1)
        self.assertIn("- `app/a.kt:12` — на строке", posted[0])
        self.assertIn("- `app/a.kt:999` — вне diff", posted[0])

    def test_a_rejected_review_near_the_limit_keeps_the_findings_outside_the_diff(self):
        self.args.dry_run = False
        outside = [{"path": "o.kt", "line": 900, "body": "ВНЕ{:02d}".format(n) + "x" * 6455} for n in range(10)]
        inside = {"path": "app/a.kt", "line": 12, "body": "на строке"}
        self.from_model({"summary": "ok", "comments": outside + [inside]})
        posted = []

        def record(endpoint, payload):
            if endpoint.endswith("/reviews"):
                raise zcode.ReviewError("422 " + "e" * 300)
            posted.append(payload["body"])

        with mock.patch.object(zcode, "post", side_effect=record), redirect_stdout(io.StringIO()):
            self.assertEqual(self.publish()[0], 0)
        self.assertGreater(len(posted), 1)
        self.assertTrue(posted[0].startswith("ok"), "the body of the review is posted from its first character")
        for body in posted:
            self.assertLessEqual(len(body), zcode.MAX_BODY_CHARS)
        for comment in outside:
            self.assertIn("- `o.kt:900` — {}".format(comment["body"]), "\n\n".join(posted))
        self.assertIn("- `app/a.kt:12` — на строке", "\n\n".join(posted))
        self.assertIn("Inline-замечания не отправлены: 422", "\n\n".join(posted))

    def test_a_comment_after_the_review_that_is_rejected_is_reported(self):
        posted = []
        rejected = []

        def record(endpoint, payload):
            if len(posted) == 1 and not rejected:  # the second comment is rejected, once
                rejected.append(1)
                raise zcode.ReviewError("422 too long")
            posted.append(payload["body"])

        with mock.patch.object(zcode, "post", side_effect=record), redirect_stderr(io.StringIO()):
            self.assertEqual(zcode.post_comments("x", ["первый", "второй", "третий"], after_review=True), 1)
        self.assertEqual(posted[:2], [
            "первый", "ZCode не смог отправить часть замечаний: не отправлены последние 2 из 3 сообщений после "
            "ревью. Подробности — в журнале запуска."])
        posted.clear()
        with mock.patch.object(zcode, "post", side_effect=record):
            self.assertEqual(zcode.post_comments("x", ["первый", "второй"], after_review=True), 0)
        self.assertEqual(posted, ["первый", "второй"])
        with mock.patch.object(zcode, "post") as post:
            self.assertEqual(zcode.post_comments("x", [], after_review=False), 0)
        post.assert_not_called()

    def test_when_nothing_reaches_the_pull_request_the_notice_says_so(self):
        self.args.dry_run = False
        self.from_model({"summary": "сводка", "comments": [{"path": "app/a.kt", "line": 12, "body": "на строке"}]})
        posted = []
        attempts = []

        def record(endpoint, payload):  # the review and the first comment that replaces it are both rejected
            if endpoint.endswith("/reviews"):
                raise zcode.ReviewError("422 rejected")
            attempts.append(1)
            if len(attempts) == 1:
                raise zcode.ReviewError("422 rejected")
            posted.append(payload["body"])

        with mock.patch.object(zcode, "post", side_effect=record), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(self.publish()[0], 1)
        self.assertEqual(posted, ["ZCode не смог опубликовать ревью и его замечания: не отправлено ни одно из 1 "
                                  "сообщений. Подробности — в журнале запуска."])

    def many_long_findings_outside_the_diff(self):
        self.from_model({"summary": "сводка", "comments": [
            {"path": "app/a.kt", "line": 999, "body": "вне diff {}: {}".format(n, "z" * zcode.MAX_COMMENT_CHARS)}
            for n in range(1, 13)]})

    def gh_that_stalls(self, posted, stalled):
        """Stands in for the `gh` of post(): the requests whose numbers are in `stalled` do not finish, the
        others record their endpoint and payload."""
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            if len(calls) in stalled:
                raise subprocess.TimeoutExpired(cmd=argv, timeout=120)
            posted.append((argv[4], json.loads(kwargs["input"])))
            return subprocess.CompletedProcess(argv, 0, "", "")

        return calls, run

    def test_a_review_post_that_does_not_finish_falls_back_and_a_stalled_comment_is_reported(self):
        self.args.dry_run = False
        self.many_long_findings_outside_the_diff()
        posted = []
        calls, run = self.gh_that_stalls(posted, stalled={1, 2})  # the review and the first comment after it
        with mock.patch.object(zcode.subprocess, "run", side_effect=run), redirect_stderr(io.StringIO()):
            self.assertEqual(self.publish()[0], 1)
        self.assertEqual(len(calls), 3)
        self.assertTrue(all(argv[4].endswith("/issues/7/comments") for argv in calls[1:]))
        self.assertEqual(len(posted), 1)
        self.assertTrue(posted[0][1]["body"].startswith("ZCode не смог опубликовать ревью и его замечания: "
                                                       "не отправлено ни одно из"))

    def test_a_comment_after_a_posted_review_that_does_not_finish_is_reported(self):
        self.args.dry_run = False
        self.many_long_findings_outside_the_diff()
        posted = []
        calls, run = self.gh_that_stalls(posted, stalled={2})  # the first comment after the review
        with mock.patch.object(zcode.subprocess, "run", side_effect=run), redirect_stderr(io.StringIO()):
            self.assertEqual(self.publish()[0], 1)
        self.assertEqual(calls[0][4], "repos/fin-assist/example/pulls/7/reviews")
        self.assertEqual(posted[1:], [("repos/fin-assist/example/issues/7/comments", {
            "body": "ZCode не смог отправить часть замечаний: не отправлены последние 2 из 2 сообщений после ревью. "
                    "Подробности — в журнале запуска."})])

    def test_the_failure_reason_goes_to_the_pull_request(self):
        self.args.dry_run = False
        reason = "the pull request is opened by avtomon (CONTRIBUTOR), not by the owner or a member of the organization"
        self.hand_over(failure=reason)
        with mock.patch.object(zcode, "post") as post:
            code, out = self.publish()
        self.assertEqual(code, 3)
        post.assert_called_once_with("repos/fin-assist/example/issues/7/comments", mock.ANY)
        body = post.call_args.args[1]["body"]
        self.assertIn("ZCode не смог выполнить ревью этого PR: " + reason + ".", body)
        self.assertIn("https://example.test/run/1", body)
        self.assertIn("ZCode не смог выполнить ревью этого PR: " + reason, out)

    def test_a_failure_is_printed_alone_on_a_dry_run(self):
        self.hand_over(failure="причина")
        code, out = self.publish()
        self.assertEqual(code, 3)
        self.assertIn("ZCode не смог выполнить ревью этого PR: причина.", out)

    def test_without_any_result_the_pull_request_is_still_told(self):
        # The first job never reached its last step: the runner went away or the review timed out at the job level.
        self.args.dry_run = False
        self.hand_over()
        with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
            code, _ = self.publish()
        self.assertEqual(code, 3)
        post.assert_called_once_with("repos/fin-assist/example/issues/7/comments", mock.ANY)
        body = post.call_args.args[1]["body"]
        self.assertIn("нет результата: шаг подготовки или ревью не завершился", body)
        self.assertIn("https://example.test/run/1", body)

    def test_a_damaged_handover_is_a_notice_and_never_a_post(self):
        # GitHub cut the outputs, or the files were mixed up: nothing of it may reach the pull request as a review.
        self.args.dry_run = False
        for review in ('{"review": ', "[]", '{"review": "сводка", "comments": []}',
                       '{"review": {"body": "сводка"}, "comments": ["за ним", 5]}'):
            with self.subTest(review=review):
                self.hand_over(review=review)
                with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
                    code, _ = self.publish()
                self.assertEqual(code, 3)
                post.assert_called_once_with("repos/fin-assist/example/issues/7/comments", mock.ANY)
                self.assertIn("запись ревью не дошла до задания публикации целиком",
                              post.call_args.args[1]["body"])


class MainTests(unittest.TestCase):
    def test_an_error_is_reported_without_a_traceback(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                zcode, "prepare", side_effect=zcode.ReviewError("объяснение")), redirect_stderr(io.StringIO()) as err:
            code = zcode.main(["prepare", "--pr", "7", "--repository", "a/b", "--checkout", tmp, "--tools", tmp,
                               "--work", tmp])
        self.assertEqual(code, 1)
        self.assertIn("zcode-review: объяснение", err.getvalue())

    def test_a_missing_file_becomes_a_notice(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as out:
            code = zcode.main(["publish", "--pr", "7", "--repository", "a/b", "--work", tmp, "--dry-run"])
        self.assertEqual(code, 3)
        self.assertIn("нет результата", out.getvalue())

    def test_the_reason_of_a_failed_step_is_kept_for_the_notice(self):
        reason = "объяснение " + "д" * 1000
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                zcode, "prepare", side_effect=zcode.ReviewError(reason)), redirect_stderr(io.StringIO()):
            code = zcode.main(["prepare", "--pr", "7", "--repository", "a/b", "--checkout", tmp, "--tools", tmp,
                               "--work", tmp])
            kept = (Path(tmp) / zcode.FAILURE_FILE).read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertEqual(kept, reason[:zcode.MAX_REASON_CHARS] + "\n")

    def test_an_error_of_the_file_system_leaves_nothing_for_a_public_notice(self):
        error = OSError(2, "No such file", "/private/path-on-the-runner/prompt.md")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                zcode, "prepare", side_effect=error), redirect_stderr(io.StringIO()):
            code = zcode.main(["prepare", "--pr", "7", "--repository", "a/b", "--checkout", tmp, "--tools", tmp,
                               "--work", tmp])
            left = (Path(tmp) / zcode.FAILURE_FILE).exists()
        self.assertEqual(code, 1)
        self.assertFalse(left)

    def test_local_directories_do_not_reach_the_failure_reason(self):
        # The home directory of the runner is the owner's, and Git and gh quote the paths of the checkout. The link
        # gives a directory its two forms on every system, and the path of the link is the tail of the path behind
        # it, as `/var` is the tail of `/private/var` on macOS: the longer form has to be replaced first.
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "link")
            os.makedirs(os.path.join(tmp + "/x" + link, "tools"))
            os.symlink(tmp + "/x" + link, link)
            with mock.patch.object(zcode.os.path, "expanduser", return_value=home), mock.patch.object(
                    zcode, "prepare", side_effect=zcode.ReviewError(
                        "no provider configuration under {}/.zcode/v2/runtime/provider; cannot open {}/pr/.git/index"
                        ".lock; missing {}/tools/scripts/x.py and {}/y.py".format(
                            home, tmp, link, os.path.realpath(os.path.join(link, "tools"))))), \
                    redirect_stderr(io.StringIO()):
                code = zcode.main(["prepare", "--pr", "7", "--repository", "a/b", "--checkout", tmp + "/pr",
                                   "--tools", os.path.join(link, "tools"), "--work", tmp + "/work"])
                kept = (Path(tmp) / "work" / zcode.FAILURE_FILE).read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertEqual(kept, "no provider configuration under ~/.zcode/v2/runtime/provider; cannot open "
                               "<checkout>/.git/index.lock; missing <tools>/scripts/x.py and <tools>/y.py\n")

    def test_a_relative_directory_is_not_replaced_inside_words(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                zcode, "prepare", side_effect=zcode.ReviewError("`gh pr view` failed: check the network")), \
                redirect_stderr(io.StringIO()):
            code = zcode.main(["prepare", "--pr", "7", "--repository", "a/b", "--checkout", "pr", "--tools", "tools",
                               "--work", tmp])
            kept = (Path(tmp) / zcode.FAILURE_FILE).read_text(encoding="utf-8")
        self.assertEqual(code, 1)
        self.assertEqual(kept, "`gh pr view` failed: check the network\n")

    def test_a_path_in_the_reason_never_reaches_the_pull_request(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(zcode.os.path, "expanduser", return_value=home), mock.patch.object(
                    zcode, "review", side_effect=zcode.ReviewError(
                        "no provider configuration under {}/.zcode/v2/runtime/provider".format(home))), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(zcode.main(["review", "--work", tmp]), 1)
            with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
                code = zcode.main(["publish", "--pr", "7", "--repository", "a/b", "--work", tmp])
        self.assertEqual(code, 3)
        body = post.call_args.args[1]["body"]
        self.assertIn("~/.zcode/v2/runtime/provider", body)
        for path in (home, os.path.realpath(home)):
            self.assertNotIn(path, body)

    def test_a_zcode_home_of_its_own_is_replaced_in_the_notice_as_well(self):
        home = "/opt/private-runner-volume/zcode-owner"
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ZCODE_REVIEW_HOME": home}), \
                mock.patch.object(zcode, "review", side_effect=zcode.ReviewError(
                    "no provider configuration under {}/v2/runtime/provider".format(home))), \
                redirect_stderr(io.StringIO()):
            self.assertEqual(zcode.main(["review", "--work", tmp]), 1)
            with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
                code = zcode.main(["publish", "--pr", "7", "--repository", "a/b", "--work", tmp])
        self.assertEqual(code, 3)
        self.assertIn("<zcode>/v2/runtime/provider", post.call_args.args[1]["body"])
        self.assertNotIn(home, post.call_args.args[1]["body"])

    def test_a_step_is_required(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            zcode.main([])


COMMAND_SEPARATORS = " \t\r\n"


class WorkflowTests(unittest.TestCase):
    """The workflow is the security boundary of the review: who may start it, where it runs and which job may write.
    A copy of this file sits in every repository of fin-assist, so the checks are repeated wherever a copy runs."""

    @classmethod
    def setUpClass(cls):
        if yaml is None:
            # A skipped check is not a passed one: the workflow has to be read to be checked. A copy of this file
            # sits in every repository of fin-assist: go-ci names the dependency in requirements-dev.txt, the
            # workflows that run the tests directly install the system package.
            raise RuntimeError("PyYAML is required for the workflow tests (python3-yaml; in go-ci: requirements-dev.txt)")
        source = (ROOT / ".github/workflows/zcode-review.yml").read_text(encoding="utf-8")
        cls.workflow = yaml.load(source, Loader=yaml.BaseLoader)
        cls.jobs = cls.workflow["jobs"]
        cls.review, cls.publish = cls.jobs["review"], cls.jobs["publish"]
        cls.guard = " ".join(cls.review["if"].split())
        cls.temp = tempfile.TemporaryDirectory()

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def steps(self, job, name):
        return [step for step in job["steps"] if step.get("name") == name]

    def run_step(self, script, env):
        """Runs one `run:` of the workflow the way the runner does: bash without profiles, `-e -o pipefail`."""
        done = subprocess.run(["/bin/bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", script],
                              cwd=self.temp.name, env=dict(env, PATH="/usr/bin:/bin"), capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done

    @staticmethod
    def runner_outputs(path):
        """Reads GITHUB_OUTPUT the way the runner does: a value set with a marker ends at a line that is the
        marker alone. Whatever comes before that line on the same line is a part of the value."""
        outputs, lines = {}, path.read_text(encoding="utf-8").split("\n")
        number = 0
        while number < len(lines):
            name, marker, tail = lines[number].partition("<<")
            if not marker:
                number += 1
                continue
            value = []
            number += 1
            while number < len(lines) and lines[number] != tail:
                value.append(lines[number])
                number += 1
            if number == len(lines):
                raise AssertionError("{}: the closing marker is not on a line of its own".format(name))
            outputs[name] = "\n".join(value)
            number += 1
        return outputs

    def work_of_the_review_job(self, result=None, failure=None):
        """A work directory of the job on the runner after it stopped: with a result of the model, with the
        reason an earlier step left, or with nothing at all."""
        work = Path(tempfile.mkdtemp(dir=self.temp.name)) / "work"
        work.mkdir()
        (work / "task.json").write_text(json.dumps(TASK), encoding="utf-8")
        (work / "pr.diff").write_bytes(DIFF)
        if result is not None:
            (work / zcode.RESULT_FILE).write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        if failure is not None:
            (work / zcode.FAILURE_FILE).write_text(failure, encoding="utf-8")
        return work

    def travel(self, work):
        """Runs the two steps that carry the result from one job to the other, as written in the workflow, and
        returns the work directory of the publishing job."""
        outputs_file = Path(work).parent / "outputs.txt"
        outputs_file.write_text("", encoding="utf-8")  # the runner creates the file before the step starts
        self.run_step(self.steps(self.review, "Hand the result to the publishing job")[0]["run"],
                      {"WORK_DIR": str(work), "GITHUB_OUTPUT": str(outputs_file)})
        outputs = self.runner_outputs(outputs_file)
        runner_temp = Path(work).parent / "runner-temp"
        self.run_step(self.steps(self.publish, "Take over the result of the review job")[0]["run"],
                      {"REVIEW": outputs.get("review", ""), "FAILURE": outputs.get("failure", ""),
                       "RUNNER_TEMP": str(runner_temp)})
        return outputs, runner_temp / "zcode-review"

    def publish_from(self, work):
        args = types.SimpleNamespace(pr=7, repository=REPOSITORY, work=str(work), run_url="", dry_run=False)
        with mock.patch.object(zcode, "post") as post, redirect_stdout(io.StringIO()):
            code = zcode.publish(args)
        return code, post.call_args_list

    def test_the_command_is_a_whole_word_in_every_condition(self):
        self.assertIn("github.event.comment.body == '@zcode'", self.guard)
        prefixes = re.findall(
            r"startsWith\(github\.event\.comment\.body,\s*(?:'([^']*)'|fromJSON\('([^']*)'\))\)", self.guard)
        self.assertCountEqual([literal or json.loads(encoded) for literal, encoded in prefixes],
                              [zcode.TRIGGER + separator for separator in COMMAND_SEPARATORS])
        for separator in COMMAND_SEPARATORS:
            # The condition and the script agree on what follows the command: the focus.
            with self.subTest(separator=separator):
                self.assertTrue(zcode.focus_paragraph(zcode.TRIGGER + separator + "focus").endswith("> focus\n"))
        self.assertEqual(" ".join(self.publish["if"].split()), "!cancelled() && " + self.guard)
        group = " ".join(self.workflow["concurrency"]["group"].split())
        self.assertEqual(group, "${{ " + self.guard + " && format('zcode-review-{0}', github.event.issue.number) || "
                         "format('zcode-review-skipped-{0}', github.run_id) }}")
        self.assertEqual(self.workflow["concurrency"]["cancel-in-progress"], "true")

    def test_only_the_trusted_may_summon_the_review_from_the_protected_branch(self):
        for piece in ("github.ref == 'refs/heads/main'", "github.ref_protected",
                      "github.event.issue.pull_request != null",
                      "github.event.comment.author_association == 'OWNER'",
                      "github.event.comment.author_association == 'MEMBER'"):
            self.assertIn(piece, self.guard)
        self.assertEqual(self.review["env"]["COMMENT_AUTHOR"], "${{ github.event.comment.user.login }}")
        self.assertEqual(self.review["env"]["COMMENT_ASSOCIATION"],
                         "${{ github.event.comment.author_association }}")
        # The text of the comment is data: it reaches the steps through the environment, never through a script.
        self.assertEqual(self.review["env"]["FOCUS"], "${{ github.event.comment.body }}")
        self.assertNotIn("${{ github.event.comment.body", json.dumps(self.review["steps"]))

    def test_the_job_on_the_runner_only_reads_and_the_other_one_publishes(self):
        self.assertEqual(self.workflow["on"], {"issue_comment": {"types": ["created"]}})
        self.assertEqual(self.workflow["permissions"], {})
        self.assertEqual(set(self.jobs), {"review", "publish"})
        self.assertEqual(self.review["runs-on"], {"group": "zcode-review", "labels": ["self-hosted", "macOS"]})
        self.assertEqual(self.review["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(self.publish["needs"], "review")
        self.assertEqual(self.publish["runs-on"], "ubuntu-latest")
        self.assertEqual(self.publish["permissions"], {"contents": "read", "pull-requests": "write"})
        self.assertEqual(int(self.review["timeout-minutes"]), 45)
        self.assertEqual(int(self.publish["timeout-minutes"]), 10)

    def test_every_checkout_comes_from_the_commit_of_the_workflow_without_credentials(self):
        checkouts = [step for job in self.jobs.values() for step in job["steps"]
                     if str(step.get("uses", "")).startswith("actions/checkout")]
        self.assertEqual(len(checkouts), 3)
        for step in checkouts:
            self.assertEqual(step["with"]["persist-credentials"], "false")
        self.assertEqual([step["with"]["ref"] for step in checkouts],
                         ["${{ github.workflow_sha }}", "${{ steps.pr.outputs.head_sha }}",
                          "${{ github.workflow_sha }}"])
        head = self.steps(self.review, "Check out the head of the pull request")[0]
        self.assertEqual(head["with"]["path"], "pr")
        self.assertEqual([step["with"]["path"] for step in checkouts if step["with"]["path"] != "pr"],
                         ["tools", "tools"])
        self.assertEqual([step["uses"] for job in self.jobs.values() for step in job["steps"] if "uses" in step],
                         ["actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"] * 3)
        self.assertNotIn("secrets.", json.dumps(self.workflow), "the review needs no secret")

    def test_the_token_reaches_only_the_steps_that_call_github(self):
        with_token = [step["name"] for step in self.review["steps"] if "GH_TOKEN" in step.get("env", {})]
        self.assertEqual(with_token, ["Look up the pull request", "Collect the pull request and render the prompt"])
        for name in ("Review with ZCode (Read and Bash only)", "Validate the result",
                     "Hand the result to the publishing job"):
            self.assertEqual(self.steps(self.review, name)[0].get("env", {}), {}, name)
        self.assertEqual(self.steps(self.review, "Review with ZCode (Read and Bash only)")[0]["timeout-minutes"], "30")
        self.assertEqual([step["name"] for step in self.publish["steps"] if "GH_TOKEN" in step.get("env", {})],
                         ["Publish the review, or the reason there is none"])

    def test_the_skills_revision_is_set_only_in_the_step_that_renders_the_prompt(self):
        """go-bff-template differs from the other repositories by this one line: its rules take the catalog and the
        skills from the base commit. Anywhere else the setting would reach a step that does not read it."""
        placed = [(job, step["name"], step["env"]["ZCODE_REVIEW_SKILLS_REVISION"])
                  for job, steps in (("review", self.review["steps"]), ("publish", self.publish["steps"]))
                  for step in steps if "ZCODE_REVIEW_SKILLS_REVISION" in step.get("env", {})]
        self.assertIn(placed, ([], [("review", "Collect the pull request and render the prompt", "base")]))

    def test_the_result_reaches_the_publishing_job_even_after_a_failure(self):
        handover = self.steps(self.review, "Hand the result to the publishing job")[0]
        self.assertEqual(handover["if"], "always()")
        # What the step writes is what the job passes on: an output nobody declared arrives empty.
        self.assertEqual(handover["id"], "result")
        self.assertEqual(self.review["outputs"], {"review": "${{ steps.result.outputs.review }}",
                                                  "failure": "${{ steps.result.outputs.failure }}"})
        self.assertIn("'review<<", handover["run"])
        self.assertIn("'failure<<", handover["run"])
        names = [step["name"] for step in self.review["steps"]]
        self.assertLess(names.index("Validate the result"), names.index("Hand the result to the publishing job"))
        self.assertEqual(names[-1], "Remove the checkout and the review material")
        self.assertEqual(self.review["steps"][-1]["if"], "always()")
        self.assertEqual(self.publish["if"].startswith("!cancelled()"), True)
        takeover = self.steps(self.publish, "Take over the result of the review job")[0]
        self.assertEqual(takeover["env"], {"REVIEW": "${{ needs.review.outputs.review }}",
                                           "FAILURE": "${{ needs.review.outputs.failure }}"})
        self.assertEqual(self.steps(self.publish, "Publish the review, or the reason there is none")[0]["env"],
                         {"GH_TOKEN": "${{ github.token }}"})

    def test_a_review_travels_from_the_job_on_the_runner_to_the_publishing_job(self):
        # The scripts of the workflow are executed for real here: a marker that is not on a line of its own, or a
        # file that does not end with a newline, leaves the publishing job without the review and nobody notices.
        work = self.work_of_the_review_job({"summary": "сводка", "comments": [
            {"path": "app/a.kt", "line": 12, "body": "на строке"},
            {"path": "app/a.kt", "line": 999, "body": "вне diff"}]})
        with redirect_stderr(io.StringIO()):
            self.assertEqual(zcode.collect(types.SimpleNamespace(work=str(work))), 0)
        outputs, taken = self.travel(work)
        self.assertEqual(set(outputs), {"review"})
        self.assertEqual(outputs["review"], (work / zcode.REVIEW_FILE).read_text(encoding="utf-8")[:-1])
        code, calls = self.publish_from(taken)
        self.assertEqual(code, 0)
        self.assertEqual(calls[0].args[0], "repos/fin-assist/example/pulls/7/reviews")
        self.assertEqual(calls[0].args[1]["comments"], [{"path": "app/a.kt", "line": 12, "side": "RIGHT",
                                                        "body": "на строке"}])
        self.assertIn("- `app/a.kt:999` — вне diff", calls[0].args[1]["body"])

    def test_the_reason_of_a_failed_review_travels_to_the_publishing_job_and_reaches_the_pull_request(self):
        for reason in ("the pull request is not open and no longer takes a review",
                       "the model wrote no zcode-review.json (exit code 124)"):
            with self.subTest(reason=reason):
                work = self.work_of_the_review_job(failure=reason + "\n")
                outputs, taken = self.travel(work)
                self.assertEqual(outputs, {"failure": reason})
                code, calls = self.publish_from(taken)
                self.assertEqual(code, 3)
                self.assertEqual([call.args[0] for call in calls], ["repos/fin-assist/example/issues/7/comments"])
                self.assertIn("ZCode не смог выполнить ревью этого PR: " + reason + ".", calls[0].args[1]["body"])

    def test_a_review_job_that_left_nothing_still_produces_a_notice(self):
        # The runner went away, or the job was stopped before its last step: both files are empty for the
        # publishing job, and the pull request is told rather than left waiting.
        work = self.work_of_the_review_job()
        outputs, taken = self.travel(work)
        self.assertEqual(outputs, {})
        code, calls = self.publish_from(taken)
        self.assertEqual(code, 3)
        self.assertIn("нет результата", calls[0].args[1]["body"])

    def test_a_long_review_travels_whole(self):
        comments = [{"path": "a.kt", "line": 999, "body": "замечание {:02d}: {}".format(n, "ж" * 6000)}
                    for n in range(1, 9)]
        work = self.work_of_the_review_job({"summary": "ж" * 5000, "comments": comments})
        with redirect_stderr(io.StringIO()):
            self.assertEqual(zcode.collect(types.SimpleNamespace(work=str(work))), 0)
        outputs, taken = self.travel(work)
        self.assertEqual(outputs["review"], (work / zcode.REVIEW_FILE).read_text(encoding="utf-8")[:-1])
        code, calls = self.publish_from(taken)
        self.assertEqual(code, 0)
        for comment in comments:
            self.assertIn(comment["body"], "\n".join(call.args[1]["body"] for call in calls))

    def test_the_workflow_runs_the_script_that_sits_next_to_its_tests(self):
        for job in self.jobs.values():
            for step in job["steps"]:
                for script in re.findall(r"scripts/(zcode_review(?:_prompt)?\.[a-z]+)", step.get("run", "")):
                    self.assertTrue((ROOT / "scripts" / script).is_file(), script)
        self.assertEqual(self.review["env"]["PR_NUMBER"], "${{ github.event.issue.number }}")
        self.assertEqual(self.publish["env"], {"PR_NUMBER": "${{ github.event.issue.number }}"})

    def test_the_scripts_are_checked_out_next_to_the_review_material(self):
        tools = [step for step in self.review["steps"] if step.get("with", {}).get("path") == "tools"]
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["with"]["sparse-checkout"], "scripts")
        self.assertNotIn("fetch-depth", tools[0]["with"])


if __name__ == "__main__":
    unittest.main()
