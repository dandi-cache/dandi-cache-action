import pathlib
import re

import pytest
import yaml

_REPOSITORY_ROOT = pathlib.Path(__file__).parent.parent
_README_PATH = _REPOSITORY_ROOT / "README.md"
_VERSION_PATH = _REPOSITORY_ROOT / "VERSION"
_ACTION_PATHS = sorted([_REPOSITORY_ROOT / "action.yml", *_REPOSITORY_ROOT.glob("*/action.yml")])
_SELF_REFERENCE_PATTERN = re.compile(r"dandi-cache/dandi-cache-action(?:/[a-z-]+)?@(v[\w.]+)")

#: The tag this tree is published under, which is the tag a cache pins.
_VERSION = _VERSION_PATH.read_text(encoding="utf-8").strip()


@pytest.mark.ai_generated
def test_version_file_names_a_single_integer_tag() -> None:
    """These actions are versioned by one integer, so anything finer than that is not a tag here.

    A cache pins this tag and the tag moves, so the version a cache depends on is the interface,
    not the tree. A `vX.Y.Z` would offer a precision this repository does not keep.
    """
    assert re.fullmatch(r"v\d+", _VERSION) is not None, _VERSION


@pytest.mark.ai_generated
def test_actions_are_discovered() -> None:
    action_names = [path.parent.name if path.parent != _REPOSITORY_ROOT else "." for path in _ACTION_PATHS]

    assert action_names == [".", "build-and-publish-image", "queue-update"]


@pytest.mark.ai_generated
def test_every_self_reference_names_the_version_being_published() -> None:
    """Nothing in the repository may point at a tag other than the one `VERSION` names.

    A reference left on the previous tag resolves and runs, and keeps running what it ran the day it
    was written, so neither a test of the files against each other nor a workflow run catches it.
    The expected tag comes from `VERSION` rather than from a literal here, because a literal only
    proves the references agree with this test, which every one of them naming the old tag satisfies
    just as well.
    """
    sources = [_README_PATH, *_ACTION_PATHS]

    stale = {
        f"{path.relative_to(_REPOSITORY_ROOT)}: {tag}"
        for path in sources
        for tag in _SELF_REFERENCE_PATTERN.findall(path.read_text(encoding="utf-8"))
        if tag != _VERSION
    }

    assert stale == set()


@pytest.mark.ai_generated
@pytest.mark.parametrize("action_path", _ACTION_PATHS, ids=lambda path: path.parent.name or "root")
def test_every_run_step_declares_its_shell(action_path: pathlib.Path) -> None:
    """A composite action has no default shell, so a `run` without one fails when it is reached."""
    action = yaml.safe_load(action_path.read_text(encoding="utf-8"))

    assert action["runs"]["using"] == "composite"
    for step in action["runs"]["steps"]:
        if "run" in step:
            assert step.get("shell") == "bash", step.get("name")


@pytest.mark.ai_generated
@pytest.mark.parametrize("action_path", _ACTION_PATHS, ids=lambda path: path.parent.name or "root")
def test_every_optional_input_has_a_default(action_path: pathlib.Path) -> None:
    action = yaml.safe_load(action_path.read_text(encoding="utf-8"))

    for name, specification in action.get("inputs", {}).items():
        assert specification.get("required") is True or "default" in specification, name


@pytest.mark.ai_generated
def test_the_image_is_pushed_only_after_every_check() -> None:
    """A tag on ghcr must only ever name an image that passed the checks.

    When the build step pushed, `:latest` was published before any check ran, so a failing check
    reported on an image every cache was already pulling. The build now only loads the image, and
    the one step that pushes comes after every step that runs something against it.
    """
    action = yaml.safe_load((_REPOSITORY_ROOT / "build-and-publish-image" / "action.yml").read_text(encoding="utf-8"))
    steps = action["runs"]["steps"]

    build = next(step for step in steps if step.get("uses", "").startswith("docker/build-push-action@"))
    assert build["with"]["push"] is False
    assert build["with"]["load"] is True

    pushes = [index for index, step in enumerate(steps) if "docker push" in step.get("run", "")]
    checks = [index for index, step in enumerate(steps) if "docker run" in step.get("run", "")]
    assert len(pushes) == 1
    assert checks
    assert pushes[0] > max(checks)


