"""Git transport and file discovery. Only metadata leaves this module."""
import base64
import os
import re
import shutil
import signal
import subprocess
import time
from functools import lru_cache
from pathlib import Path
from threading import Thread

from pygments.lexers import get_lexer_for_filename
from pygments.util import ClassNotFound


class GitError(Exception):
    """Public-safe failure, without commands, Git output, URLs, or credentials."""


def git(*args, cwd, token=None, check=True, progress=None):
    # No inherited Git trace flags, helpers, URL rewrites, global filters or hooks.
    env = {
        "PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https:file",
        "GIT_LFS_SKIP_SMUDGE": "1", "GIT_ATTR_NOSYSTEM": "1",
    }
    if token:
        header = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env.update(GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="http.https://github.com/.extraHeader",
                   GIT_CONFIG_VALUE_0="Authorization: Basic " + header)
    command = ["git", "-c", f"core.hooksPath={os.devnull}", "-c", "init.templateDir=",
               "-c", "credential.helper=", "-c", "http.followRedirects=false",
               "-c", "fetch.recurseSubmodules=false", "-c", "gc.auto=0", *args]
    try:
        if progress:
            result = transfer(command, cwd, env, progress)
        else:
            result = subprocess.run(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=900)
    except (OSError, subprocess.TimeoutExpired):
        raise GitError("Git could not finish the operation.") from None
    if check and result.returncode:
        raise GitError("Git could not access or update this repository.")
    return result


def transfer(command, cwd, env, progress):
    # Git writes CR-delimited progress to stderr. Accept only its local
    # receiving-objects percentage and discard raw diagnostics and remote text.
    def read_progress(stream):
        pending = b""
        last_update = 0
        last_percent = None
        while chunk := stream.read1(4096):
            lines = re.split(rb"[\r\n]", pending + chunk)
            pending = lines.pop()[-256:]
            for line in lines:
                match = re.match(rb"^Receiving objects:\s+(\d{1,3})%", line)
                if match:
                    percent = int(match[1])
                    now = time.monotonic()
                    if percent <= 100 and percent != last_percent and (now - last_update >= 0.5 or percent == 100):
                        progress(percent)
                        last_percent, last_update = percent, now

    with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=os.name == "posix") as process:
        reader = Thread(target=read_progress, args=(process.stderr,), daemon=True)
        reader.start()
        try:
            code = process.wait(timeout=900)
        finally:
            if process.poll() is None:
                if os.name == "posix":
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            reader.join()
    return subprocess.CompletedProcess(command, code)


def clone(directory, remote, token, *, progress=None):
    # Publish only a complete object store. A later retry can discard a partial clone.
    staging = directory / "clone.partial"
    if staging.exists():
        shutil.rmtree(staging)
    try:
        git("clone", "--progress", "--bare", "--no-tags", "--single-branch", "--", remote, str(staging),
            cwd=directory, token=token, progress=progress)
        staging.rename(directory / "repository.git")
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def revision(store, remote, branch, token, *, fresh, progress=None):
    ref = "refs/heads/" + branch
    git("check-ref-format", ref, cwd=store)
    if not fresh:
        git("remote", "set-url", "origin", remote, cwd=store)
    if not fresh or git("show-ref", "--verify", "--quiet", ref, cwd=store, check=False).returncode:
        fetched = git("fetch", "--progress", "--no-tags", "origin", "+" + ref + ":" + ref,
                      cwd=store, token=token, check=False, progress=progress)
        if fetched.returncode:
            # An accessible repository with no published heads is a valid empty clone.
            if not git("ls-remote", "--heads", "origin", cwd=store, token=token).stdout:
                return None
            raise GitError("Git could not fetch the default branch.")
    sha = git("rev-parse", "--verify", ref + "^{commit}", cwd=store).stdout.strip().decode("ascii")
    if not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha):
        raise GitError("Git returned an invalid revision.")
    return sha


def checkout(store, target):
    # An unpublished worktree at this path can be left by an interrupted attempt.
    if target.exists():
        remove_checkout(store, target)
    git("worktree", "prune", "--expire", "now", cwd=store)
    git("worktree", "add", "--detach", str(target), target.name, cwd=store)


def remove_checkout(store, target):
    git("worktree", "remove", "--force", str(target), cwd=store, check=False)
    if target.exists():
        shutil.rmtree(target)


@lru_cache(maxsize=2048)
def filename_language(filename):
    try:
        return get_lexer_for_filename(filename).name
    except ClassNotFound:
        return "Unknown"


def language(path, mode, checkout_path):
    name = Path(os.fsdecode(path)).name
    detected = filename_language(name)
    if detected != "Unknown" or mode != b"100755":
        return detected
    # Only inspect the interpreter line of an executable regular blob.
    candidate = checkout_path / os.fsdecode(path)
    if candidate.is_symlink() or not candidate.resolve().is_relative_to(checkout_path) or not candidate.is_file():
        return detected
    with candidate.open("rb") as file:
        first = file.readline(256)
    if first.startswith(b"#!"):
        for interpreter, name in [(b"python", "Python"), (b"node", "JavaScript"), (b"ruby", "Ruby"),
                                  (b"perl", "Perl"), (b"sh", "Shell")]:
            if interpreter in first:
                return name
    return detected


def inventory(store, sha, checkout_path):
    # NUL framing preserves whitespace, tabs and newlines in tracked names. Sizes
    # and IDs come from Git blobs, regardless of platform checkout conversions.
    output = git("ls-tree", "-r", "-l", "-z", "--full-tree", sha, cwd=store).stdout
    files = []
    for record in output.split(b"\0"):
        if not record:
            continue
        header, raw_path = record.split(b"\t", 1)
        mode, obj_type, oid, size = header.split()
        try:
            path = raw_path.decode("utf-8")
        except UnicodeDecodeError:
            path = raw_path  # SQLite BLOB preserves non-UTF-8 names losslessly.
        if obj_type == b"commit":
            files.append((path, "submodule", None, None, None, oid.decode()))
        else:
            symlink = mode == b"120000"
            detected = None if symlink else language(raw_path, mode, checkout_path)
            files.append((path, "symlink" if symlink else "file", detected, int(size), oid.decode(), None))
    return files
