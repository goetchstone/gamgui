"""Rules for the workflows, checked by a text scan (no YAML dependency).

No GitHub Actions `${{ … }}` expression may be expanded inside a `run:` script. The runner
substitutes expressions into the script text *before* the shell parses it, so a value like an
upstream release tag (`gam-watch.yml`) becomes code: a tag such as `7.49.0$(curl …|sh)` ran in a job
holding `contents: write`. Values reach a script through `env:` instead, where the shell sees them as
data.

Every action is pinned by full commit SHA. A tag is mutable: whoever controls the action's repo can
move `v7` to new code, which then runs in jobs holding a token (`gam-watch.yml` can push and open
PRs). The trailing `# vX.Y.Z` comment is what Dependabot's `github-actions` ecosystem reads to bump
the SHA and the comment together.

CI keeps a coverage floor: one test leg runs `pytest --cov` against `fail_under` in pyproject. And
CI builds the .app from the pinned GAM and smoke-checks the bundle (`scripts/check_app.py`).
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.y*ml"))
_RUN = re.compile(r"^(\s*)(?:-\s+)?run:\s*(.*)$")
_USES = re.compile(r"^\s*(?:-\s+)?uses:\s*(.*?)\s*$")
_PINNED = re.compile(r"^[\w.-]+/[\w.-]+(?:/[\w./-]+)?@[0-9a-f]{40} # v\d+(?:\.\d+)*$")


def _run_scripts(text: str):
    lines = text.splitlines()
    for i, line in enumerate(lines):
        m = _RUN.match(line)
        if not m:
            continue
        indent, rest = len(m.group(1)), m.group(2)
        if rest and rest[0] not in "|>":
            yield i + 1, rest
            continue
        for j in range(i + 1, len(lines)):
            body = lines[j]
            if body.strip() and len(body) - len(body.lstrip()) <= indent:
                break
            yield j + 1, body


def test_workflows_exist():
    assert WORKFLOWS, "no workflow files found — the scan below would pass vacuously"


def test_no_expression_inside_run_scripts():
    bad = [
        f"{wf.name}:{lineno}: {src.strip()}"
        for wf in WORKFLOWS
        for lineno, src in _run_scripts(wf.read_text())
        if "${{" in src
    ]
    assert not bad, "pass these through env: instead:\n" + "\n".join(bad)


def test_scanner_catches_the_gam_watch_shape():
    sample = (
        "      - name: Bump\n"
        "        run: python scripts/bump_gam.py \"v${{ steps.check.outputs.latest }}\"\n"
        "      - name: Block\n"
        "        run: |\n"
        "          echo ok\n"
        "          echo \"${{ github.event.issue.title }}\"\n"
        "      - name: Safe\n"
        "        env:\n"
        "          T: ${{ github.token }}\n"
    )
    hits = [src for _, src in _run_scripts(sample) if "${{" in src]
    assert len(hits) == 2


def _unpinned(text: str) -> list:
    return [(i, m.group(1)) for i, line in enumerate(text.splitlines(), 1)
            if (m := _USES.match(line)) and not m.group(1).startswith("./") and not _PINNED.match(m.group(1))]


def test_every_action_is_pinned_by_commit_sha():
    uses = [line for wf in WORKFLOWS for line in wf.read_text().splitlines() if _USES.match(line)]
    assert uses, "no uses: lines found — the scan below would pass vacuously"
    bad = [f"{wf.name}:{i}: {src}" for wf in WORKFLOWS for i, src in _unpinned(wf.read_text())]
    assert not bad, "pin by full commit SHA with the version in a comment (`@<sha> # vX.Y.Z`):\n" + "\n".join(bad)


def test_pin_scanner_rejects_tags_and_short_shas():
    sample = (
        "      - uses: actions/checkout@v7\n"
        "      - uses: actions/checkout@3d3c42e\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1\n"         # no version comment
        "        uses: github/codeql-action/init@main # v4\n"
        "      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1\n"
        "        uses: github/codeql-action/init@2892aa5e19bbd11bc0cff5427e3b750a04d9e3c2 # v4.38.2\n"
        "      - uses: ./.github/actions/local\n"
    )
    assert [i for i, _ in _unpinned(sample)] == [1, 2, 3, 4]


def test_dependabot_keeps_the_pinned_actions_current():
    # A SHA pin never moves by itself; without this ecosystem the pins would only ever go stale.
    assert re.search(r'package-ecosystem:\s*"github-actions"', (ROOT / ".github" / "dependabot.yml").read_text())


def test_ci_enforces_the_coverage_floor():
    # pytest-cov applies fail_under only to a --cov run, so the gate is both halves together.
    report = re.search(r"^\[tool\.coverage\.report\]\n(?:.*\n)*?fail_under = (\d+)",
                       (ROOT / "pyproject.toml").read_text(), re.M)
    assert report and int(report[1]) >= 90, "the coverage floor in pyproject was removed or lowered"
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert re.search(r"^\s+run: pytest -q --cov\b", ci, re.M), "no CI step runs the suite under --cov"
    # The --cov step runs on one matrix leg, named by literals in its if:. Rename the leg (a pinned
    # macOS label, a Python bump) and the step silently never runs — every leg green, no floor at all.
    test_job = _jobs(ci)["test"]
    matrix = {key: re.findall(r'"?([\w.-]+)"?', values)
              for key, values in re.findall(r"^        (os|python): \[(.*)\]$", test_job, re.M)}
    leg = r"matrix\.os == '([\w.-]+)' && matrix\.python == '([\w.-]+)'"
    cov_if = re.search(r"^        if: " + leg + r"\n        run: pytest -q --cov\b", test_job, re.M)
    assert cov_if, "the --cov step must name its one leg as matrix.os == '…' && matrix.python == '…'"
    os_name, python = cov_if.groups()
    assert os_name in matrix["os"] and python in matrix["python"], f"the --cov leg ({os_name}, {python}) isn't in the matrix"
    # ...and every other leg runs the plain suite: exactly the complement, so each leg runs pytest once.
    assert re.search(r"^        if: \$\{\{ !\(" + leg.replace("([\\w.-]+)", "{}").format(
        re.escape(os_name), re.escape(python)) + r"\) \}\}\n        run: pytest -q\n", test_job, re.M)


def _jobs(text: str) -> dict:
    parts = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_ci_builds_and_smoke_checks_the_app():
    # Nothing else in CI freezes the .app: without this job a spec, lock or signing change that breaks
    # the bundle would surface only at the next local `make app`.
    jobs = _jobs((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    [job] = [body for body in jobs.values() if "run: ./scripts/build_app.sh\n" in body]
    assert "runs-on: macos-latest\n" in job and re.search(r"^    timeout-minutes: \d+", job, re.M)
    assert "run: ./scripts/fetch_gam.sh\n" in job and "--allow-unpinned" not in job  # the pinned binary
    assert "run: build/venv/bin/python scripts/check_app.py dist/GamGUI.app\n" in job


def test_jobs_that_vendor_gam_and_run_the_suite_require_its_exit_code_table():
    # tests/test_gam_exit_codes.py skips where GAM isn't vendored, which is every test leg. In a job that
    # vendors it and runs the suite, EXIT_CODES_REQUIRE_GAM turns that skip, or a build this runner's
    # Python can't read, into a failure; without it the check could pass green without ever running.
    vendoring = {}
    for wf in WORKFLOWS:
        for name, body in _jobs(wf.read_text()).items():
            if re.search(r"scripts/(?:fetch_gam\.sh|bump_gam\.py)", body) and re.search(r"pytest -q(?: *>.*)?$", body, re.M):
                vendoring[f"{wf.name}:{name}"] = bool(re.search(r'^ +EXIT_CODES_REQUIRE_GAM: "1"', body, re.M))
    assert {"ci.yml:gam-compat", "gam-watch.yml:prepare"} <= set(vendoring), vendoring
    assert all(vendoring.values()), vendoring


def test_every_job_has_a_timeout():
    # The default is six hours: a hung test, or a download that never finishes, burns it all and
    # holds a runner (and, in gam-watch, a token) that long.
    missing = [f"{wf.name}:{name}" for wf in WORKFLOWS for name, body in _jobs(wf.read_text()).items()
               if not re.search(r"^    timeout-minutes: \d+", body, re.M)]
    assert not missing, missing


# The checks branch protection requires on a pull request into main (the "main: PR gate" ruleset).
# A required check passes on "skipped" and never passes if it never reports, so each must come from a
# job that always runs on a pull request: no job-level if:, no continue-on-error, no paths filter.
REQUIRED = {"ci.yml": {"ci-ok"}, "codeql.yml": {"analyze"}, "dependency-review.yml": {"review"}, "pr-rules.yml": {"rules"}}


def test_ci_ok_needs_every_blocking_job():
    jobs = _jobs((ROOT / ".github" / "workflows" / "ci.yml").read_text())
    ci_ok = jobs["ci-ok"]
    blocking = {name for name, body in jobs.items()
                if name != "ci-ok" and "\n    continue-on-error: true\n" not in body}
    needs = set(re.search(r"^    needs: \[(.*)\]$", ci_ok, re.M)[1].replace(" ", "").split(","))
    assert needs == blocking, f"ci-ok must need exactly the blocking jobs: missing {blocking - needs}, extra {needs - blocking}"
    assert "\n    if: always()\n" in ci_ok   # without it, a failed need skips ci-ok, and a skip passes
    # Every step runs too: a step's if: without a status function is ANDed with success(), and a gate that
    # is skipped passes. Nothing may decide whether the gate runs at all, so its if: is exactly always().
    steps = ci_ok.split("\n    steps:\n", 1)[1].split("\n      - ")
    assert len(steps) == 2 and all("\n        if: always()\n" in f"\n{step}" for step in steps)
    # It reads both sources, and every attempt's jobs: a rerun of the failed jobs lists the carried-over ones in
    # its own attempt only later, and the gate judges each job by its newest attempt (failure log 2026-11-18).
    assert "\n          NEEDS: ${{ toJSON(needs) }}\n" in ci_ok
    assert "/actions/runs/$GITHUB_RUN_ID/jobs?filter=all&per_page=100" in ci_ok and "/attempts/" not in ci_ok
    assert "\n      actions: read" in ci_ok and "\n      contents: read\n" in ci_ok
    assert re.search(r'^          python3 -I scripts/ci_gate\.py "\$RUNNER_TEMP/jobs\.json"$', ci_ok, re.M)
    # The names the gate goes by, held to the jobs they come from (it matches a need to its job by name).
    spec = importlib.util.spec_from_file_location("ci_gate", ROOT / "scripts" / "ci_gate.py")
    gate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gate)
    names = {job_id: re.search(r"^    name: (.*)$", body, re.M)[1] for job_id, body in jobs.items()}
    assert names["ci-ok"] == gate.SELF
    assert {names[job_id] for job_id in jobs if job_id != "ci-ok" and job_id not in blocking} == gate.NON_BLOCKING
    assert all(names[job_id].startswith(f"{job_id} (") for job_id in blocking), names


def test_the_required_checks_always_report_on_a_pull_request():
    for wf_name, job_ids in REQUIRED.items():
        text = (ROOT / ".github" / "workflows" / wf_name).read_text()
        trigger = text.split("\njobs:\n", 1)[0]
        assert re.search(r"^  pull_request:", trigger, re.M), wf_name
        assert not re.search(r"^\s+paths(?:-ignore)?:", trigger, re.M), f"{wf_name}: a paths filter skips the check"
        jobs = _jobs(text)
        for job_id in job_ids:
            body = jobs[job_id]
            assert "\n    continue-on-error:" not in body, f"{wf_name}:{job_id}"
            assert job_id == "ci-ok" or not re.search(r"^    if:", body, re.M), f"{wf_name}:{job_id} can be skipped"


def test_the_release_build_never_holds_the_write_token():
    # release.yml: the job that builds runs the app's code (pip installs, PyInstaller) and keeps the workflow's read-only
    # token; only the job that attaches the files may write, and it checks out and runs nothing from the repository.
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text()
    assert re.search(r"^on:\n  release:\n    types: \[published\]\n\n", text, re.M)
    assert re.search(r"^permissions:\n  contents: read\n\n", text, re.M)   # exactly that, nothing after it
    jobs = _jobs(text)
    assert set(jobs) == {"build", "attach"}
    build, attach = jobs["build"], jobs["attach"]
    assert "permissions:" not in build and "        run: python scripts/build_windows.py\n" in build
    assert "\n    needs: build\n" in attach and "actions/checkout@" not in attach and "python" not in attach
    assert re.findall(r"^      (\S+): write", attach, re.M) == ["contents", "id-token", "attestations"]
    runs = [src for _, src in _run_scripts(attach)]
    assert any("gh release upload " in src for src in runs) and not any("--clobber" in src for src in runs)


def test_every_documented_check_of_the_release_zip_names_its_workflow():
    # `gh attestation verify --repo goetchstone/gamgui` alone accepts an attestation from any workflow in the repo, at
    # any ref; only --signer-workflow and --source-ref tie the zip to release.yml run on a release's tag.
    docs = [ROOT / "README.md", ROOT / "SECURITY.md", *sorted((ROOT / "docs").rglob("*.md")), *WORKFLOWS]
    lines = [(d.name, line) for d in docs for line in d.read_text(encoding="utf-8").splitlines()
             if "gh attestation verify" in line and "goetchstone/gamgui" in line]
    assert lines, "no documented check found — the scan below would pass vacuously"
    pinned = "--signer-workflow goetchstone/gamgui/.github/workflows/release.yml --source-ref refs/tags/v"
    assert all(pinned in line for _, line in lines), [name for name, line in lines if pinned not in line]
