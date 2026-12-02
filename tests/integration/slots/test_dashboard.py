"""Read-only dashboard: path escape, structured pending, and answer rejection."""
import json
import os
import threading
import urllib.error
import urllib.request
from urllib.parse import quote

import pytest
from chef.dashboard import server as dashboard
from chef.slots import commands as slots

from tests.integration.mission.test_question_record import publish


def directory_alias(link, target):
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


class World:
    def __init__(self, tmp_path):
        self.main = tmp_path / "main"
        self.slot_root = tmp_path / "slot_root"
        adapter_dir = self.main / ".claude" / "orchestrator"
        adapter_dir.mkdir(parents=True)
        adapter = {"schema": 1, "project": "FAKE", "paths": {"vcsRoot": ".", "stateDir": "_My/missions"},
                   "slots": {"enabled": True, "names": ["slot1", "slot2"], "client": "fake_{name}", "prepare": []}}
        (adapter_dir / "adapter.json").write_text(json.dumps(adapter), encoding="utf-8")
        (adapter_dir / "local.json").write_text(
            json.dumps({"slots": {"root": str(self.slot_root).replace("\\", "/")}}), encoding="utf-8")
        self.outside = tmp_path / "outside"
        self.outside.mkdir()
        (self.outside / "secret.md").write_text("비밀", encoding="utf-8")

    @property
    def config(self):
        located = slots.locate(str(self.main))
        return slots.Config(located, slots.read_adapter(located.adapter_path))

    def mission(self, slot, mission_id, files=None):
        base = self.main if slot == "main" else self.slot_root / slot
        folder = base / "_My" / "missions" / mission_id
        folder.mkdir(parents=True)
        (folder / "mission.md").write_text(
            f"# 미션 {mission_id}\n\n상태: 진행\n현재 단계: impl\n확인 A: 승인\n\n## 목표\n\n목표\n", encoding="utf-8")
        for name, text in (files or {}).items():
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return folder

    def get(self, target):
        status, _, body = dashboard.route(self.config, target)
        return status, body.decode("utf-8", errors="replace")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HAN_ADAPTERS_DIR", str(tmp_path / "no-registry"))
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    return World(tmp_path)


def test_view_refuses_paths_outside_allowed_roots(world):
    inside = world.mission("slot1", "run-1")
    assert world.get("/view?path=" + quote(str(inside / "mission.md"), safe=""))[0] == 200
    assert world.get("/view?path=" + quote(str(world.outside / "secret.md"), safe=""))[0] == 403
    assert world.get("/view?path=" + quote("relative/mission.md", safe=""))[0] == 403


def test_broken_files_do_not_break_the_overview(world):
    folder = world.mission("slot1", "broken-1")
    (folder / "units.tsv").write_text("엉터리 헤더\nM1\t하나\n", encoding="utf-8")
    status, text = world.get("/")
    assert status == 200 and "읽기 실패" in text and "broken-1" in text


def test_loopback_serves_reads_and_rejects_answer_posts(world):
    world.mission("slot1", "run-1")
    server = dashboard.Server(world.config, 0)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        host, port = server.server_address
        assert host == "127.0.0.1"
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            assert response.status == 200
        with pytest.raises(urllib.error.HTTPError) as caught:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/view?path=x", timeout=5)
        assert caught.value.code == 403
        request = urllib.request.Request(f"http://127.0.0.1:{port}/answer", data=b"{}", method="POST")
        with pytest.raises(urllib.error.HTTPError) as posted:
            urllib.request.urlopen(request, timeout=5)
        assert posted.value.code == 501
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_private_alias_is_not_served(world):
    folder = world.mission("slot1", "aliases")
    directory_alias(folder / "ask-escape.md", world.outside)
    status, _ = world.get("/view?path=" + quote(str(folder / "ask-escape.md" / "secret.md"), safe=""))
    assert status == 403
    publish(folder, "ask-1.md", "질문", [("결정", "pending")])
    assert "ask-1.md" in world.get("/")[1]