def _update_step(name: str, action: str = "action.yml") -> str:
    action = yaml.safe_load((_REPOSITORY_ROOT / action).read_text(encoding="utf-8"))
    return next(step for step in action["runs"]["steps"] if step.get("name") == name)


_CHAIN_STEP_NAME = "Queue the next run while a backlog remains"
_GATE_STEP_NAME = "Skip if a run started since this one was triggered has already succeeded"
_KEEP_ALIVE_STEP_NAME = "Queue a keep-alive run when nothing else will start the next update"
_QUEUE_UPDATE_ACTION = "queue-update/action.yml"
_QUEUE_UPDATE_STEP_NAME = "Dispatch the update unless a run is already waiting"

#: A stand-in for `gh`: canned JSON per subcommand, filtered through `jq` the way `gh --jq` does, and
#: a record of every `workflow run` it was asked to make.
_STUB_GH = """#!/bin/bash
jq_expression=""; previous=""
for argument in "$@"; do [ "$previous" = "--jq" ] && jq_expression="$argument"; previous="$argument"; done
answer_or_fail() { [ -n "$1" ] || exit 1; echo "$1" | jq -r "$jq_expression"; }
case "$*" in
  "run view"*) echo "{\\"createdAt\\":\\"$STUB_CREATED\\"}" | jq -r "$jq_expression";;
  "run list"*"--status success"*) echo "$STUB_SUCCESSES" | jq -r "$jq_expression";;
  "run list"*"keep-alive.yml"*) answer_or_fail "$STUB_KEEP_ALIVE_RUNS";;
  "run list"*) echo "$STUB_RUNS" | jq -r "$jq_expression";;
  "api repos/"*"/actions/runs"*) echo "{\\"workflow_runs\\": $STUB_RUNS}" | jq -r "$jq_expression";;
  "api repos/"*"/environments/"*) answer_or_fail "$STUB_ENVIRONMENT";;
  "workflow run"*) echo "$*" >> "$STUB_CALLS"; exit "${STUB_DISPATCH_EXIT:-0}";;
esac
"""


def _run_step(
    step_name: str, tmp_path: pathlib.Path, environment: dict, *, action: str = "action.yml", expect_exit: int = 0
) -> tuple[str, str]:
    """Run one step's script the way a composite action does, against the stub `gh`."""
    import os
    import shutil
    import subprocess

    if shutil.which("jq") is None or shutil.which("bash") is None:
        pytest.skip("needs bash and jq")
    script = (
        _update_step(step_name, action)["run"]
        .replace("${{ github.repository }}", "dandi-cache/example")
        .replace("${{ github.run_id }}", "1")
        .replace("${{ github.workflow }}", "Update")
        .replace("${{ github.ref_name }}", "main")
    )
    stub_directory = tmp_path / "bin"
    stub_directory.mkdir(exist_ok=True)
    (stub_directory / "gh").write_text(_STUB_GH)
    (stub_directory / "gh").chmod(0o755)
    calls = tmp_path / "calls"
    calls.touch()
    output = tmp_path / "output"
    completed = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", script],
        env={
            **os.environ,
            "PATH": f"{stub_directory}:{os.environ['PATH']}",
            "STUB_CALLS": str(calls),
            "GITHUB_OUTPUT": str(output),
            **environment,
        },
        capture_output=True,
        text=True,
    )
    assert completed.returncode == expect_exit, completed.stderr
    return calls.read_text(), output.read_text() if output.exists() else ""


_RUNNING = '[{"status": "in_progress"}]'


def _batch_log(batch: int, new: int, *, stop: str = "", summary: str = "") -> str:
    """A log the way the library writes it: the batch, then any limit that stopped it, then the write."""
    lines = [f"INFO Processing {batch} items (100 already recorded)."]
    if stop:
        lines.append(f"WARNING {stop}")
    lines.append(f"INFO Wrote 600 records to /tmp/derivatives/x.jsonl ({new} new, 3 failed) in 1.0 min")
    if summary:
        lines.append(f"INFO Batch summary: {summary}")
    return "\n".join(lines) + "\n"


