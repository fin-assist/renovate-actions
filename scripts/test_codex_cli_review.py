"""Exercise the GitHub publication boundary without a live token."""

from contextlib import redirect_stderr
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import call, patch

try:
    import yaml
except ImportError:
    yaml = None

from codex_cli_review import (
    CATALOG, CATALOG_PATH, COMMAND_WHITESPACE, MAX_MATERIAL_BYTES, MODEL, OWNER_ID, OWNER_LOGIN,
    PROFILE_SCHEMA, REVIEW_COMMAND, SCHEMA, added_lines, command_focus, comment_text, github,
    inline_comments, profile_options, publish, requested_pr, review, review_context, review_diff,
    review_materials, revision_texts, same_revision, selected_profiles, skill_references,
    source_prompt, unedited_command, workflow_event,
)


ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "fin-assist/example"
REPOSITORY_ID = 1436974551


class TestCodexReview(unittest.TestCase):
    def setUp(self):
        self.files = [{
            "filename": "review.go",
            "patch": "@@ -1,3 +1,3 @@\n package review\n-old\n+new\n end\n"
                     "@@ -10,0 +11 @@\n+addition\n\\ No newline at end of file",
        }]
        self.finding = {
            "path": "review.go", "line": 2, "severity": "P2",
            "title": "Incorrect result", "detail": "Use the documented boundary. @codex",
        }

    def test_tracks_added_right_side_lines_across_hunks(self):
        self.assertEqual(added_lines(self.files[0]["patch"]), {2, 11})

    def test_publishes_only_on_added_line_and_neutralizes_mentions(self):
        comments = inline_comments([self.finding], self.files)
        self.assertEqual(comments[0]["side"], "RIGHT")
        self.assertEqual(comments[0]["line"], 2)
        self.assertNotIn("@codex", comments[0]["body"])
        for line in (1, 3, True, "2"):
            with self.subTest(line=line), self.assertRaises(ValueError):
                inline_comments([dict(self.finding, line=line)], self.files)
        with self.assertRaises(ValueError):
            inline_comments([dict(self.finding, path="unrelated.go")], self.files)
        with self.assertRaises(ValueError):
            inline_comments([dict(self.finding, severity="P4")], self.files)
        with self.assertRaises(ValueError):
            inline_comments([self.finding] * 13, self.files)
        self.assertNotIn("<!--", comment_text("<!-- marker -->", 100))
        for blank_or_long in (" ", "abc" * 40):
            with self.assertRaises(ValueError):
                comment_text(blank_or_long, 100)

    def test_requires_open_pr_and_both_current_revisions(self):
        pull = {"state": "open", "base": {"sha": "base"}, "head": {"sha": "head"}}
        self.assertTrue(same_revision(pull, pull))
        self.assertFalse(same_revision(pull, dict(pull, state="closed")))
        self.assertFalse(same_revision(pull, dict(pull, base={"sha": "new-base"})))
        self.assertFalse(same_revision(pull, dict(pull, head={"sha": "new-head"})))


