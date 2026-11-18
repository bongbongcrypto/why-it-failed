"""The workflow guard refuses what it should. Each refusal starts from GOOD, which passes, and changes one thing."""

import importlib.util
import unittest
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "ci" / "check_workflows.py"
_SPEC = importlib.util.spec_from_file_location("check_workflows", _PATH)
guard = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(guard)

GOOD = """name: sample
on:
  workflow_dispatch:
    inputs:
      model:
        type: string
        default: ""
permissions:
  contents: read
concurrency:
  group: sample
  cancel-in-progress: true
jobs:
  work:
    runs-on: ubuntu-24.04
    steps:
      - name: Use the input through env
        if: inputs.model != ''
        env:
          MODEL: ${{ inputs.model }}
          KEY: ${{ secrets.SOME_KEY }}
        run: echo "model $MODEL"
"""


class GuardTest(unittest.TestCase):
    def test_good_workflow_passes(self):
        self.assertEqual(guard.problems_for("sample.yml", GOOD), [])

    def test_input_pasted_into_run(self):
        bad = GOOD.replace('run: echo "model $MODEL"', 'run: echo "model ${{ inputs.model }}"')
        self.assertEqual(guard.problems_for("sample.yml", bad), [
            "sample.yml:22: an input, event value or secret is pasted into a script; pass it through env:",
        ])

    def test_input_on_a_continued_run_line(self):
        bad = GOOD.replace('run: echo "model $MODEL"', 'run: >-\n          tool --model "${{ inputs.model }}"')
        self.assertEqual(guard.problems_for("sample.yml", bad), [
            "sample.yml:23: an input, event value or secret is pasted into a script; pass it through env:",
        ])

    def test_event_text_pasted_into_run(self):
        bad = GOOD.replace('run: echo "model $MODEL"', 'run: echo "${{ github.event.issue.title }}"')
        self.assertEqual(len(guard.problems_for("sample.yml", bad)), 1)

    def test_secret_pasted_into_run(self):
        bad = GOOD.replace('run: echo "model $MODEL"', 'run: tool --key "${{ secrets.SOME_KEY }}"')
        self.assertEqual(guard.problems_for("sample.yml", bad), [
            "sample.yml:22: an input, event value or secret is pasted into a script; pass it through env:",
        ])

    def test_unpinned_action(self):
        bad = GOOD.replace("      - name: Use the input through env", "      - uses: someone/action@v1\n      - name: Use the input through env")
        self.assertEqual(guard.problems_for("sample.yml", bad), ["sample.yml: unpinned action someone/action@v1"])

    def test_pinned_action_passes(self):
        good = GOOD.replace("      - name: Use the input through env", "      - uses: someone/action@" + "a" * 40 + "\n      - name: Use the input through env")
        self.assertEqual(guard.problems_for("sample.yml", good), [])

    def test_missing_cancel_in_progress(self):
        bad = GOOD.replace("cancel-in-progress: true", "cancel-in-progress: false")
        self.assertEqual(guard.problems_for("sample.yml", bad), ["sample.yml: missing concurrency with cancel-in-progress"])

    def test_unapproved_schedule(self):
        bad = GOOD.replace("on:\n", "on:\n  schedule:\n    - cron: '0 1 * * *'\n")
        self.assertEqual(guard.problems_for("sample.yml", bad), ["sample.yml: has a schedule the owner has not approved"])

    def test_outsider_triggers(self):
        for trigger in ("pull_request_target", "issues", "issue_comment", "workflow_run"):
            with self.subTest(trigger=trigger):
                bad = GOOD.replace("on:\n", f"on:\n  {trigger}:\n")
                self.assertEqual(guard.problems_for("sample.yml", bad), [f"sample.yml: trigger {trigger} is not allowed"])

    def test_secret_echoed(self):
        bad = GOOD.replace('run: echo "model $MODEL"', 'run: echo secrets.SOME_KEY')
        self.assertEqual(guard.problems_for("sample.yml", bad), ["sample.yml: a secret may be written to a file or the log"])

    def test_deploy_rules(self):
        deploy = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    environment: testnet")
        self.assertEqual(guard.problems_for("deploy-x.yml", deploy), [])
        on_push = deploy.replace("on:\n", "on:\n  push:\n")
        self.assertEqual(guard.problems_for("deploy-x.yml", on_push), ["deploy-x.yml: deploy must be workflow_dispatch only, found ['push', 'workflow_dispatch']"])
        no_env = GOOD
        self.assertEqual(guard.problems_for("deploy-x.yml", no_env), ["deploy-x.yml: deploy must run under the testnet environment"])

    def test_write_permission_in_a_plain_job_passes(self):
        good = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    permissions:\n      contents: write")
        good = good.replace("          KEY: ${{ secrets.SOME_KEY }}\n", "")
        self.assertEqual(guard.problems_for("sample.yml", good), [])

    def test_write_permission_at_workflow_level(self):
        for bad_block in ("permissions:\n  contents: write\n", "permissions: write-all\n"):
            with self.subTest(block=bad_block):
                bad = GOOD.replace("permissions:\n  contents: read\n", bad_block)
                self.assertEqual(guard.problems_for("sample.yml", bad),
                                 ["sample.yml: write permission at workflow level; give it to one job without secrets"])

    def test_write_permission_next_to_a_secret(self):
        bad = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    permissions:\n      contents: write")
        self.assertEqual(guard.problems_for("sample.yml", bad),
                         ["sample.yml: job work has write permission and an environment or secrets"])

    def test_write_permission_next_to_an_environment(self):
        bad = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    environment: model\n    permissions:\n      actions: write")
        bad = bad.replace("          KEY: ${{ secrets.SOME_KEY }}\n", "")
        self.assertEqual(guard.problems_for("sample.yml", bad),
                         ["sample.yml: job work has write permission and an environment or secrets"])

    def test_write_permission_in_a_second_job_is_judged_alone(self):
        two = GOOD + "  store:\n    runs-on: ubuntu-24.04\n    permissions:\n      contents: write\n    steps:\n      - run: echo hi\n"
        self.assertEqual(guard.problems_for("sample.yml", two), [])

    def test_other_yaml_forms_of_write_next_to_a_secret(self):
        # Review 1118 finding 2: quoted values, comments, flow mappings and deeper job indentation.
        base = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    PERMS")
        forms = {
            "quoted": "permissions:\n      contents: \"write\"",
            "single quoted": "permissions:\n      contents: 'write'",
            "comment": "permissions:\n      contents: write # push reports",
            "flow": "permissions: {contents: write}",
            "flow quoted": "permissions: { actions: read, contents: \"write\" }",
            "write-all quoted": "permissions: \"write-all\"",
        }
        for label, form in forms.items():
            with self.subTest(label):
                self.assertEqual(guard.problems_for("sample.yml", base.replace("PERMS", form)),
                                 ["sample.yml: job work has write permission and an environment or secrets"])

    def test_jobs_indented_by_four_spaces(self):
        bad = GOOD.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    permissions:\n      contents: write")
        lines = bad.split("jobs:\n", 1)
        bad = lines[0] + "jobs:\n" + "\n".join(("  " + x) if x else x for x in lines[1].split("\n"))
        self.assertEqual(guard.problems_for("sample.yml", bad),
                         ["sample.yml: job work has write permission and an environment or secrets"])

    def test_a_secret_in_the_workflow_env_reaches_every_job(self):
        # Review 1118 finding 3: a top-level env: is inherited by every job.
        top = GOOD.replace("concurrency:\n", "env:\n  KEY: ${{ secrets.SOME_KEY }}\nconcurrency:\n")
        top = top.replace("          KEY: ${{ secrets.SOME_KEY }}\n", "")
        bad = top.replace("    runs-on: ubuntu-24.04", "    runs-on: ubuntu-24.04\n    permissions:\n      contents: write")
        self.assertEqual(guard.problems_for("sample.yml", bad),
                         ["sample.yml: job work has write permission and an environment or secrets"])

    def test_inherited_secrets_of_a_called_workflow(self):
        two = GOOD + "  call:\n    permissions:\n      contents: write\n    uses: ./.github/workflows/other.yml\n    secrets: inherit\n"
        self.assertIn("sample.yml: job call has write permission and an environment or secrets",
                      guard.problems_for("sample.yml", two))

    def test_repository_workflows_pass(self):
        self.assertEqual(guard.main(), 0)


if __name__ == "__main__":
    unittest.main()