_STOPPED_FOR_TIME = (
    "[120/500] sub-01.nwb: the batch has run for its 240-minute limit, so it stops after 120 of 500 items and "
    "writes what it has, rather than being killed with the job and losing it."
)
_ABANDONED_AT_TIME = (
    "The batch has run for its 240-minute limit while 4 items were still running, so it abandons them and "
    "writes what it has, rather than being killed with the job and losing it: a, b, c, d."
)


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("log", "limit", "runs", "dispatch_exit", "expect_dispatch"),
    [
        pytest.param(_batch_log(500, 120), 500, _RUNNING, 0, True, id="backlog-left"),
        pytest.param(_batch_log(380, 380), 500, _RUNNING, 0, False, id="batch-not-full"),
        pytest.param(_batch_log(500, 0), 500, _RUNNING, 0, False, id="nothing-new"),
        pytest.param(
            _batch_log(500, 120), 500, '[{"status": "in_progress"}, {"status": "pending"}]', 0, False, id="another-waiting"
        ),
        pytest.param(None, 500, "[]", 0, False, id="no-batch-log"),
        pytest.param(
            _batch_log(500, 120),
            500,
            '[{"status": "in_progress"}, {"status": "waiting", "path": ".github/workflows/keep-alive.yml"}]',
            0,
            True,
            id="a-waiting-keep-alive-does-not-block-it",
        ),
        pytest.param(_batch_log(500, 120), 500, _RUNNING, 1, True, id="dispatch-refused-is-not-a-failure"),
        pytest.param(
            _batch_log(380, 100, stop=_STOPPED_FOR_TIME.replace("of 500", "of 380")),
            500,
            _RUNNING,
            0,
            True,
            id="stopped-for-time-under-the-limit",
        ),
        pytest.param(
            _batch_log(380, 100, stop=_ABANDONED_AT_TIME), 500, _RUNNING, 0, True, id="abandoned-at-time-under-the-limit"
        ),
        pytest.param(
            _batch_log(380, 0, stop=_ABANDONED_AT_TIME),
            None,
            _RUNNING,
            0,
            False,
            id="array-sizes-stopped-for-time-with-nothing-new",
        ),
        pytest.param(
            _batch_log(380, 0, summary="considered=380 new=0 failed=370 left=4 stopped=time"),
            None,
            _RUNNING,
            0,
            False,
            id="array-sizes-summary-with-nothing-new",
        ),
        pytest.param(
            _batch_log(380, 380, stop=_STOPPED_FOR_TIME.replace("120 of 500", "380 of 380")),
            500,
            _RUNNING,
            0,
            False,
            id="stopped-for-time-on-the-last-item",
        ),
        pytest.param(
            _batch_log(2000, 120, stop=_STOPPED_FOR_TIME.replace("of 500", "of 2000")),
            None,
            _RUNNING,
            0,
            True,
            id="no-limit-stopped-for-time",
        ),
        pytest.param(_batch_log(2000, 120), None, _RUNNING, 0, False, id="no-limit-finished"),
        pytest.param(
            _batch_log(2000, 120, summary="considered=2000 new=120 failed=0 left=1880 stopped=time"),
            None,
            _RUNNING,
            0,
            True,
            id="summary-stopped-for-time",
        ),
        pytest.param(
            _batch_log(2000, 120, summary="considered=2000 new=120 failed=0 left=1880 stopped=memory"),
            None,
            _RUNNING,
            0,
            True,
            id="summary-stopped-for-memory",
        ),
        pytest.param(
            _batch_log(380, 120, summary="considered=380 new=120 failed=0 left=0 stopped=none"),
            500,
            _RUNNING,
            0,
            False,
            id="summary-finished-under-the-limit",
        ),
        pytest.param(
            _batch_log(380, 120, stop=_STOPPED_FOR_TIME.replace("of 500", "of 380")) + _batch_log(10, 10),
            500,
            _RUNNING,
            0,
            False,
            id="only-the-last-batch-counts",
        ),
    ],
)
def test_an_update_queues_the_next_run_only_while_a_backlog_remains(
    tmp_path: pathlib.Path, log, limit, runs, dispatch_exit, expect_dispatch
) -> None:
    """Chain on a batch that was full or cut short by a limit and made progress, and on nothing else.

    A batch that recorded nothing would chain the same failures forever, which is what a time-limited
    run of valid-nwb-file-to-array-sizes does on most runs. A run queued while another waits would
    cancel it where workflows share a concurrency group.
    """
    logs = tmp_path / "derivatives-dataset" / "logs"
    logs.mkdir(parents=True)
    if log is not None:
        (logs / "update_2026-10-04T10-00-00Z.log").write_text(log)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "cache.toml").write_text("[operations.update]\n" + (f"limit = {limit}\n" if limit else ""))

    calls, output = _run_step(
        _CHAIN_STEP_NAME,
        tmp_path,
        {
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_WORKSPACE": str(workspace),
            "OPERATION": "update",
            "LIMIT": "",
            "WORKFLOW_REF": "dandi-cache/example/.github/workflows/update.yml@refs/heads/main",
            "STUB_RUNS": runs,
            "STUB_DISPATCH_EXIT": str(dispatch_exit),
        },
    )
    assert bool(calls) is expect_dispatch
    if expect_dispatch:
        assert calls.startswith("workflow run update.yml --repo dandi-cache/example --ref main")
    # The keep-alive stands aside whenever a next run is already coming, whether queued here or waiting.
    assert ("next-run-queued=true" in output) is (
        (expect_dispatch and dispatch_exit == 0) or "pending" in runs
    )