class TestCommentRequests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"GITHUB_REPOSITORY": REPOSITORY}))
        self.pull = {
            "number": 417, "state": "open",
            "base": {"sha": "a" * 40, "repo": {"full_name": REPOSITORY}},
            "head": {"sha": "b" * 40, "repo": {"full_name": REPOSITORY}},
        }
        self.comment = {"id": 91, "user": {"id": OWNER_ID}, "body": REVIEW_COMMAND,
                        "issue_url": f"https://api.github.com/repos/{REPOSITORY}/issues/417"}
        self.edit_check = self.enterContext(patch("codex_cli_review.unedited_command", return_value=True))

    def test_accepts_only_the_command_token(self):
        for body, focus in (
            ("@openai-review", ""),
            ("@OPENAI-REVIEW  Проверь PromQL  ", "Проверь PromQL"),
            ("@openai-review\r\nfirst\nsecond", "first\nsecond"),
            ("@openai-review\tfocus", "focus"),
            ("@openai-review-other", None),
            ("@openai-review/rules", None),
            ("text @openai-review", None),
            (" @openai-review", None),
            ("@codex-cli", None),
            (None, None),
        ):
            with self.subTest(body=str(body)[:40]):
                self.assertEqual(command_focus(body), focus)

    @unittest.skipIf(yaml is None, "YAML workflow validation uses PyYAML")
    def test_actions_and_python_accept_the_same_command_and_separators(self):
        source = (ROOT / ".github/workflows/codex-cli-review.yml").read_text(encoding="utf-8")
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        guard = workflow["jobs"]["review"]["if"]
        exact = re.findall(r"github\.event\.comment\.body == '([^']+)'", guard)
        self.assertEqual(exact, [REVIEW_COMMAND])
        prefixes = re.findall(
            r"startsWith\(github\.event\.comment\.body,\s*(?:'([^']*)'|fromJSON\('([^']*)'\))\)",
            guard,
        )
        self.assertCountEqual(
            [literal or json.loads(encoded) for literal, encoded in prefixes],
            [REVIEW_COMMAND + separator for separator in COMMAND_WHITESPACE],
        )
        for separator in COMMAND_WHITESPACE:
            with self.subTest(separator=separator):
                self.assertEqual(command_focus(f"{REVIEW_COMMAND}{separator}focus"), "focus")
        group = " ".join(workflow["concurrency"]["group"].split())
        self.assertIn(" ".join(guard.split()) + " && format('codex-cli-review-{0}',", group)
        self.assertIn("|| format('codex-cli-review-skipped-{0}', github.run_id)", group)

    @unittest.skipIf(yaml is None, "YAML workflow validation uses PyYAML")
    def test_workflow_uses_the_same_trusted_code_with_separate_permissions(self):
        source = (ROOT / ".github/workflows/codex-cli-review.yml").read_text(encoding="utf-8")
        workflow = yaml.load(source, Loader=yaml.BaseLoader)
        self.assertEqual(workflow["on"], {"issue_comment": {"types": ["created"]}})
        self.assertEqual(workflow["permissions"], {})
        jobs = workflow["jobs"]
        self.assertEqual(set(jobs), {"review", "publish"})
        guard = " ".join(jobs["review"]["if"].split())
        repository_match = re.match(r"github\.repository_id == '[0-9]+' && ", guard)
        self.assertIsNotNone(repository_match)
        self.assertTrue(guard[repository_match.end():].startswith(
            "github.ref == 'refs/heads/main' && "
            "github.ref_protected && "
            "github.actor_id == '10077243' && "
            "github.triggering_actor == 'avtomon' && "
            "github.event.issue.pull_request && "
        ))
        self.assertEqual(jobs["review"]["runs-on"], {"group": "bank-bff-codex-cli-pilot", "labels": "macOS"})
        self.assertEqual(jobs["review"]["timeout-minutes"], "10")
        self.assertEqual(jobs["review"]["permissions"], {"contents": "read", "pull-requests": "read"})
        self.assertEqual(jobs["publish"]["permissions"], {"contents": "read", "pull-requests": "write"})
        self.assertEqual(jobs["publish"]["needs"], "review")
        self.assertEqual(jobs["publish"]["runs-on"], "ubuntu-latest")
        self.assertEqual(jobs["publish"]["timeout-minutes"], "5")
        for job in jobs.values():
            self.assertEqual(job["steps"][0]["with"], {
                "ref": "${{ github.workflow_sha }}",
                "persist-credentials": "false",
            })

    @patch("codex_cli_review.workflow_event")
    @patch("codex_cli_review.github")
    def test_native_trigger_reloads_the_command_and_rejects_untrusted_inputs(self, get, event):
        focus_body = "@openai-review\nПроверь PromQL\nи фильтр сервиса"
        created = {"action": "created", "issue": {"number": 417, "pull_request": {}},
                   "comment": {"id": 91, "body": focus_body}}
        event.return_value = created
        live = dict(self.pull, number=417)
        focus_comment = dict(self.comment, body=focus_body)
        get.side_effect = [focus_comment, live]
        self.assertEqual(requested_pr(), (live, "Проверь PromQL\nи фильтр сервиса"))
        event.assert_called_once_with()
        self.edit_check.assert_called_once_with(focus_comment)
        self.assertEqual(get.call_args_list, [call("issues/comments/91"), call("pulls/417")])
        for comment in (dict(focus_comment, user={"id": OWNER_ID + 1}),
                        dict(focus_comment, body="@openai-review changed focus"),
                        dict(focus_comment, issue_url="https://api.github.com/repos/other/repo/issues/417")):
            get.reset_mock()
            get.side_effect = [comment]
            with self.assertRaisesRegex(ValueError, "live comment"):
                requested_pr()
            get.assert_called_once_with("issues/comments/91")
        self.edit_check.return_value = False
        get.side_effect = [focus_comment]
        with self.assertRaisesRegex(ValueError, "live comment"):
            requested_pr()
        self.edit_check.return_value = True
        for pull in (dict(live, state="closed"),
                     dict(live, head=dict(live["head"], repo={"full_name": "other/repo"}))):
            get.side_effect = [focus_comment, pull]
            with self.assertRaisesRegex(ValueError, "open pull request from this repository"):
                requested_pr()
        for change in ({"action": "edited"}, {"issue": {"number": 417}},
                       {"issue": {"number": 0, "pull_request": {}}},
                       {"comment": {"id": True, "body": REVIEW_COMMAND}},
                       {"comment": {"id": 91, "body": "other text"}},
                       {"comment": {"id": 91, "body": "@openai-review-other"}},
                       {"issue": {"number": "417", "pull_request": {}}}):
            get.reset_mock()
            event.return_value = dict(created, **change)
            with self.assertRaisesRegex(ValueError, "requires a pull request comment"):
                requested_pr()
            get.assert_not_called()

        longest = dict(focus_comment, body="@openai-review " + "я" * 2000)
        event.return_value = dict(created, comment=longest)
        get.side_effect = [longest, live]
        self.assertEqual(requested_pr(), (live, "я" * 2000))
        get.reset_mock()
        event.return_value = dict(created, comment=dict(longest, body=longest["body"] + "я"))
        with self.assertRaisesRegex(ValueError, "exceeds 2000 characters"):
            requested_pr()
        get.assert_not_called()


    def test_requires_an_owner_comment_event_from_this_repository(self):
        with tempfile.TemporaryDirectory() as directory:
            event_file = Path(directory) / "event.json"
            event = {"action": "created", "repository": {"full_name": REPOSITORY, "id": REPOSITORY_ID}}
            event_file.write_text(json.dumps(event), encoding="utf-8")
            env = {"GITHUB_REPOSITORY": REPOSITORY, "GITHUB_EVENT_NAME": "issue_comment",
                   "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
                   "GITHUB_REPOSITORY_ID": str(REPOSITORY_ID),
                   "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/.github/workflows/codex-cli-review.yml@refs/heads/main",
                   "GITHUB_ACTOR_ID": str(OWNER_ID), "GITHUB_TRIGGERING_ACTOR": OWNER_LOGIN,
                   "GITHUB_EVENT_PATH": str(event_file)}
            with patch.dict("os.environ", env, clear=True):
                self.assertEqual(workflow_event(), event)
                invalid = {"GITHUB_REPOSITORY": "other/repo", "GITHUB_EVENT_NAME": "pull_request",
                           "GITHUB_REF": "refs/heads/other", "GITHUB_REF_PROTECTED": "false", "GITHUB_WORKFLOW_REF": "other-workflow.yml@refs/heads/main",
                           "GITHUB_ACTOR_ID": "1", "GITHUB_TRIGGERING_ACTOR": "other-user"}
                for key, value in invalid.items():
                    with self.subTest(key=key), patch.dict("os.environ", {key: value}):
                        with self.assertRaisesRegex(ValueError, "repository, event, ref, or actor"):
                            workflow_event()
                with patch.dict("os.environ", {"GITHUB_REPOSITORY_ID": "1"}), self.assertRaisesRegex(
                    ValueError, "different repository"
                ):
                    workflow_event()


