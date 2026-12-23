"""The installed box must actually answer.

The gap this closes: `librarybox-app.service` ran `uvicorn app:app`, whose
`application.state.worker` is None, so every question returned
503 "worker not configured". Nothing caught it because every other test builds
the app in-process with a worker injected — the one configuration that is
never exercised is the one the box actually ships.

So this file runs **the literal ExecStart command line out of the installer**
against a real port and asks a real question. If someone edits that unit and
breaks the entrypoint again, this fails.
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

INSTALLER = ROOT / "librarybox-install.sh"


# --- parse the unit out of the installer, so the test tracks the real file ---

def _app_unit_block() -> str:
    """The heredoc body only — start after the `<<EOF` opener line, or the
    first 'EOF' found is the opener itself and the block comes back empty."""
    src = INSTALLER.read_text(encoding="utf-8")
    start = src.index("cat > /etc/systemd/system/librarybox-app.service")
    body = src.index("\n", start) + 1
    return src[body:src.index("\nEOF", body)]


def unit_execstart() -> str:
    m = re.search(r"^ExecStart=(.+)$", _app_unit_block(), re.M)
    assert m, "librarybox-app.service has no ExecStart"
    return m.group(1).strip()


def unit_asgi_target() -> str:
    """The `module:attr` the unit actually hands uvicorn.

    Derived, never hardcoded: the live test below must exercise whatever the
    shipped unit says, or reverting the unit to `app:app` would leave this file
    green while the box cannot answer — the exact failure it exists to catch.
    """
    parts = unit_execstart().split()
    i = next(n for n, tok in enumerate(parts) if tok.endswith("uvicorn"))
    return parts[i + 1]


def unit_environment() -> dict:
    out = {}
    for line in re.findall(r"^Environment=(.+)$", _app_unit_block(), re.M):
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip()
    return out


def _called_in_phase(src: str, phase_fn: str, helper: str) -> bool:
    """Is `helper` invoked inside `phase_fn`'s body?

    Checking only that a helper is *defined* passes even when the call site is
    deleted — a dead helper leaves exactly the gap it was written to close.
    """
    start = src.index(f"{phase_fn}() {{")
    end = src.index("\n}", start)
    body = src[start:end]
    return re.search(rf"^\s*{re.escape(helper)}\b", body, re.M) is not None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(url: str, timeout: float = 45.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return True
        except (urllib.error.HTTPError,):
            return True                     # answering, even if 4xx
        except (urllib.error.URLError, OSError):
            time.sleep(0.25)
    return False


def _write_profile(tmp_path, tier: str, board_revision: str = "") -> Path:
    """A recorded deployment profile for the served app to verify against."""
    import json as _json

    p = tmp_path / "deployment-profile.json"
    p.write_text(_json.dumps({
        "tier": tier, "adjusted_bytes": 8 * 1024 ** 3, "raw_bytes": 8 * 1024 ** 3,
        "board_revision": board_revision, "architecture": "test",
        "detected_at": 0.0, "schema_version": 1,
    }), encoding="utf-8")
    return p


@pytest.fixture
def served(tmp_path, request):
    """Start the app the way the unit does, on a temp DB + policies."""
    target = getattr(request, "param", None) or unit_asgi_target()
    pol = tmp_path / "policies.yaml"
    pol.write_text((ROOT / "policies.yaml").read_text(encoding="utf-8"), encoding="utf-8")

    env = dict(os.environ)
    env.update({
        "LIBRARYBOX_POLICIES": str(pol),
        "LIBRARYBOX_JOBS_DB": str(tmp_path / "jobs.db"),
        "PYTHONPATH": str(ROOT),
        # A stand-in embedder is only servable on an explicitly degraded node —
        # serve.py refuses the combination otherwise, on purpose (rebuilding
        # the index with `hash` would put e5-calibrated floors in charge of a
        # different embedding space). general.info is parametric_ok, so it is
        # still answerable here; the ground-or-refuse refusal is tested below.
        "LIBRARYBOX_EMBEDDER": "hash",
        "LIBRARYBOX_PORTAL_ONLY": "1",
        # I14: serve:app refuses to start without a recorded deployment
        # profile, and this machine may not be Linux, so it also cannot
        # measure. Both are deliberate; supply the profile and the dev-only
        # assumption explicitly rather than letting the service guess.
        "LIBRARYBOX_PROFILE": str(_write_profile(tmp_path, "tier-8g")),
        "LIBRARYBOX_ASSUME_TIER": "tier-8g",
    })
    # _free_port() closes the socket before uvicorn binds it, so another
    # process can take it in between. Retry on a fresh port rather than
    # leaving a flaky test in a safety suite.
    proc = base = None
    last = ""
    for _ in range(3):
        port = _free_port()
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", target,
             "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        base = f"http://127.0.0.1:{port}"
        if _wait_http(base + "/api/health"):
            break
        proc.terminate()
        try:
            last = proc.communicate(timeout=10)[0] or ""
        except subprocess.TimeoutExpired:
            proc.kill()
            last = ""
        proc = None
    if proc is None:
        pytest.fail("server never came up after 3 attempts:\n" + last)
    try:
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _client():
    cj = http.cookiejar.CookieJar()
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))


def _post(opener, url, body):
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(),
        headers={"content-type": "application/json"}, method="POST",
    )
    try:
        with opener.open(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw or b"{}")
        except json.JSONDecodeError:
            return e.code, {"raw": raw[:200].decode(errors="replace")}


pytestmark = pytest.mark.skipif(
    shutil.which(sys.executable) is None, reason="no interpreter to spawn",
)


# --- the contract ----------------------------------------------------------

def test_installer_unit_serves_the_worker_wired_entrypoint():
    """The unit must not go back to `app:app`, which cannot answer."""
    exec_start = unit_execstart()
    assert "uvicorn" in exec_start
    assert "serve:app" in exec_start, (
        f"librarybox-app.service runs {exec_start!r}; app:app has no worker "
        "and returns 503 on every question. Use serve:app."
    )
    assert "--host 127.0.0.1" in exec_start and "--port 8000" in exec_start


def test_the_units_literal_command_line_can_answer(served):
    """End to end, through the exact entrypoint the box ships."""
    opener = _client()
    status, _ = _post(opener, served + "/api/auth/enroll",
                      {"username": "tester", "password": "correct-horse"})
    assert status == 200, "enrollment failed"

    status, body = _post(opener, served + "/api/intake", {
        "domain": "general", "subintent": "info",
        "fields": {"question": "what is a solar panel"},
    })
    assert status == 202, f"the shipped entrypoint cannot accept a question: {body}"
    assert body.get("job_id") and body.get("state") == "queued"


@pytest.mark.parametrize("served", ["app:app"], indirect=True)
def test_app_app_still_refuses_and_says_why(served):
    """The old entrypoint keeps its (correct) no-worker behavior, but the 503
    now names the fix instead of leaving an operator guessing."""
    opener = _client()
    _post(opener, served + "/api/auth/enroll",
          {"username": "tester", "password": "correct-horse"})
    status, body = _post(opener, served + "/api/intake", {
        "domain": "general", "subintent": "info", "fields": {"question": "q"},
    })
    assert status == 503
    assert "serve:app" in body.get("detail", ""), \
        "the 503 must name the entrypoint that works"


def test_portal_only_node_refuses_ground_or_refuse_domains(served):
    """The degraded node is explicit about what it will not do."""
    opener = _client()
    _post(opener, served + "/api/auth/enroll",
          {"username": "tester", "password": "correct-horse"})
    status, body = _post(opener, served + "/api/intake", {
        "domain": "medical", "subintent": "triage",
        "fields": {"symptom": "fever"}, "consent_egress": True,
    })
    assert status == 503, "a stand-in embedding space must not answer medical"
    detail = body.get("detail", "")
    assert "portal-only" in detail and "health worker" in detail

    forms = json.loads(urllib.request.urlopen(served + "/api/forms", timeout=15).read())
    assert forms["portal_only"] is True
    med = next(f for f in forms["forms"] if f["key"] == "medical.triage")
    assert med["unavailable"] is True and med["unavailable_reason"]
    info = next(f for f in forms["forms"] if f["key"] == "general.info")
    assert info["unavailable"] is False, "parametric domains stay available"


def test_portal_only_box_labels_the_answers_it_does_give(tmp_path, monkeypatch):
    """Refusing the unsafe domains is half of it. The domains a degraded box
    still answers must not look identical to a healthy box's answers.

    Asserted at the HTTP layer the portal actually reads, with a mock model:
    a real degraded box still needs Ollama to produce any answer at all, and
    that is a gated dependency here.
    """
    from fastapi.testclient import TestClient

    from app import create_app
    from dispatcher import JobStore
    from librarybox.config import Config
    from policy import Policies
    from worker import Chunk, Intake, Worker

    monkeypatch.setenv("LIBRARYBOX_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("LIBRARYBOX_PORTAL_ONLY", "1")

    class _R:
        def search(self, q, corpus, top_k=6):
            return [Chunk("passage", "h.zim", "T", "S", "/kiwix/hesperian/A/T")]

    class _M:
        def generate(self, messages, max_tokens):
            return "A solar panel converts sunlight [1]."

    store = JobStore(str(tmp_path / "jobs.db"))
    pol = Policies.load()
    worker = Worker(store, pol, _R(), _M(), degraded_retrieval=True)
    with TestClient(create_app(Config.load(), worker=worker, start_loop=False)) as c:
        c.post("/api/auth/enroll", json={"username": "tester", "password": "correct-horse"})
        user_id = c.get("/api/me").json()["user_id"]
        jid = worker.process(Intake(user_id, "general", "info",
                                    {"question": "what is a solar panel"}))
        item = c.get(f"/api/inbox/{jid}").json()

    assert "Limited search on this device" in (item["answer_local"] or "")
    assert item["render"]["local"]["retrieval_quality"] == "standin"
    # The caveat qualifies coverage; the sources it does cite are still real.
    assert item["sources"], "a degraded box still says where to read"


def test_standin_embedder_without_portal_only_refuses_to_start(tmp_path):
    """Closing the tempting workaround: rebuilding the index with `hash` must
    not quietly become the fix for a missing sentence-transformers."""
    pol = tmp_path / "policies.yaml"
    pol.write_text((ROOT / "policies.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    env = dict(os.environ)
    env.update({
        "LIBRARYBOX_POLICIES": str(pol),
        "LIBRARYBOX_JOBS_DB": str(tmp_path / "jobs.db"),
        "PYTHONPATH": str(ROOT),
        "LIBRARYBOX_EMBEDDER": "hash",
    })
    env.pop("LIBRARYBOX_PORTAL_ONLY", None)
    proc = subprocess.run([sys.executable, "-c", "import serve"],
                          cwd=str(ROOT), env=env, capture_output=True,
                          text=True, timeout=120)
    assert proc.returncode != 0
    out = proc.stdout + proc.stderr
    assert "score floors" in out, "must say WHY, not just refuse"
    assert "LIBRARYBOX_PORTAL_ONLY=1" in out, "must name the supported way out"


def test_embedder_problems_stop_the_service_at_boot_not_per_query(tmp_path):
    """Gap 4's mechanism: the retriever is built during startup, so an embedder
    that cannot be loaded (or does not match the collection, see
    test_calibration_floors::test_retriever_refuses_embedder_mismatch) fails the
    unit instead of failing every question later with a 500."""
    pol = tmp_path / "policies.yaml"
    pol.write_text((ROOT / "policies.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    env = dict(os.environ)
    env.update({
        "LIBRARYBOX_POLICIES": str(pol),
        "LIBRARYBOX_JOBS_DB": str(tmp_path / "jobs.db"),
        "PYTHONPATH": str(ROOT),
        "LIBRARYBOX_EMBEDDER": "nonsense-embedder",
    })
    proc = subprocess.run(
        [sys.executable, "-c", "import serve"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode != 0, "a bad embedder must stop startup"
    assert "nonsense-embedder" in (proc.stderr + proc.stdout)


def test_installer_installs_qdrant_and_never_pulls_latest():
    """Gap 2: the unit hard-codes /usr/local/bin/qdrant, so the install cannot
    be a TODO — but it also must not silently track a moving version."""
    src = INSTALLER.read_text(encoding="utf-8")
    assert "install_qdrant()" in src, "helper must exist"
    assert _called_in_phase(src, "phase_packages", "install_qdrant"), \
        "defined but never called is the same dead unit as before"
    assert "install -m 0755" in src and "/usr/local/bin/qdrant" in src
    assert 'QDRANT_VER="${QDRANT_VER:-}"' in src, "no default version — pin it explicitly"
    assert "qdrant-bin" in src, "must support an offline staged tarball"
    assert "sha256sum -c" in src, "checksum path must exist"
    # The old behavior — warn and move on — would leave a dead unit.
    assert "TODO: set QDRANT_VER" not in src


def test_installer_builds_the_kiwix_library_and_gates_the_unit_on_it():
    """Gap 3: nothing created library.xml, yet kiwix.service requires it."""
    src = INSTALLER.read_text(encoding="utf-8")
    assert "build_kiwix_library()" in src, "helper must exist"
    assert _called_in_phase(src, "phase_services", "build_kiwix_library"), \
        "a helper that is defined but never called leaves library.xml missing"
    assert "kiwix-manage" in src
    assert 'if [[ -s "${ZIM_DIR}/library.xml" ]]; then' in src, \
        "kiwix must only be enabled once a library exists"
    assert "source links (I12b) cannot resolve" in src, \
        "the warning must say what breaks, not just that a file is missing"


def test_installer_handles_the_e5_serving_dependency():
    """Gap 4's other half: serving an e5 index needs sentence-transformers,
    which requirements.txt deliberately excludes."""
    src = INSTALLER.read_text(encoding="utf-8")
    assert 'LIBRARYBOX_EMBEDDER="${LIBRARYBOX_EMBEDDER:-e5}"' in src
    assert "requirements-index.txt" in src
    assert "pulls torch" in src, "say why it is heavy before installing it on a Pi"


def test_jobs_db_lives_outside_the_app_dir():
    """Redeploying the app payload must not delete every account and inbox."""
    src = INSTALLER.read_text(encoding="utf-8")
    assert 'JOBS_DB="${JOBS_DB:-/var/lib/librarybox/librarybox_jobs.db}"' in src
    assert "$(dirname \"$JOBS_DB\")" in src, "the directory must be created"
    env = unit_environment()
    assert "${JOBS_DB}" in env.get("LIBRARYBOX_JOBS_DB", "")


def test_unit_sets_the_environment_the_box_needs():
    """Gaps 4 and 5: without these the box either mismatches its embedder or
    validates I1 against the fixture instead of the real index."""
    env = unit_environment()
    assert env.get("LIBRARYBOX_REQUIRE_LIVE_TAGS") == "1", (
        "I1 would fall back to fixture tags, so a drifted index boots clean "
        "and silently refuses every medical query"
    )
    assert "LIBRARYBOX_EMBEDDER" in env, (
        "the serving embedder must be pinned or an e5-built collection raises "
        "EmbedderMismatchError on every query"
    )
    assert env.get("LIBRARYBOX_WORKER") == "1", "the drain loop must run"
    assert "QDRANT_URL" in env and "INFERENCE_ENDPOINT" in env


def test_installer_is_executable_in_the_repo():
    """It arrived mode 644 on the first real Pi run, and `sudo ./installer`
    then fails with `command not found` — which reads as a missing file, not a
    missing permission bit. Copies inherit the repo's mode, so fix it here."""
    import os
    assert os.access(INSTALLER, os.X_OK), (
        f"{INSTALLER.name} is not executable; `chmod +x` it in the repo or "
        "every copy of it starts broken"
    )