@pytest.mark.ai_generated
def test_only_an_update_outside_testing_chains() -> None:
    """A refresh's batch is always full, so it would never stop; a testing run writes nothing real."""
    condition = _update_step(_CHAIN_STEP_NAME)["if"]
    assert "inputs.operation == 'update'" in condition
    assert "inputs.testing != 'true'" in condition
    assert "steps.gate.outputs.should-run == 'true'" in condition


def _minutes_ago(minutes: int) -> str:
    import datetime

    moment = datetime.datetime.now(tz=datetime.UTC) - datetime.timedelta(minutes=minutes)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _keep_alive_runs(status: str, minutes_ago: int) -> str:
    return f'[{{"status": "{status}", "createdAt": "{_minutes_ago(minutes_ago)}"}}]'


_TIMER_60 = '{"name": "keep-alive", "protection_rules": [{"type": "wait_timer", "wait_timer": 60}]}'


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("minutes", "environment", "keep_alive_runs", "expect_dispatch"),
    [
        pytest.param("60", _TIMER_60, "[]", True, id="first-keep-alive"),
        pytest.param("60", _TIMER_60, _keep_alive_runs("completed", 66), True, id="timer-held"),
        pytest.param("60", _TIMER_60, _keep_alive_runs("waiting", 20), False, id="one-outstanding"),
        pytest.param("60", _TIMER_60, _keep_alive_runs("queued", 0), False, id="one-just-queued"),
        pytest.param(
            "60",
            _TIMER_60.replace("60}", "120}"),
            _keep_alive_runs("waiting", 90),
            False,
            id="one-outstanding-on-a-longer-timer",
        ),
        pytest.param("60", _TIMER_60, _keep_alive_runs("completed", 6), False, id="timer-did-not-hold"),
        pytest.param(
            "60",
            '{"name": "keep-alive", "protection_rules": [{"type": "wait_timer", "wait_timer": 30}]}',
            "[]",
            False,
            id="timer-shorter-than-the-interval",
        ),
        pytest.param("60", '{"protection_rules": []}', "[]", False, id="environment-has-no-timer"),
        pytest.param("60", "", "[]", False, id="environment-unreadable"),
        pytest.param("60", _TIMER_60, "", False, id="no-keep-alive-workflow"),
        pytest.param("10", _TIMER_60, "[]", False, id="interval-too-short"),
        pytest.param("hourly", _TIMER_60, "[]", False, id="interval-not-a-number"),
    ],
)
def test_a_keep_alive_is_queued_only_when_its_timer_will_space_the_runs(
    tmp_path: pathlib.Path, minutes: str, environment: str, keep_alive_runs: str, expect_dispatch: bool
) -> None:
    """One keep-alive at a time, never within the interval of the last, and only behind a real timer.

    A job naming an environment that does not exist creates it with no timer, and a keep-alive with
    no timer would dispatch the next update at once, every time.
    """
    calls, _ = _run_step(
        _KEEP_ALIVE_STEP_NAME,
        tmp_path,
        {
            "KEEP_ALIVE_MINUTES": minutes,
            "STUB_ENVIRONMENT": environment,
            "STUB_KEEP_ALIVE_RUNS": keep_alive_runs,
        },
    )
    assert bool(calls) is expect_dispatch
    if expect_dispatch:
        assert calls.startswith("workflow run keep-alive.yml --repo dandi-cache/example --ref main")


