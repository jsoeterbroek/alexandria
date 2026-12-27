"""Build a KiwixRAG vector index for a ZIM on this workstation.

The Ktemata device only *queries* indexes. A full build (the 615 MB post-disaster
ZIM is ~49k chunks) halts the Pi 5 under sustained load, so the work happens here
and only the finished Chroma directory travels to the device.

The toolchain is kept out of Alexandria's own environment: a pinned KiwixRAG
checkout with its own virtualenv lives under the cache directory, and the
headless indexer shipped next to this module (`zimrag_index.py`) runs inside it.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from fnmatch import fnmatch
from pathlib import Path

KIWIXRAG_URL = "https://github.com/brunuff/KiwixRAG"
KIWIXRAG_COMMIT = "5345f26ef57a422f3a9d62f9a97386a3a89b1689"
CHROMADB_VERSION = "1.5.9"  # the version the device runs; the index format must match
DEVICE_ZIM_DIR = "/srv/kiwix/zim"
DEVICE_USER = "ktemata"
DEVICE_GROUP = "kiwix"
CONSTRAINTS = """chromadb<2
sentence-transformers<7
tiktoken<1
"""
SKIP_FILE = Path(__file__).resolve().parents[2] / "input" / "rag-skip.txt"


class RagError(RuntimeError):
    """The index could not be built."""


def skipped(zim: Path) -> bool:
    """True when the ZIM is listed in input/rag-skip.txt (globs allowed)."""
    try:
        lines = SKIP_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    patterns = [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]
    return any(fnmatch(zim.name, pattern) for pattern in patterns)


def index_dir_name(zim: Path, zim_dir: str = DEVICE_ZIM_DIR) -> str:
    """Index directory the device derives from its own ZIM path."""
    digest = hashlib.md5(f"{zim_dir}/{zim.name}".encode()).hexdigest()[:8]
    return f"{zim.stem}_{digest}_rag_index"


def build(
    zim: Path,
    cache: Path,
    *,
    match: tuple[str, ...] = (),
    match_text: tuple[str, ...] = (),
    limit: int = 0,
    log=print,
) -> Path:
    """Build the index for one ZIM and return the finished index directory."""
    zim = zim.resolve()
    cache = cache.expanduser().resolve()
    if not zim.is_file():
        raise RagError(f"no such ZIM: {zim}")
    if limit < 0:
        raise RagError("--rag-limit must be zero (all) or positive")
    for tool in ("git", "zimdump"):
        if not shutil.which(tool):
            raise RagError(f"missing {tool} (zim-tools, git)")

    root = ensure_toolchain(cache, log=log)
    python = root / "venv/bin/python"
    payload = Path(__file__).with_name("zimrag_index.py")
    script = payload.read_bytes()
    target = root / "zimrag_index.py"
    # Rewriting the script under a running indexer would swap the file it reads.
    if not target.is_file() or target.read_bytes() != script:
        target.write_bytes(script)

    command = [str(python), str(root / "zimrag_index.py"), "--zim", str(zim), "--rebuild"]
    if limit:
        command += ["--limit", str(limit)]
    for pattern in match:
        command += ["--match", pattern]
    for pattern in match_text:
        command += ["--match-text", pattern]
    log(f"indexing {zim.name} (first run downloads and embeds; this can take a while)")
    env = {**os.environ, "HF_HOME": str(root / ".cache/huggingface")}
    result = subprocess.run(command, env=env, cwd=root, check=False)
    if result.returncode != 0:
        raise RagError(f"KiwixRAG indexer exited {result.returncode}")

    built = newest_index_dir(zim)
    if built is None:
        raise RagError(f"no index directory appeared next to {zim}")
    return built


def newest_index_dir(zim: Path) -> Path | None:
    candidates = [
        path for path in zim.parent.glob("*_rag_index") if path.is_dir() and (path / "metadata.json").is_file()
    ]
    return max(candidates, key=lambda path: path.stat().st_mtime) if candidates else None


def _git_head(root: Path) -> str:
    """Current commit of the KiwixRAG checkout, or an empty string."""
    result = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip()


def ensure_toolchain(cache: Path, *, log=print) -> Path:
    """Create or refresh the KiwixRAG checkout and its virtualenv; return its root."""
    root = cache / "kiwixrag"
    if not (root / ".git").is_dir():
        log(f"cloning KiwixRAG into {root}")
        root.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "clone", "--quiet", KIWIXRAG_URL, str(root)])
    # Concurrent builds share this checkout; touching it only when HEAD moved
    # keeps parallel indexers out of git's ref locks.
    if _git_head(root) != KIWIXRAG_COMMIT:
        _run(["git", "-C", str(root), "checkout", "--quiet", KIWIXRAG_COMMIT])

    venv = root / "venv"
    if not (venv / "bin/python").is_file():
        _run([sys.executable, "-m", "venv", str(venv)])

    # The marker lives inside the venv: a recreated virtualenv must be refilled,
    # which a marker in the checkout root would miss (empty venv, stale marker).
    marker = venv / ".rag-requirements"
    wanted = f"{KIWIXRAG_COMMIT}\n{CHROMADB_VERSION}\n{CONSTRAINTS}"
    if not marker.is_file() or marker.read_text() != wanted:
        pip = str(venv / "bin/pip")
        _run([pip, "install", "--quiet", "--upgrade", "pip"])
        if sys.platform.startswith("linux"):
            # The PyPI wheel for torch pulls CUDA; embeddings run on the CPU.
            _run(
                [
                    pip,
                    "install",
                    "--quiet",
                    "torch",
                    "--index-url",
                    "https://download.pytorch.org/whl/cpu",
                    "--extra-index-url",
                    "https://pypi.org/simple",
                ]
            )
        constraints = root / "ktemata-constraints.txt"
        constraints.write_text(CONSTRAINTS)
        _run(
            [
                pip,
                "install",
                "--quiet",
                "-r",
                str(root / "requirements.txt"),
                "-c",
                str(constraints),
                f"chromadb=={CHROMADB_VERSION}",
                "pypdf>=6",
            ]
        )
        marker.write_text(wanted)
    return root


def _run(command: list[str]) -> None:
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        raise RagError(f"command failed ({result.returncode}): {' '.join(command)}")


def install(built: Path, zim: Path, host: str, zim_dir: str = DEVICE_ZIM_DIR, log=print) -> str:
    """Copy a built index to the device under the directory name it derives from its own ZIM path."""
    target = index_dir_name(zim, zim_dir)
    remote = f"{zim_dir}/{target}"
    _run(["rsync", "-a", "--delete", f"{built}/", f"{host}:{remote}/"])
    _run(["ssh", host, f"sudo chown -R {DEVICE_USER}:{DEVICE_GROUP} {remote}"])
    log(f"installed {remote}")
    return remote


def install_hint(built: Path, zim: Path, zim_dir: str = DEVICE_ZIM_DIR) -> list[str]:
    """Commands that copy a built index to the device and verify it."""
    target = index_dir_name(zim, zim_dir)
    return [
        f'rsync -a "{built}/" ktemata@ktemata-wifi:{zim_dir}/{target}/',
        f"ssh ktemata@ktemata-wifi 'sudo chown -R ktemata:kiwix {zim_dir}/{target}'",
        f"ssh ktemata@ktemata-wifi 'ktemata-ai zim-index --zim {zim_dir}/{zim.name}'",
    ]