def test_qdrant_arch_triples_match_published_release_assets():
    """Verified against the qdrant v1.19.0 release listing on 2026-08-15:
    aarch64 Linux publishes ONLY a musl tarball. The installer previously asked
    for `aarch64-unknown-linux-gnu`, which does not exist and 404s — on the
    project's primary platform."""
    src = INSTALLER.read_text(encoding="utf-8")
    # Scope to the arch `case` itself: the surrounding comment names the wrong
    # triple precisely to explain why it is wrong.
    start = src.index('case "$ARCH" in')
    case_block = src[start:src.index("esac", start)]
    assert "aarch64-unknown-linux-musl" in case_block
    assert "aarch64-unknown-linux-gnu" not in case_block, "that asset is not published"
    assert "x86_64-unknown-linux-gnu" in case_block, "x86_64 does publish gnu"


def test_a_failed_qdrant_install_does_not_skip_the_rest_of_the_phase():
    """`set -e` used to abort phase_packages at the Qdrant step, silently
    skipping the Ollama install and leaving a half-done phase."""
    src = INSTALLER.read_text(encoding="utf-8")
    start = src.index("phase_packages() {")
    body = src[start:src.index("\n}", start)]
    assert "install_qdrant \"$qarch\" || qdrant_failed=1" in body, \
        "the failure must be captured, not allowed to abort the phase"
    # …and the Ollama install must still be reachable after it.
    assert body.index("qdrant_failed=1") < body.index("ollama.com/install.sh")
    assert "return 1" in body, "the phase must still fail loudly at the end"