@pytest.mark.ai_generated
def test_a_keep_alive_is_queued_only_when_nothing_else_will_start_the_next_update() -> None:
    """It is opt-in, stands aside for a chained or waiting run, and never loops on a branch or a test."""
    condition = _update_step(_KEEP_ALIVE_STEP_NAME)["if"]
    assert "inputs.keep-alive-minutes != ''" in condition
    assert "steps.chain.outputs.next-run-queued != 'true'" in condition
    assert "steps.gate.outputs.should-run == 'true'" in condition
    assert "inputs.operation == 'update'" in condition
    assert "inputs.testing != 'true'" in condition
    assert "github.ref_name == github.event.repository.default_branch" in condition
    assert "always()" not in condition
    assert "failure()" not in condition

    action = yaml.safe_load((_REPOSITORY_ROOT / "action.yml").read_text(encoding="utf-8"))
    assert action["inputs"]["keep-alive-minutes"]["default"] == ""
    names = [step.get("name") for step in action["runs"]["steps"]]
    assert names.index(_KEEP_ALIVE_STEP_NAME) == names.index(_CHAIN_STEP_NAME) + 1


def _run_of(status: str, workflow: str) -> str:
    return f'[{{"status": "{status}", "path": ".github/workflows/{workflow}"}}]'


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("runs", "dispatch_exit", "expect_dispatch", "expect_exit"),
    [
        pytest.param(_run_of("in_progress", "keep-alive.yml"), 0, True, 0, id="idle"),
        pytest.param(_run_of("in_progress", "update.yml"), 0, True, 0, id="behind-a-running-update"),
        pytest.param(_run_of("pending", "update.yml"), 0, False, 0, id="an-update-waiting"),
        pytest.param(_run_of("pending", "keep-alive.yml"), 0, True, 0, id="another-keep-alive"),
        pytest.param("[]", 1, True, 1, id="dispatch-refused-fails-the-keep-alive"),
    ],
)
def test_queue_update_never_cancels_a_waiting_run(
    tmp_path: pathlib.Path, runs: str, dispatch_exit: int, expect_dispatch: bool, expect_exit: int
) -> None:
    """A new pending run cancels one already waiting in its concurrency group, so none is added then."""
    calls, _ = _run_step(
        _QUEUE_UPDATE_STEP_NAME,
        tmp_path,
        {
            "WORKFLOW_REF": "dandi-cache/example/.github/workflows/keep-alive.yml@refs/heads/main",
            "STUB_RUNS": runs,
            "STUB_DISPATCH_EXIT": str(dispatch_exit),
        },
        action=_QUEUE_UPDATE_ACTION,
        expect_exit=expect_exit,
    )
    assert bool(calls) is expect_dispatch
    if expect_dispatch:
        assert calls.startswith("workflow run update.yml --repo dandi-cache/example --ref main")


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("successes", "should_run"),
    [
        pytest.param('[{"startedAt": "2026-10-04T10:00:00Z"}]', "true", id="queued-behind-an-earlier-run"),
        pytest.param(
            '[{"startedAt": "2026-10-04T12:30:00Z"}, {"startedAt": "2026-10-04T10:00:00Z"}]',
            "false",
            id="a-later-run-already-succeeded",
        ),
        pytest.param("[]", "true", id="no-successes"),
    ],
)
def test_a_queued_run_is_skipped_only_when_a_later_started_run_succeeded(
    tmp_path: pathlib.Path, successes: str, should_run: str
) -> None:
    """A run that was already going when this one was queued did not cover it.

    That is the run a chained or scheduled run waits behind, and with a batch limit it left the
    rest of the backlog. The gate used to skip on any run *finishing* after this one was queued,
    which skipped exactly the run that should follow it.
    """
    _, output = _run_step(
        _GATE_STEP_NAME,
        tmp_path,
        {"STUB_CREATED": "2026-10-04T12:00:00Z", "STUB_SUCCESSES": successes},
    )
    assert output.strip() == f"should-run={should_run}"