class TestReviewMaterials(unittest.TestCase):
    def test_only_canonical_linked_catalog_profiles_can_be_selected(self):
        catalog = (
            "[Workflow](vendor/cicd-security/SKILL.md) "
            "[QA](vendor/ai-qa-review/SKILL.md) "
            "[External](https://example.invalid/vendor/other/SKILL.md) "
            "[Outside](vendor/../outside/SKILL.md)"
        )
        expected = [f"{CATALOG}/vendor/{name}/SKILL.md" for name in ("cicd-security", "ai-qa-review")]
        self.assertEqual(profile_options(catalog), expected)
        self.assertEqual(selected_profiles(expected, {"paths": expected[::-1]}), expected[::-1])
        with self.assertRaisesRegex(ValueError, "outside the allowed review catalog"):
            selected_profiles(expected, {"paths": ["private-notes.md"]})

    def test_loads_relative_markdown_references_inside_the_vendor_catalog(self):
        path = f"{CATALOG}/vendor/ai-qa-review/SKILL.md"
        text = (
            "Read [policy](../qa-project-context/references/plainfin-policy.md). "
            "Then read `references/smell-examples.md` and "
            "[an external link](https://example.invalid/references/external.md) "
            "or ../../../references/outside.md."
        )
        self.assertEqual(skill_references(path, text), [
            f"{CATALOG}/vendor/qa-project-context/references/plainfin-policy.md",
            f"{CATALOG}/vendor/ai-qa-review/references/smell-examples.md",
        ])

    @patch("codex_cli_review.revision_texts")
    def test_reads_full_base_rules_and_catalog_at_the_configured_revision(self, read):
        base, head = "a" * 40, "b" * 40
        pull = {"base": {"sha": base}, "head": {"sha": head}}
        rules = ("# Intro\n" + "i" * 53_000 + "\n## Writing code\nRequired invariant"
                 "\n## Code Review Rules\nRequired pass")
        for policy, revision in (("head", head), ("base", base)):
            with self.subTest(policy=policy), patch.dict("os.environ", {"CODEX_REVIEW_PROFILE_REVISION": policy}):
                read.reset_mock()
                read.side_effect = [
                    {"AGENTS.md": rules, "docs/releasing.md": "Compatibility rule"},
                    {CATALOG_PATH: "Approved catalog"},
                ]
                prepared, catalog, sha = review_context(pull)
                self.assertTrue(prepared.startswith(rules))
                self.assertIn("Required invariant", prepared)
                self.assertIn("Compatibility rule", prepared)
                self.assertEqual((catalog, sha), ("Approved catalog", revision))
                self.assertEqual(read.call_args_list, [
                    call(base, ["AGENTS.md", "docs/releasing.md"]), call(revision, [CATALOG_PATH]),
                ])
        read.side_effect = [{"AGENTS.md": "## Security\nUnrelated"}]
        with self.assertRaisesRegex(ValueError, "no readable Code Review Rules"):
            review_context(pull)

    @patch("codex_cli_review.revision_texts")
    def test_reads_complete_selected_profiles_and_references_at_the_same_sha(self, read):
        sha = "b" * 40
        profile = f"{CATALOG}/vendor/cicd-security/SKILL.md"
        reference = f"{CATALOG}/vendor/cicd-security/references/checks.md"
        catalog_reference = f"{CATALOG}/vendor/cicd-security/references/verification.md"
        shared_policy = f"{CATALOG}/vendor/qa-project-context/references/plainfin-policy.md"
        catalog = ("[Extra verification](vendor/cicd-security/references/verification.md) "
                   "[Shared policy](vendor/qa-project-context/references/plainfin-policy.md)")
        read.side_effect = [{profile: "Use references/checks.md"},
                            {reference: "Rule", catalog_reference: "Crosscheck", shared_policy: "Policy"}]
        self.assertEqual(review_materials(sha, catalog, [profile]), {
            CATALOG_PATH: catalog, profile: "Use references/checks.md",
            reference: "Rule", catalog_reference: "Crosscheck", shared_policy: "Policy",
        })
        self.assertEqual(read.call_args_list, [
            call(sha, [profile]), call(sha, [catalog_reference, shared_policy, reference]),
        ])
        read.side_effect = [{}]
        with self.assertRaisesRegex(ValueError, "profile is missing"):
            review_materials(sha, "Catalog", [profile])
        read.side_effect = [{profile: "x" * MAX_MATERIAL_BYTES}]
        with self.assertRaisesRegex(ValueError, "exceed the total size limit"):
            review_materials(sha, "Catalog", [profile])

    @patch("codex_cli_review.revision_texts")
    def test_reads_shared_catalog_policy_with_no_selected_profile(self, read):
        sha = "b" * 40
        policy = f"{CATALOG}/vendor/qa-project-context/references/plainfin-policy.md"
        catalog = "[Shared policy](vendor/qa-project-context/references/plainfin-policy.md)"
        read.return_value = {policy: "Policy"}
        self.assertEqual(review_materials(sha, catalog, []), {CATALOG_PATH: catalog, policy: "Policy"})
        read.assert_called_once_with(sha, [policy])
        read.return_value = {}
        with self.assertRaisesRegex(ValueError, "referenced review document is missing"):
            review_materials(sha, catalog, [])

    def test_rejects_missing_or_incomplete_patch_with_text_changes(self):
        self.assertIn("+new", review_diff([{"filename": "config",
                                           "patch": "@@ -1 +1 @@\n-old\n+new",
                                           "additions": 1, "deletions": 1}]))
        for file in (
            {"filename": "missing", "additions": 1, "deletions": 0},
            {"filename": "incomplete", "patch": "@@ -1 +1 @@\n-old\n+new", "additions": 2, "deletions": 1},
        ):
            with self.subTest(file=file["filename"]), self.assertRaisesRegex(ValueError, "complete patch"):
                review_diff([file])

    @patch.dict("os.environ", {"GITHUB_REPOSITORY": REPOSITORY})
    @patch("codex_cli_review.subprocess.run")
    def test_reads_bounded_blobs_by_exact_revision_and_path(self, run):
        sha = "a" * 40
        run.return_value = subprocess.CompletedProcess([], 0, json.dumps({
            "data": {"repository": {
                "file0": {"byteSize": 10, "text": "review text"},
                "file1": {"byteSize": 60_000, "text": "large rule file"},
                "file2": None,
            }},
        }))
        self.assertEqual(revision_texts(sha, ["AGENTS.md", "large.md", "missing.md"]),
                         {"AGENTS.md": "review text", "large.md": "large rule file"})
        self.assertIn(f'{sha}:AGENTS.md', run.call_args.args[0][4])
        self.assertEqual(run.call_args.args[0][-2:], ["-f", "name=example"])
        with self.assertRaisesRegex(ValueError, "Invalid review materials SHA"):
            revision_texts("main", ["AGENTS.md"])



