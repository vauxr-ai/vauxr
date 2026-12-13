import json
from pathlib import Path
from runpy import run_path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/release_publish.py"
CHECKS = run_path(str(SCRIPT))
TAG = "2026.12.12-2"
TAG_SHA = "a" * 40
MAIN_SHA = "b" * 40
TAG_OBJECT = "c" * 40


def github_responses(annotated):
    return {
        f"/releases/tags/{TAG}": {"tag_name": TAG, "draft": False, "published_at": "2026-12-12T23:00:00Z"},
        f"/git/ref/tags/{TAG}": {
            "ref": f"refs/tags/{TAG}",
            "object": {"sha": TAG_OBJECT, "type": "tag"} if annotated else {"sha": TAG_SHA, "type": "commit"},
        },
        f"/git/tags/{TAG_OBJECT}": {"sha": TAG_OBJECT, "object": {"sha": TAG_SHA, "type": "commit"}},
        f"/git/commits/{TAG_SHA}": {"sha": TAG_SHA},
        f"/git/commits/{MAIN_SHA}": {"sha": MAIN_SHA},
    }


@pytest.mark.parametrize("annotated", [False, True])
@pytest.mark.parametrize("target", ["pypi", "dockerhub"])
def test_source_is_an_exact_commit(annotated, target):
    resolve = CHECKS["resolve"]
    api = github_responses(annotated).__getitem__
    assert resolve(TAG, target, "release-tag", "", MAIN_SHA, api) == ("2026.12.12.post2", TAG_SHA, TAG_SHA)
    assert resolve(TAG, target, "fixed-main", f"fixed-main {target} {TAG}", MAIN_SHA, api) == (
        "2026.12.12.post2", MAIN_SHA, TAG_SHA
    )


@pytest.mark.parametrize("tag", [
    "v2026.12.12", "2026.012.12", "2026.12.01", "2026.13.1", "2025.2.29",
    "2026.12.12-01", "2026.12.12-0", "2026.12.12.post2", "2026.12.12\n", "main", "2026.12.12/",
])
def test_invalid_calver(tag):
    with pytest.raises(ValueError):
        CHECKS["calver"](tag)


@pytest.mark.parametrize("release", [{"draft": True}, {"published_at": None}, {"tag_name": "other"}])
def test_only_the_exact_published_release_is_accepted(release):
    responses = github_responses(False)
    responses[f"/releases/tags/{TAG}"].update(release)
    with pytest.raises(ValueError, match="published, non-draft"):
        CHECKS["resolve"](TAG, "pypi", "release-tag", "", MAIN_SHA, responses.__getitem__)


@pytest.mark.parametrize("target, mode, confirm", [
    ("ghcr", "release-tag", ""), ("pypi", "main", ""), ("pypi", "fixed-main", ""),
    ("pypi", "fixed-main", f"fixed-main dockerhub {TAG}"), ("pypi", "release-tag", "yes"),
])
def test_invalid_selection_never_calls_github(target, mode, confirm):
    def api(_):
        pytest.fail("Invalid selection touched GitHub")

    with pytest.raises(ValueError):
        CHECKS["resolve"](TAG, target, mode, confirm, MAIN_SHA, api)


def test_wrong_commit_is_rejected():
    responses = github_responses(True)
    responses[f"/git/commits/{TAG_SHA}"] = {"sha": MAIN_SHA}
    with pytest.raises(ValueError, match="SHA mismatch"):
        CHECKS["resolve"](TAG, "pypi", "release-tag", "", MAIN_SHA, responses.__getitem__)


@pytest.mark.parametrize("status, code, accepted", [
    (404, "MANIFEST_UNKNOWN", True), (404, "NAME_UNKNOWN", False), (200, None, False),
    (301, None, False), (401, None, False), (429, None, False), (503, None, False),
])
def test_docker_requires_explicit_missing_manifest(status, code, accepted):
    check = CHECKS["require_docker_tag_absent"]
    with patch.dict(check.__globals__, {
        "json_ok": lambda _: {"token": "dummy"},
        "get": lambda *args: (status, json.dumps({"errors": [{"code": code}]}).encode()),
    }):
        if accepted:
            check("vauxr/vauxr", TAG)
        else:
            with pytest.raises(ValueError):
                check("vauxr/vauxr", TAG)