_RELEASE_WORKFLOW_PATH = _REPOSITORY_ROOT / ".github" / "workflows" / "prepare_release.yml"


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("released", "changed_path", "expect_exit", "expect_prepare"),
    [
        pytest.param(True, ".pre-commit-config.yaml", 0, "false", id="released-and-no-action-changed"),
        pytest.param(True, "action.yml", 1, None, id="released-and-the-action-changed"),
        pytest.param(True, "build-and-publish-image/action.yml", 1, None, id="released-and-a-nested-action-changed"),
        pytest.param(False, "action.yml", 0, "true", id="not-released-yet"),
    ],
)
def test_a_frozen_version_refuses_only_a_change_to_an_action(
    tmp_path: pathlib.Path, released: bool, changed_path: str, expect_exit: int, expect_prepare: str | None
) -> None:
    """A pre-commit autoupdate on a released version is not a forgotten bump.

    Failing on it sent a failure notice every quarter for a merge that changed nothing a cache runs.
    """
    import os
    import shutil
    import subprocess

    if shutil.which("git") is None or shutil.which("bash") is None:
        pytest.skip("needs bash and git")
    workflow = yaml.safe_load(_RELEASE_WORKFLOW_PATH.read_text(encoding="utf-8"))
    (step,) = [step for step in workflow["jobs"]["Draft"]["steps"] if step.get("id") == "frozen"]

    def git(*arguments: str, cwd: pathlib.Path) -> str:
        return subprocess.run(["git", *arguments], cwd=cwd, check=True, capture_output=True, text=True).stdout

    origin = tmp_path / "origin.git"
    git("init", "--quiet", "--bare", str(origin), cwd=tmp_path)
    clone = tmp_path / "clone"
    git("init", "--quiet", str(clone), cwd=tmp_path)
    git("config", "user.email", "test@example.com", cwd=clone)
    git("config", "user.name", "test", cwd=clone)
    git("remote", "add", "origin", str(origin), cwd=clone)
    for path in ("action.yml", "build-and-publish-image/action.yml", ".pre-commit-config.yaml"):
        (clone / path).parent.mkdir(parents=True, exist_ok=True)
        (clone / path).write_text("before\n")
    git("add", ".", cwd=clone)
    git("commit", "--quiet", "-m", "released", cwd=clone)
    if released:
        git("tag", "v5", cwd=clone)
    (clone / changed_path).write_text("after\n")
    git("commit", "--quiet", "-am", "merged", cwd=clone)

    stub_directory = tmp_path / "bin"
    stub_directory.mkdir()
    (stub_directory / "gh").write_text(f"#!/bin/bash\necho {'false' if released else ''}\n")
    (stub_directory / "gh").chmod(0o755)
    output = tmp_path / "output"
    completed = subprocess.run(
        ["bash", "-eo", "pipefail", "-c", step["run"]],
        cwd=clone,
        env={
            **os.environ,
            "PATH": f"{stub_directory}:{os.environ['PATH']}",
            "TAG": "v5",
            "GITHUB_SHA": git("rev-parse", "HEAD", cwd=clone).strip(),
            "GITHUB_OUTPUT": str(output),
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        },
        capture_output=True,
        text=True,
    )
    assert completed.returncode == expect_exit, completed.stderr
    if expect_prepare is not None:
        assert output.read_text().strip() == f"prepare={expect_prepare}"


@pytest.mark.ai_generated
def test_dist_is_staged_by_the_pipeline_and_published_as_files() -> None:
    """The pipeline stages `dist` and dist-bundle-action publishes it, so every consumer URL stays the same."""
    action = yaml.safe_load((_REPOSITORY_ROOT / "action.yml").read_text(encoding="utf-8"))
    names = [step.get("name") for step in action["runs"]["steps"]]
    run = _update_step("Run the update with provenance")
    publish = _update_step("Publish dist")

    assert run["env"]["PUBLISH_DIST"] == "false"
    assert re.fullmatch(r"CodyCBakerPhD/dist-bundle-action@v\d+", publish["uses"]) is not None
    assert publish["with"]["format"] == "files"
    assert publish["with"]["root"] == "${{ steps.run.outputs.dist-directory }}"
    assert "steps.run.outputs.dist-directory != ''" in publish["if"]
    assert names.index("Publish dist") == names.index("Run the update with provenance") + 1