class TestReview(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "evidence.json"
        self.pull = {"number": 417, "state": "open",
                     "base": {"sha": "a" * 40}, "head": {"sha": "b" * 40}}
        self.files = [{"filename": "review.go", "patch": "@@ -0,0 +1 @@\n+return true"}]
        self.result = {"summary": "Findings.", "findings": []}
        self.login = subprocess.CompletedProcess([], 0, "Logged in using ChatGPT", "")
        self.context = self.enterContext(patch(
            "codex_cli_review.review_context", return_value=("Base rule", "", "a" * 40)
        ))

    def complete_cli(self, command, **kwargs):
        if command[-2:] == ["login", "status"]:
            return self.login
        result = Path(command[command.index("--output-last-message") + 1])
        result.write_text(json.dumps(self.result), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, f"OpenAI Codex v0.172.0\nmodel: {MODEL}\n")

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_model_receives_only_review_data_and_chatgpt_credentials(self, run, get):
        get.side_effect = [self.files, self.pull]
        run.side_effect = self.complete_cli
        env = {"PATH": "/usr/bin", "HOME": os.environ["HOME"],
               "GITHUB_TOKEN": "fixture", "GH_TOKEN": "fixture", "OPENAI_API_KEY": "fixture",
               "CODEX_API_KEY": "fixture", "CODEX_ACCESS_TOKEN": "fixture"}
        focus = 'Проверь "PromQL"\nи фильтр сервиса. $(echo literal)'
        log = io.StringIO()
        with patch.dict("os.environ", env, clear=True), patch("sys.stdout", log):
            review(self.pull, self.output, focus)
        login, invocation = run.call_args_list
        codex = str(Path(env["HOME"]) / ".local/bin/codex")
        self.assertEqual(login.args[0], [
            codex, "-c", 'forced_login_method="chatgpt"', "login", "status",
        ])
        for executed in (login, invocation):
            self.assertEqual(executed.kwargs["env"], {"PATH": "/usr/bin", "HOME": env["HOME"]})
            self.assertFalse(executed.kwargs.get("shell", False))
            self.assertGreater(executed.kwargs["timeout"], 0)
        work = invocation.kwargs["cwd"]
        self.assertNotEqual(work, ROOT)
        self.assertEqual(invocation.args[0], [
            codex, "-c", 'forced_login_method="chatgpt"',
            "-a", "never", "exec", "--ignore-user-config", "--ephemeral", "--skip-git-repo-check",
            "--sandbox", "read-only", "--color", "never", "--model", "gpt-6.2-astra",
            "-c", 'model_provider="openai"', "-c", 'model_reasoning_effort="medium"',
            "-c", 'web_search="disabled"', "--disable", "shell_tool", "--disable", "unified_exec",
            "--disable", "hooks", "--disable", "multi_agent", "--disable", "multi_agent_v2",
            "--disable", "apps", "--disable", "plugins", "--enable", "skip_host_skill_discovery",
            "--output-schema", str(work / "schema.json"),
            "--output-last-message", str(work / "result.json"), "-",
        ])
        self.assertIn("+return true", invocation.kwargs["input"])
        self.assertIn("Security and Tests", invocation.kwargs["input"])
        focus_line = next(line for line in invocation.kwargs["input"].splitlines()
                          if line.startswith("Owner's optional review focus (JSON string): "))
        self.assertEqual(json.loads(focus_line.split(": ", 1)[1]), focus)
        self.assertIn("Review focus provided by the owner.", log.getvalue())
        self.assertNotIn("PromQL", log.getvalue())
        self.assertNotIn("Owner's optional review focus", source_prompt(self.files))
        self.assertEqual(json.loads(self.output.read_text(encoding="utf-8")), {
            "head": self.pull["head"]["sha"], "base": self.pull["base"]["sha"],
            "number": 417, "model": MODEL, "review": self.result,
        })

    @patch("codex_cli_review.review_materials")
    @patch("codex_cli_review.run_model")
    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_selection_and_review_use_distinct_inputs_and_output_schemas(self, run, get, model, materials):
        profile = f"{CATALOG}/vendor/ai-qa-review/SKILL.md"
        catalog = "[QA](vendor/ai-qa-review/SKILL.md)"
        self.context.return_value = ("Full base rules", catalog, self.pull["head"]["sha"])
        get.side_effect = [self.files, self.pull]
        run.return_value = self.login
        model.side_effect = [{"paths": [profile]}, self.result]
        materials.return_value = {profile: "QA guidance"}
        review(self.pull, self.output, "owner focus")
        select, inspect = model.call_args_list
        self.assertEqual(select.args[3], PROFILE_SCHEMA)
        self.assertIn(profile, select.args[4])
        self.assertIn("+return true", select.args[4])
        self.assertEqual(inspect.args[3], SCHEMA)
        self.assertIn("QA guidance", inspect.args[4])
        self.assertIn("Full base rules", inspect.args[4])
        self.assertIn("owner focus", inspect.args[4])
        materials.assert_called_once_with(self.pull["head"]["sha"], catalog, [profile])
        self.assertEqual(json.loads(self.output.read_text())["review"], self.result)

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_stops_if_pr_changes_or_chatgpt_auth_is_missing(self, run, get):
        get.side_effect = [self.files, dict(self.pull, state="closed")]
        with self.assertRaisesRegex(ValueError, "changed before review"):
            review(self.pull, self.output)
        run.assert_not_called()
        get.side_effect = [self.files, self.pull]
        run.return_value = subprocess.CompletedProcess([], 0, "Logged in using an API key", "")
        with self.assertRaisesRegex(ValueError, "authentication via ChatGPT"):
            review(self.pull, self.output)
        self.assertEqual(run.call_count, 1)
        self.assertFalse(self.output.exists())

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_rejects_cli_failure_or_wrong_model_without_evidence(self, run, get):
        for status, model in ((1, MODEL), (0, "another-model")):
            with self.subTest(status=status, model=model):
                get.side_effect = [self.files, self.pull]
                run.side_effect = [self.login,
                                   subprocess.CompletedProcess([], status, f"model: {model}\n")]
                with self.assertRaisesRegex(ValueError, "did not finish"):
                    review(self.pull, self.output)
                self.assertFalse(self.output.exists())

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_redacts_cli_diagnostics_and_limits_line_length(self, run, get):
        get.side_effect = [self.files, self.pull]
        token = "SYNTHETIC_TOKEN_" + "x" * 64
        stdout = f"model: {MODEL}\nerror: {token}\nerror: " + "detail " * 80
        run.side_effect = [self.login, subprocess.CompletedProcess([], 1, stdout)]
        diagnostic = io.StringIO()
        with redirect_stderr(diagnostic), self.assertRaisesRegex(ValueError, "did not finish"):
            review(self.pull, self.output)
        lines = diagnostic.getvalue().splitlines()
        self.assertEqual(lines[0], "error: <redacted>")
        self.assertNotIn(token, diagnostic.getvalue())
        self.assertEqual(len(lines[1]), 350)
        self.assertFalse(self.output.exists())

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_does_not_log_free_text_from_a_failed_model_run(self, run, get):
        get.side_effect = [self.files, self.pull]
        focus = "private focus text"
        run.side_effect = [self.login,
                           subprocess.CompletedProcess([], 1, f"model: {MODEL}\nerror: {focus}")]
        log = io.StringIO()
        with redirect_stderr(log), self.assertRaisesRegex(ValueError, "did not finish"):
            review(self.pull, self.output, focus)
        self.assertNotIn(focus, log.getvalue())

    @patch("codex_cli_review.github")
    @patch("codex_cli_review.subprocess.run")
    def test_limits_prompt_and_job_output(self, run, get):
        with self.assertRaisesRegex(ValueError, "input limit"):
            source_prompt([{"filename": "review.go", "patch": "x" * 80_001}])
        get.side_effect = [self.files, self.pull]
        run.side_effect = self.complete_cli
        self.result["summary"] = "x" * 32_001
        self.result["findings"] = [
            {"path": "review.go", "line": 1, "severity": "P2",
             "title": "a" * 300, "detail": "я" * 5_000},
        ] * 15
        review(self.pull, self.output)
        self.assertLessEqual(self.output.stat().st_size, 32_000)
        report = json.loads(self.output.read_text())["review"]
        self.assertEqual(len(report["summary"]), 4_000)
        self.assertGreater(len(report["findings"]), 0)
        self.assertLessEqual(len(report["findings"]), 12)
        self.assertEqual(len(report["findings"][0]["title"]), 250)
        self.assertEqual(len(report["findings"][0]["detail"]), 4_000)

    @patch("codex_cli_review.subprocess.run")
    @patch.dict("os.environ", {"GITHUB_REPOSITORY": REPOSITORY})
    def test_github_get_paginates_and_post_uses_json_stdin(self, run):
        run.return_value = subprocess.CompletedProcess([], 0, '[["a"],["b"]]')
        self.assertEqual(github("pulls/417/reviews", pages=True), ["a", "b"])
        self.assertEqual(run.call_args.args[0], [
            "gh", "api", f"repos/{REPOSITORY}/pulls/417/reviews",
            "--paginate", "--slurp", "-f", "per_page=100", "-X", "GET",
        ])
        run.return_value = subprocess.CompletedProcess([], 0, '{"id": 17}')
        payload = {"event": "COMMENT"}
        self.assertEqual(github("pulls/417/reviews", payload=payload), {"id": 17})
        self.assertEqual(run.call_args.args[0][-4:], ["-X", "POST", "--input", "-"])
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), payload)
        run.return_value = subprocess.CompletedProcess([], 0, "")
        self.assertIsNone(github("pulls/417/reviews", payload=payload))

    @patch("codex_cli_review.subprocess.run")
    def test_checks_edit_metadata_even_when_rest_timestamps_match(self, run):
        created = "2026-11-29T12:01:00Z"
        body = "@openai-review\nПроверь фильтр"
        comment = {"node_id": "fixture-node", "body": body, "created_at": created, "updated_at": created}
        for node, wanted in (
            ({"body": body, "lastEditedAt": None}, True),
            ({"body": body, "lastEditedAt": created}, False),
            ({"body": "other text", "lastEditedAt": None}, False),
            (None, False),
        ):
            with self.subTest(node=node):
                run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"data": {"node": node}}))
                self.assertEqual(unedited_command(comment), wanted)
                self.assertEqual(run.call_args.args[0][-2:], ["-f", "id=fixture-node"])
        run.reset_mock()
        self.assertFalse(unedited_command(dict(comment, updated_at="2026-11-29T12:02:00Z")))
        run.assert_not_called()


