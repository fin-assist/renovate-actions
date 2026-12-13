"""Keep this caller declarative. The shared workflow owns review and publication."""

from pathlib import Path
import unittest


class TestReviewCaller(unittest.TestCase):
    def test_only_delegate_owner_command_validation_to_the_shared_workflow(self):
        path = Path(__file__).resolve().parents[1] / ".github/workflows/codex-cli-review.yml"
        # Pin the complete, minimal caller without needing a YAML dependency.
        expected = """\
name: Codex CLI review
on:
  issue_comment:
    types: [created]
permissions: {}
jobs:
  review:
    if: github.event.issue.pull_request && startsWith(github.event.comment.body, '@openai-review')
    permissions:
      contents: read
      pull-requests: write
    uses: fin-assist/agent-tooling/.github/workflows/review.yml@main
"""
        self.assertEqual(path.read_text(encoding="utf-8").splitlines(), expected.splitlines())


if __name__ == "__main__":
    unittest.main()