def test_files_nearing_the_size_limit_send_their_own_notification() -> None:
    """The pipeline reports files near GitHub's limit as step outputs, and those reach someone even on a green run."""
    notify = _update_step("Notify on files nearing GitHub's size limit")

    assert notify["uses"].startswith("dawidd6/action-send-mail@")
    assert notify["if"].startswith("${{ always() && inputs.mail-username != ''")
    for output in ("steps.run.outputs.size-warnings", "steps.run.outputs.dist-size-warnings"):
        assert f"{output} != ''" in notify["if"]
        assert output in notify["with"]["body"]


_ARCHIVE_STEP_NAME = "Name the archive for the notifications"
_MAIL_ACTIONS = ["action.yml", "build-and-publish-image/action.yml"]


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("cache_toml", "label"),
    [
        pytest.param('[cache]\nname = "example"\narchive = "ember"\n', "EMBER", id="ember"),
        pytest.param('[cache]\nname = "example"\narchive = "dandi"\n', "DANDI", id="dandi"),
        pytest.param('[cache]\nname = "example"\n', "DANDI", id="unnamed-is-dandi"),
        pytest.param(None, "DANDI", id="no-checkout"),
        pytest.param("[cache\n", "DANDI", id="unreadable"),
        pytest.param('[cache]\narchive = "x\\nInjected"\n', "DANDI", id="not-a-name"),
    ],
)
@pytest.mark.parametrize("action", _MAIL_ACTIONS)
def test_notifications_name_the_archive_the_cache_describes(
    tmp_path: pathlib.Path, cache_toml: str | None, label: str, action: str
) -> None:
    """Caches of EMBER run these actions too, so their mail says EMBER, and anything unclear says DANDI."""
    if cache_toml is not None:
        (tmp_path / "cache.toml").write_text(cache_toml)

    _, output = _run_step(_ARCHIVE_STEP_NAME, tmp_path, {"CACHE_TOML": str(tmp_path / "cache.toml")}, action=action)

    assert output == f"label={label}\n"


@pytest.mark.ai_generated
@pytest.mark.parametrize("action", _MAIL_ACTIONS)
def test_every_notification_follows_the_archive(action: str) -> None:
    """No mail hard-codes DANDI, and the step naming the archive runs before any of them."""
    steps = yaml.safe_load((_REPOSITORY_ROOT / action).read_text(encoding="utf-8"))["runs"]["steps"]
    names = [step.get("name") for step in steps]
    mails = [step for step in steps if step.get("uses", "").startswith("dawidd6/action-send-mail@")]

    assert mails
    assert _update_step(_ARCHIVE_STEP_NAME, action)["if"].startswith("${{ always() && inputs.mail-username != ''")
    for mail in mails:
        assert names.index(mail["name"]) > names.index(_ARCHIVE_STEP_NAME)
        for field in ("subject", "from", "body"):
            assert "DANDI Cache" not in mail["with"][field], (mail["name"], field)
        assert "steps.archive.outputs.label" in mail["with"]["subject"]


_FAILURE_STEP_NAME = "Summarize the failure for the notification"
_TRACEBACK = """[INFO] == Command start (output follows) =====
2026-12-26T10:38:34Z INFO Update example (base directory /tmp).
Traceback (most recent call last):
  File "/workspace/code/update.py", line 86, in <module>
    main()
    ~~~~^^
{error}
[INFO] == Command exit (modification check follows) =====
run(error): /home/runner/work/_temp/derivatives-dataset (dataset) [docker run --rm ...]
action summary:
  run (error: 1)
"""
_GIT_503 = "fatal: unable to access 'https://x-access-token:s3cret@github.com/a/b.git/': The requested URL returned error: 503"