class TestPublish(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.result = Path(directory.name) / "result.json"
        self.head = "a" * 40
        self.base = "b" * 40
        self.pull = {"number": 417, "state": "open",
                     "head": {"sha": self.head}, "base": {"sha": self.base}}
        self.finding = {"path": "review.go", "line": 1, "severity": "P2",
                        "title": "Range check", "detail": "Accept only successful status codes."}
        self.receipt = {"number": 417, "head": self.head, "base": self.base, "model": MODEL,
                        "review": {"summary": "Check the boundary. @codex <!-- marker -->",
                                   "findings": [self.finding]}}
        self.files = [{"filename": "review.go", "patch": "@@ -0,0 +1 @@\n+return true"}]

    def save(self, data):
        self.result.write_text(json.dumps(data), encoding="utf-8")

    @patch("codex_cli_review.github")
    def test_posts_review_at_verified_revision_and_line(self, github):
        self.save(self.receipt)
        marker = f"<!-- FIN-634 codex-cli-review {self.base} {self.head} -->"
        existing = (
            [],
            [{"user": {"login": OWNER_LOGIN}, "body": marker}],
            [{"user": {"login": "github-actions[bot]"},
              "body": f"<!-- FIN-634 codex-cli-review {self.base} {'c' * 40} -->"}],
        )
        expected_calls = [
            call("pulls/417/reviews", pages=True),
            call("pulls/417/files", pages=True),
            call("pulls/417"),
            call("pulls/417/reviews", payload={
                "commit_id": self.head, "event": "COMMENT",
                "body": f"<!-- FIN-634 codex-cli-review {self.base} {self.head} -->\n\n"
                        "Ревью Codex CLI · GPT‑6.2 Astra\n\nCheck the boundary. ＠codex &lt;!-- marker -->",
                "comments": [{"path": "review.go", "line": 1, "side": "RIGHT",
                              "body": "[P2] Range check\n\nAccept only successful status codes."}],
            }),
        ]
        for reviews in existing:
            with self.subTest(reviews=reviews):
                github.reset_mock()
                github.side_effect = [reviews, self.files, self.pull, {"html_url": "https://example.invalid/review"}]
                publish(self.pull, self.result)
                self.assertEqual(github.call_args_list, expected_calls)

    @patch("codex_cli_review.github")
    def test_publishes_a_new_focus_on_the_same_revision_without_duplicates(self, github):
        self.save(self.receipt)
        focus = "Проверь PromQL"
        default_marker = f"<!-- FIN-634 codex-cli-review {self.base} {self.head} -->"
        digest = sha256(focus.encode("utf-8")).hexdigest()
        focus_marker = f"<!-- FIN-634 codex-cli-review {self.base} {self.head} {digest} -->"
        bot = {"login": "github-actions[bot]"}
        published = [{"user": bot, "body": default_marker}]
        github.side_effect = [published, self.files, self.pull, {"html_url": "https://example.invalid/review"}]
        publish(self.pull, self.result, focus)
        body = github.call_args.kwargs["payload"]["body"]
        self.assertTrue(body.startswith(focus_marker))
        self.assertNotIn(focus, body)

        github.reset_mock()
        github.side_effect = [published + [{"user": bot, "body": body}]]
        publish(self.pull, self.result, focus)
        github.assert_called_once_with("pulls/417/reviews", pages=True)

    @patch("codex_cli_review.github")
    def test_rejects_wrong_receipt_fields_before_any_api_call(self, github):
        for field, value in {"head": "c" * 40, "base": "c" * 40, "number": 418,
                             "model": "unexpected"}.items():
            with self.subTest(field=field):
                self.save(dict(self.receipt, **{field: value}))
                with self.assertRaisesRegex(ValueError, "different revision or model"):
                    publish(self.pull, self.result)
        github.assert_not_called()

    @patch("codex_cli_review.github")
    def test_rejects_line_outside_diff_without_post(self, github):
        self.save(dict(self.receipt, review={"summary": "Check the boundary.",
                                           "findings": [dict(self.finding, line=2)]}))
        github.side_effect = [[], self.files]
        with self.assertRaisesRegex(ValueError, "added PR diff line"):
            publish(self.pull, self.result)
        self.assertEqual(github.call_args_list, [
            call("pulls/417/reviews", pages=True), call("pulls/417/files", pages=True),
        ])

    @patch("codex_cli_review.github")
    def test_rejects_empty_or_oversized_summary_without_post(self, github):
        for summary in (" ", "x" * 4001):
            with self.subTest(length=len(summary)):
                self.save(dict(self.receipt, review={"summary": summary, "findings": []}))
                github.reset_mock()
                github.side_effect = [[], self.files]
                with self.assertRaisesRegex(ValueError, "review comment text"):
                    publish(self.pull, self.result)
                self.assertEqual(github.call_args_list, [
                    call("pulls/417/reviews", pages=True), call("pulls/417/files", pages=True),
                ])

    @patch("codex_cli_review.github")
    def test_rechecks_current_revision_after_validating_lines(self, github):
        self.save(self.receipt)
        github.side_effect = [[], self.files, dict(self.pull, head={"sha": "c" * 40})]
        with self.assertRaisesRegex(ValueError, "changed before publication"):
            publish(self.pull, self.result)
        self.assertEqual(github.call_args_list, [
            call("pulls/417/reviews", pages=True), call("pulls/417/files", pages=True), call("pulls/417"),
        ])

    @patch("codex_cli_review.github")
    def test_does_not_post_duplicate_review(self, github):
        self.save(self.receipt)
        github.return_value = [{"user": {"login": "github-actions[bot]"},
                                "body": f"<!-- FIN-634 codex-cli-review {self.base} {self.head} -->"}]
        publish(self.pull, self.result)
        github.assert_called_once_with("pulls/417/reviews", pages=True)


if __name__ == "__main__":
    unittest.main()
