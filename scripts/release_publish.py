"""Source resolution and pre-publish checks for the release workflow."""

import datetime
import json
import os
import re
import sys
import tarfile
import tomllib
import zipfile
from email import message_from_bytes
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def get(url, headers=None):
    # A redirect or transport failure is never evidence of an absent version.
    try:
        with build_opener(NoRedirect()).open(Request(url, headers=headers or {}), timeout=30) as response:
            return response.status, response.read()
    except HTTPError as error:
        with error:
            return error.code, error.read()


def json_ok(url, headers=None):
    status, body = get(url, headers)
    if status != 200:
        raise ValueError(f"Expected HTTP 200 from {url}; got {status}")
    return json.loads(body)


def calver(tag):
    match = re.fullmatch(r"([1-9][0-9]{3})\.([1-9][0-9]?)\.([1-9][0-9]?)(?:-([1-9][0-9]*))?", tag)
    if not match or len(tag) > 128:
        raise ValueError("Expected YYYY.M.D or YYYY.M.D-N without leading zeroes")
    year, month, day, suffix = match.groups()
    datetime.date(int(year), int(month), int(day))
    return f"{year}.{month}.{day}" + (f".post{suffix}" if suffix else "")


def sha(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ValueError("Expected a full Git commit or tag object SHA")
    return value


def resolve(tag, target, mode, confirmation, dispatch_sha, api):
    version = calver(tag)
    if target not in {"pypi", "dockerhub"}:
        raise ValueError("Select pypi or dockerhub")
    if mode == "release-tag":
        if confirmation:
            raise ValueError("Leave the correction confirmation empty for release-tag builds")
    elif mode != "fixed-main" or confirmation != f"fixed-main {target} {tag}":
        raise ValueError("For fixed-main, enter exactly: fixed-main <target> <release tag>")

    release = api(f"/releases/tags/{tag}")
    if release.get("tag_name") != tag or release.get("draft") is not False or not release.get("published_at"):
        raise ValueError("Expected a published, non-draft GitHub release for the exact tag")

    ref = api(f"/git/ref/tags/{tag}")
    if ref.get("ref") != f"refs/tags/{tag}":
        raise ValueError("GitHub did not return the exact tag ref")
    obj = ref["object"]
    for _ in range(8):
        if obj["type"] != "tag":
            break
        tag_sha = sha(obj["sha"])
        annotated = api(f"/git/tags/{tag_sha}")
        if annotated["sha"] != tag_sha:
            raise ValueError("Annotated tag SHA mismatch")
        obj = annotated["object"]
    if obj["type"] != "commit":
        raise ValueError("Release tag does not resolve to a commit")
    tag_commit = sha(obj["sha"])
    source = sha(dispatch_sha) if mode == "fixed-main" else tag_commit
    for commit in {tag_commit, source}:
        if api(f"/git/commits/{commit}")["sha"] != commit:
            raise ValueError("GitHub commit SHA mismatch")
    return version, source, tag_commit


def prepare():
    env = os.environ
    if env["GITHUB_EVENT_NAME"] != "workflow_dispatch" or env["GITHUB_REF"] != "refs/heads/main":
        raise ValueError("Manual publishing is only allowed from main")
    tag, target, mode = (env[key] for key in ("RELEASE_TAG", "TARGET", "SOURCE_MODE"))

    def api(path):
        return json_ok(
            f'{env["GITHUB_API_URL"]}/repos/{env["GITHUB_REPOSITORY"]}{path}',
            {"Authorization": f'Bearer {env["GH_TOKEN"]}', "Accept": "application/vnd.github+json"},
        )

    version, source, tag_commit = resolve(tag, target, mode, env["CONFIRMATION"], env["GITHUB_SHA"], api)
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.write(f"tag={tag}\nversion={version}\nsource={source}\n")
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(
            f"### Manual publish: {target}\n\n"
            f"- Release: [{tag}]({env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/releases/tag/{tag})\n"
            f"- Tag commit: `{tag_commit}`\n"
            f"- Build source ({mode}): `{source}`\n"
            f"- Dispatch commit: `{env['GITHUB_SHA']}`\n"
        )


def require_docker_tag_absent(image, tag):
    calver(tag)
    token = json_ok(f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{quote(image)}:pull")[
        "token"
    ]
    if not isinstance(token, str) or not token:
        raise ValueError("Docker Hub did not issue a pull token")
    status, body = get(
        f"https://registry-1.docker.io/v2/{image}/manifests/{tag}",
        {
            "Authorization": f"Bearer {token}",
            "Accept": ", ".join(
                (
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                    "application/vnd.docker.distribution.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v1+prettyjws",
                )
            ),
        },
    )
    if status != 404 or {error["code"] for error in json.loads(body)["errors"]} != {"MANIFEST_UNKNOWN"}:
        raise ValueError(f"Docker Hub tag must be absent; got HTTP {status}")


def package_version(tag, version):
    if not version:
        # Keep the existing conversion for normal releases; manual tags are validated before checkout.
        from packaging.version import Version

        version = str(Version(re.sub(r"-(\d+)$", r".post\1", tag.strip().removeprefix("v"))))
    return version


def stamp_version(version):
    path = Path("pyproject.toml")
    updated, count = re.subn(r'(?m)^version\s*=\s*"[^"]*"$', f'version = "{version}"', path.read_text(), count=1)
    if count != 1 or tomllib.loads(updated)["project"]["version"] != version:
        raise ValueError("Could not stamp the package version")
    path.write_text(updated)


def verify_dist(dist, version):
    stem = f"vauxr-{version}"
    sdist, wheel = f"{stem}.tar.gz", f"{stem}-py3-none-any.whl"
    if {path.name for path in dist.iterdir()} != {sdist, wheel}:
        raise ValueError("Expected exactly one sdist and one wheel for the requested version")

    portal = Path("web-client/dist")
    files = {path.relative_to(portal).as_posix(): path for path in portal.rglob("*") if path.is_file()}
    if "index.html" not in files or not any(name.startswith("assets/") for name in files):
        raise ValueError("Web build is missing its index or assets")

    def verify(read, metadata_path, prefix):
        metadata = message_from_bytes(read(metadata_path))
        if metadata["Name"] != "vauxr" or metadata["Version"] != version:
            raise ValueError(f"Wrong package metadata in {metadata_path}")
        for name, path in files.items():
            if read(prefix + name) != path.read_bytes():
                raise ValueError(f"Bundled file differs from the web build: {name}")

    with tarfile.open(dist / sdist) as archive:
        verify(lambda name: archive.extractfile(name).read(), f"{stem}/PKG-INFO", f"{stem}/web-client/dist/")
    with zipfile.ZipFile(dist / wheel) as archive:
        verify(archive.read, f"{stem}.dist-info/METADATA", "vauxr/_web_dist/")
    print(f"Verified {sdist} and {wheel}, including {len(files)} portal files in each")


if __name__ == "__main__":
    match sys.argv[1:]:
        case ["prepare"]:
            prepare()
        case ["docker-absent", tag]:
            require_docker_tag_absent("vauxr/vauxr", tag)
        case ["stamp"]:
            stamp_version(package_version(os.environ["RELEASE_TAG"], os.environ["PYPI_VERSION"]))
        case ["verify-dist", directory]:
            verify_dist(Path(directory), package_version(os.environ["RELEASE_TAG"], os.environ["PYPI_VERSION"]))
        case _:
            raise SystemExit("Expected prepare, docker-absent, stamp, or verify-dist")