def _summarize(tmp_path: pathlib.Path, *, log: str | None, failed: str = "run") -> str:
    if log is not None:
        (tmp_path / f"{'pull' if failed == 'pull' else 'update'}-output.log").write_text(log)
    _, output = _run_step(
        _FAILURE_STEP_NAME,
        tmp_path,
        {
            "RUNNER_TEMP": str(tmp_path),
            "TOKEN": "s3cret",
            "PULL_OUTCOME": "failure" if failed == "pull" else "success",
            "RUN_OUTCOME": "failure" if failed == "run" else "skipped",
        },
    )
    return output


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("failed", "log", "service"),
    [
        pytest.param(
            "run",
            _TRACEBACK.format(error="urllib.error.HTTPError: HTTP Error 503: Backend.max_conn reached"),
            None,
            id="bare-503",
        ),
        pytest.param(
            "run",
            _TRACEBACK.format(
                error="ConnectionError: GitHub's raw file service did not serve https://raw.githubusercontent.com/a/b "
                "in 5 attempts over 30 seconds (<urlopen error [Errno -3] Temporary failure in name resolution>)."
            ),
            "GitHub",
            id="raw-files-unreachable",
        ),
        pytest.param(
            "run",
            f"{_GIT_503}\nERROR: 'git clone derivatives' failed after 5 attempts.\n",
            "GitHub",
            id="clone-gave-up",
        ),
        pytest.param(
            "pull",
            'Error response from daemon: Get "https://ghcr.io/v2/": net/http: TLS handshake timeout\n',
            "GitHub",
            id="image-pull",
        ),
    ],
)
def test_an_outage_is_named_in_the_notification(
    tmp_path: pathlib.Path, failed: str, log: str, service: str | None
) -> None:
    output = _summarize(tmp_path, log=log, failed=failed)

    assert f"note= ({service or 'service'} outage, nothing to do)\n" in output
    assert f"an outage at {service or 'an outside service'}, not a problem with the cache" in output
    assert "Error: " in output


@pytest.mark.ai_generated
@pytest.mark.parametrize(
    ("failed", "log", "expected"),
    [
        pytest.param("run", _TRACEBACK.format(error="KeyError: 'arrays'"), "Error: KeyError: 'arrays'", id="a-bug"),
        pytest.param(
            "run",
            _TRACEBACK.format(error="TimeoutError: The read operation timed out"),
            "Error: TimeoutError",
            id="a-timeout-of-nothing-named",
        ),
        pytest.param(
            "run",
            f"{_GIT_503}\nWARNING: 'git clone derivatives' failed (attempt 1/5); retrying in 5s.\n"
            "2026-12-26T10:38:34Z INFO Processing 83 items (0 already recorded).\n",
            "could not be read automatically",
            id="killed-after-a-recovered-retry",
        ),
        pytest.param("run", None, "could not be read automatically", id="no-log"),
        pytest.param("neither", None, "could not be read automatically", id="another-step-failed"),
    ],
)
def test_anything_else_is_reported_as_an_ordinary_failure(
    tmp_path: pathlib.Path, failed: str, log: str | None, expected: str
) -> None:
    """Calling a broken cache an outage would tell its maintainer to ignore it."""
    output = _summarize(tmp_path, log=log, failed=failed)

    assert "note=\n" in output
    assert expected in output
    assert "nothing for you to do" not in output


@pytest.mark.ai_generated
def test_the_notification_never_carries_the_token(tmp_path: pathlib.Path) -> None:
    """The runner masks secrets in its log, not in a file or a mail."""
    output = _summarize(tmp_path, log=f"{_GIT_503}\nfatal: bad token s3cret, returned error: 503\n")
    assert "bad token ***" in output

    output = _summarize(tmp_path, log=f"{_GIT_503}\n")
    assert "https://github.com/a/b.git/" in output
    assert "s3cret" not in output


@pytest.mark.ai_generated
def test_the_failure_notification_uses_the_summary() -> None:
    names = [step.get("name") for step in yaml.safe_load((_REPOSITORY_ROOT / "action.yml").read_text())["runs"]["steps"]]
    mail = _update_step("Notify on failure")["with"]

    assert names.index("Notify on failure") > names.index(_FAILURE_STEP_NAME)
    assert "steps.failure.outputs.note" in mail["subject"]
    assert "steps.failure.outputs.summary ||" in mail["body"]
    assert _update_step("Run the update with provenance")["run"].endswith('2>&1 | tee "${RUNNER_TEMP}/update-output.log"')
