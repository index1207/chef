"""chef 설치·어댑터 상태 점검. 전역 config 초기화·누락 보완 외에는 읽기 전용이다.

사용: python doctor.py [--runtime claude|codex|grok|hermes] [--json]
  점검: python 스텁, 레지스트리(HAN_ADAPTERS_DIR), 어댑터+local.json 읽기 문제, guard-cases,
        ACTIVE 끊김 의심(닫기 명령은 제안만), local.json vars.unityExe, 저장소 버전과 설치본 버전,
        ~/.codex/agents 에 등록한 chef 역할 사본이 플러그인과 같은지.
  줄 형식: OK|WARN|FAIL <영역>: <내용>. 종료 코드: FAIL 이 있으면 1, 아니면 0.
"""

import argparse
import contextlib
import glob
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

from chef.locations import PLUGIN_ROOT

HERE = str(PLUGIN_ROOT / "skills/doctor/scripts")
PLUGIN = str(PLUGIN_ROOT)

from chef.cli import check_guard as check_guard
from chef.guards import mission as mission_guard
from chef.guards import subagents as subagent_allow

SHARED_MISSION_STATE = os.path.join(PLUGIN, "skills", "mission", "scripts", "mission_state.py")
MISSION_STATE = {
    "claude": SHARED_MISSION_STATE,
    "codex": os.path.join(PLUGIN, "codex", "skills", "chef-mission", "scripts", "mission_state.py"),
    "grok": SHARED_MISSION_STATE,
    "hermes": SHARED_MISSION_STATE,
}
GROK_NATIVE_ROLES = ("researcher", "dev-small", "dev-medium", "verifier", "code-reviewer", "reviewer-small")


class Report:
    def __init__(self):
        self.rows = []

    def add(self, level, area, text):
        self.rows.append({"level": level, "area": area, "text": text})

    @property
    def failed(self):
        return any(row["level"] == "FAIL" for row in self.rows)


def read_json(path):
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def check_python(report):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        code = check_guard.doctor()
    detail = " ".join(line.strip() for line in buffer.getvalue().splitlines() if line.strip())
    if code == 0:
        report.add("OK", "python", detail)
    elif sys.version_info >= (3, 11):
        report.add("WARN", "python", detail + " — 직접 실행하는 CLI는 현재 Python으로 runtime.py를 통해 시작한다. Hermes 역할 워커·슬롯 실행기는 자식 훅의 Python 경로를 자동 연결한다")
    else:
        report.add("FAIL", "python", detail)


def expand_roots(roots):
    for root in roots:
        if any(ch in root for ch in "*?["):
            yield from sorted(path for path in glob.glob(root) if os.path.isdir(path))
        else:
            yield root


def check_active(report, adapter, root, runtime):
    try:
        state_dir = mission_guard.state_dir_of(root, adapter)
    except mission_guard.GuardOff as e:
        report.add("FAIL", "active", f"{root}: {e}")
        return
    active = mission_guard.read_active(state_dir)
    if active.corrupt:
        report.add("WARN", "active", f"{root}: ACTIVE 손상 ({mission_guard.active_path_of(state_dir)})")
        return
    if not active.id:
        return
    limit = mission_guard.stale_hours_of(adapter)
    state = mission_guard.staleness(state_dir, active, limit) if limit else None
    if state and state.stale:
        argv = [sys.executable, MISSION_STATE[runtime]]
        if runtime in ("grok", "hermes"):
            argv.extend(["--runtime", runtime])
        argv.extend(["--project", str(root), "--mission", active.id, "close-stale"])
        if os.name == "nt":
            command = "& " + " ".join("'" + part.replace("'", "''") + "'" for part in argv)
        else:
            command = shlex.join(argv)
        report.add(
            "WARN",
            "active",
            f"{root}: {active.id} {mission_guard.stale_text(state)}. 닫을지는 사용자가 정함 — 미리보기: {command} "
            "(닫기는 사용자 승인 뒤 --force-close-stale)",
        )
    else:
        report.add("OK", "active", f"{root}: {active.id} 진행 중")


ROLE_POLICY_MODELS = ("definition", "inherit")
ROLE_POLICY_KEYS = ("model", "subagents")
ROLE_POLICY_OVERLAYS = ("claude", "codex", "grok", "hermes")


def role_policy_sources(adapter_path):
    sources = []
    try:
        sources.append(("adapter.json", mission_guard.read_json_file(adapter_path)))
    except (OSError, ValueError):
        return sources
    sources.append(("local.json", mission_guard.read_local(adapter_path, [])))
    return sources


def check_role_policy(report, name, adapter_path):
    for label, source in role_policy_sources(adapter_path):
        if not isinstance(source, dict):
            continue
        entries = role_policy_entries(source)
        for key, policy, present in entries:
            if not present:
                continue
            where = f"{name}: {label} {key}"
            if not isinstance(policy, dict):
                report.add("FAIL", "role-policy", f"{where} 는 객체여야 함")
                continue
            valid = True
            if "model" in policy and policy["model"] not in ROLE_POLICY_MODELS:
                report.add(
                    "FAIL",
                    "role-policy",
                    f"{where}.model 은 {'/'.join(ROLE_POLICY_MODELS)} 중 하나여야 함 ({policy['model']!r})",
                )
                valid = False
            if "subagents" in policy and not isinstance(policy["subagents"], bool):
                report.add(
                    "FAIL",
                    "role-policy",
                    f"{where}.subagents 는 true/false 여야 함 ({policy['subagents']!r})",
                )
                valid = False
            for unknown in sorted(k for k in policy if k not in ROLE_POLICY_KEYS):
                report.add("WARN", "role-policy", f"{where}: 알 수 없는 키 {unknown!r} 무시")
                valid = False
            if valid:
                report.add(
                    "OK", "role-policy", f"{where}: {json.dumps(policy, ensure_ascii=False, sort_keys=True)}"
                )


def role_policy_entries(source, prefix=""):
    entries = [(prefix + "rolePolicy", source.get("rolePolicy"), "rolePolicy" in source)]
    for key, names in (("runtimes", ROLE_POLICY_OVERLAYS), ("platforms", ("windows", "macos", "linux"))):
        overlays = source.get(key)
        if not isinstance(overlays, dict):
            continue
        for name in names:
            overlay = overlays.get(name)
            if isinstance(overlay, dict):
                entries.extend(role_policy_entries(overlay, prefix + key + "." + name + "."))
    return entries


def check_agent_allow(report, name, adapter, runtime):
    patterns, problem = subagent_allow.allow_patterns(adapter)
    if problem:
        report.add("WARN", "agent-allow", f"{name}: {problem}")
        return
    if patterns is None:
        return
    blocked = [
        role
        for role in subagent_allow.role_names(adapter, runtime)
        if not subagent_allow.allows(patterns, role)
    ]
    if blocked:
        report.add(
            "WARN",
            "agent-allow",
            f"{name}: agents.allow 가 역할의 실제 파견 이름을 막음: {', '.join(blocked)} (허용 패턴: {', '.join(patterns)})",
        )
    else:
        report.add(
            "OK",
            "agent-allow",
            f"{name}: 역할의 실제 파견 이름이 모두 허용됨 (허용 패턴: {', '.join(patterns)})",
        )


def check_worker_roles(report, name, adapter, roots, runtime):
    """Inspect static definitions for effective routes; no authentication or dispatch."""
    try:
        if runtime in ("claude", "codex", "grok"):
            from chef.health import service as health

            report.add("OK", "worker-roles", f"{name}: static definitions only; login, running host and execution not checked")
            existing = [root for root in expand_roots(roots) if os.path.isdir(root)]
            for root in existing or [os.getcwd()]:
                checked = health.run(root, runtime, adapter=adapter, materialize=False, providers=False)
                for row in checked["checks"]:
                    report.add(row["level"], "worker-roles", f"{name}: {row['text']}")
        elif runtime == "hermes":
            from chef.runtimes.hermes import contracts, workers

            backend = workers.backend_for(adapter)
            settings = adapter.get("workers", {})
            if backend == "hermes":
                if "roleContracts" in settings and not isinstance(settings["roleContracts"], dict):
                    raise ValueError("workers.roleContracts must be an object")
                contracts.ReadSources(settings.get("readOnlySources"))
            if backend == "hermes" and (settings.get("roleContracts") or settings.get("readOnlySources")):
                existing = [root for root in expand_roots(roots) if os.path.isdir(root)]
                if not existing:
                    raise ValueError("Hermes project contracts need an existing workspace for preflight")
                for root in existing:
                    contracts.preflight(settings, root, workers.permitted_roles(adapter, backend))
                    report.add("OK", "worker-roles", f"{name}: Hermes project contracts: {root}; running host not checked")
            else:
                if backend == "codex":
                    workers.extra_arguments(adapter)
                report.add("OK", "worker-roles", f"{name}: Hermes {backend}: native project contracts not selected; execution not checked")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        report.add("FAIL", "worker-roles", f"{name}: {error}")


def check_adapter(report, name, adapter_path, roots, runtime):
    if not os.path.isfile(adapter_path):
        report.add("FAIL", "adapter", f"{name}: adapter.json 없음 ({adapter_path})")
        return
    problems = []
    try:
        adapter = mission_guard.load_adapter(adapter_path, problems, runtime=runtime)
    except (mission_guard.GuardOff, OSError, ValueError) as e:
        report.add("FAIL", "adapter", f"{name}: 읽기 실패 ({e})")
        return
    for problem in sorted(set(problems)):
        report.add("WARN", "adapter", f"{name}: {problem}")
    if not problems:
        report.add("OK", "adapter", f"{name}: {adapter_path}")
    check_role_policy(report, name, adapter_path)
    check_agent_allow(report, name, adapter, runtime)
    check_worker_roles(report, name, adapter, roots, runtime)
    cases = os.path.join(os.path.dirname(adapter_path), "guard-cases.json")
    if os.path.isfile(cases):
        try:
            mismatches, errors, guard_problems = check_guard.evaluate(adapter_path, cases, runtime)
        except (mission_guard.GuardOff, OSError, ValueError) as e:
            report.add("FAIL", "guard-cases", f"{name}: 읽기 실패 ({e})")
        else:
            level = "FAIL" if mismatches or errors else ("WARN" if guard_problems else "OK")
            report.add(
                level,
                "guard-cases",
                f"{name}: mismatches={len(mismatches)} errors={len(errors)} problems={len(guard_problems)}",
            )
    else:
        report.add("WARN", "guard-cases", f"{name}: guard-cases.json 없음 — 가드 규칙 회귀를 못 봄")
    unity = (adapter.get("vars") or {}).get("unityExe")
    if isinstance(unity, str) and unity:
        report.add(
            "OK" if os.path.isfile(unity) else "FAIL",
            "unity",
            f"{name}: vars.unityExe {'있음' if os.path.isfile(unity) else '없음'} ({unity})",
        )
    names = (adapter.get("slots") or {}).get("names") or []
    if len(names) > 3:
        report.add(
            "OK", "slots", f"{name}: slots.names {len(names)}개(새 어댑터 권장 2~3개, 있는 슬롯은 그대로 둠)"
        )
    for root in expand_roots(roots):
        if os.path.isdir(root):
            check_active(report, adapter, root, runtime)


def check_registry(report, runtime):
    project = (os.environ.get("CLAUDE_PROJECT_DIR") if runtime == "claude" else "") or os.getcwd()
    located = None
    try:
        located = mission_guard.find_adapter({"cwd": project, "han_runtime": runtime})
    except mission_guard.AdapterNotFound:
        report.add("OK", "project", "현재 폴더에 선택된 프로젝트 없음 — 프로젝트 준비 상태는 미검사")
    except (mission_guard.GuardOff, OSError, ValueError) as error:
        report.add("FAIL", "adapter", f"현재 프로젝트: {error}")

    if located is not None:
        from chef.infrastructure import configuration
        from chef.infrastructure.errors import UsageError
        from chef.slots.configuration import Config

        try:
            adapter = configuration.read_adapter(located.adapter_path, runtime)
            if adapter.get("slots", {}).get("enabled"):
                Config(located, adapter, runtime)
        except (UsageError, ValueError, OSError) as error:
            report.add("FAIL", "project", str(error))

    def check_current():
        if located is not None:
            check_adapter(report, "현재 프로젝트", located.adapter_path, [located.project], runtime)

    registry = mission_guard.resolve_registry(runtime, project=project)
    if not registry.path:
        check_current()
        report.add("OK", "registry", "외부 레지스트리 미설정 — 선택 기능이며 현재 프로젝트는 공통 탐색 규칙으로 점검")
        return
    if not os.path.isdir(registry.path):
        check_current()
        optional = registry.source == "hermesHome"
        report.add("OK" if optional else "FAIL", "registry",
                   f"{'선택 기본 레지스트리 미생성' if optional else '폴더 없음'}: {registry.path} (출처 {registry.source})")
        return
    try:
        entries = mission_guard.load_registry(registry.path)
    except mission_guard.GuardOff as error:
        check_current()
        report.add("FAIL", "registry", str(error))
        return
    report.add("OK" if entries else "WARN", "registry",
               f"{registry.path} (출처 {registry.source}) 항목 {len(entries)}개")
    current_path = os.path.normcase(os.path.abspath(located.adapter_path)) if located else None
    current_checked = False
    for entry in entries:
        adapter_path = os.path.join(registry.path, entry["adapter"], "adapter.json")
        roots = list(entry["roots"])
        if os.path.normcase(os.path.abspath(adapter_path)) == current_path:
            current_checked = True
            if located.project not in roots:
                roots.insert(0, located.project)
        check_adapter(report, entry["adapter"], adapter_path, roots, runtime)
    if not current_checked:
        check_current()


def repo_versions():
    versions = {}
    for key, path, pick in (
        ("claude", os.path.join(PLUGIN, ".claude-plugin", "plugin.json"), lambda j: j.get("version")),
        ("codex", os.path.join(PLUGIN, ".codex-plugin", "plugin.json"), lambda j: j.get("version")),
        (
            "marketplace",
            os.path.join(PLUGIN, "..", "..", ".claude-plugin", "marketplace.json"),
            lambda j: next((p.get("version") for p in j.get("plugins", []) if p.get("name") == "chef"), None),
        ),
    ):
        try:
            versions[key] = pick(read_json(path))
        except (OSError, ValueError):
            versions[key] = None
    return versions


def installed_versions():
    home = os.path.expanduser("~")
    claude = None
    try:
        info = read_json(os.path.join(home, ".claude", "plugins", "installed_plugins.json"))
        entries = (info.get("plugins") or {}).get("chef@chef")
        entry = entries[0] if isinstance(entries, list) and entries else entries
        claude = (entry or {}).get("version")
    except (OSError, ValueError, AttributeError):
        pass
    codex_home = os.environ.get("CODEX_HOME") or os.path.join(home, ".codex")
    cache = os.path.join(codex_home, "plugins", "cache", "chef-codex", "chef")
    codex = sorted(os.listdir(cache), key=version_key) if os.path.isdir(cache) else []
    return claude, codex


def version_key(text):
    return tuple(int(part) if part.isdigit() else 0 for part in text.split("."))


def check_versions(report, runtime=None):
    repo = repo_versions()
    claude, codex = installed_versions()
    if repo["marketplace"] and repo["claude"] and repo["marketplace"] != repo["claude"]:
        report.add(
            "FAIL", "version", f"plugin.json {repo['claude']} ≠ marketplace.json {repo['marketplace']}"
        )
    if repo["claude"] and runtime in (None, "claude"):
        level = "OK" if claude == repo["claude"] else "WARN"
        report.add(level, "version", f"Claude chef 저장소 {repo['claude']} / 설치 {claude or '없음'}")
    if repo["codex"] and runtime in (None, "codex"):
        latest = codex[-1] if codex else None
        level = "OK" if latest == repo["codex"] else "WARN"
        report.add(
            level, "version", f"Codex chef 저장소 {repo['codex']} / 설치 캐시 {', '.join(codex) or '없음'}"
        )


CODEX_ROLE_NAME = re.compile(r"""^name\s*=\s*(?:"([^"\n]*)"|'([^'\n]*)')""", re.MULTILINE)
TOML_TABLE_LINE = re.compile(r"^\s*\[", re.MULTILINE)


def codex_home():
    return os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")


def read_role_text(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return f.read()
    except (OSError, ValueError):
        return ""


def role_name_by_pattern(text):
    table = TOML_TABLE_LINE.search(text)
    top_level = text[: table.start()] if table else text
    found = CODEX_ROLE_NAME.search(top_level)
    if not found:
        return ""
    return found.group(1) or found.group(2) or ""


def role_name(text):
    try:
        import tomllib
    except ImportError:
        return role_name_by_pattern(text)
    try:
        name = tomllib.loads(text).get("name")
    except tomllib.TOMLDecodeError:
        return role_name_by_pattern(text)
    if isinstance(name, str):
        return name
    return ""


def role_files(folder):
    if not os.path.isdir(folder):
        return []
    return sorted(
        name
        for name in os.listdir(folder)
        if name.endswith(".toml") and os.path.isfile(os.path.join(folder, name))
    )


def find_shipped_role(shipped, name, file):
    if name:
        if name in shipped:
            return name
        return None
    for key, (shipped_file, _) in shipped.items():
        if shipped_file == file:
            return key
    return None


def check_codex_agents(report):
    registered_dir = os.path.join(codex_home(), "agents")
    source_dir = os.path.join(PLUGIN, "codex", "agents")
    shipped = {}
    for file in role_files(source_dir):
        text = read_role_text(os.path.join(source_dir, file))
        shipped[role_name(text) or file] = (file, text)
    stale, extra, registered = [], [], set()
    for file in role_files(registered_dir):
        text = read_role_text(os.path.join(registered_dir, file))
        name = role_name(text)
        if not file.startswith("chef-") and not name.startswith(("chef_", "chef:")):
            continue
        key = find_shipped_role(shipped, name, file)
        if key is None:
            extra.append(file)
        else:
            registered.add(key)
            if shipped[key][1] != text:
                stale.append(file)
    where = f"{registered_dir} (비교 기준 {source_dir})"
    if not (extra or registered):
        report.add(
            "WARN",
            "codex-agents",
            f"{where}: 첫 조사 역할 미등록 — config register-native --runtime codex 실행 후 새 세션을 연다",
        )
        return
    missing = sorted(key for key in shipped if key not in registered)
    detail = f"{where}: 플러그인 역할 {len(shipped)}개 중 {len(registered)}개 등록"
    if stale:
        detail += f" — 낡은 등록(플러그인 사본과 내용이 다름): {', '.join(stale)}"
    if missing:
        detail += f" — 빠진 역할: {', '.join(missing)}"
    if extra:
        detail += f" — 플러그인에 없는 chef 역할 파일: {', '.join(extra)}"
    if stale or missing:
        detail += " — 플러그인 codex/agents 의 chef 역할을 모두 다시 복사해 갱신"
    report.add("WARN" if stale or extra or missing else "OK", "codex-agents", detail)


def grok_han_hook(entry):
    source = entry.get("source")
    source_path = ""
    if isinstance(source, dict):
        if source.get("type") == "plugin" and source.get("plugin_name") == "chef":
            return True
        source_path = source.get("path", "")
    paths = [str(entry.get("target") or ""), str(source_path)]
    for path in paths:
        normalized = "/" + "/".join(part for part in path.replace("\\", "/").lower().split("/") if part)
        if "/chef/hooks/" in normalized or "/chef/grok/" in normalized or "/hooks/chef" in normalized:
            return True
    return False


def grok_path(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def check_grok_agents(report, inspection):
    expected = {
        f"chef:{role}": os.path.join(PLUGIN, "grok", "agents", f"{role}.md") for role in GROK_NATIVE_ROLES
    }
    agents = inspection.get("agents")
    discovered = {}
    if isinstance(agents, list):
        for entry in agents:
            if isinstance(entry, dict) and isinstance(entry.get("name"), str):
                discovered.setdefault(entry["name"], []).append(entry)
    missing = sorted(set(expected) - set(discovered))
    wrong_source = []
    for name, path in expected.items():
        entries = discovered.get(name, [])
        if not entries:
            continue
        source = entries[0].get("source")
        source_path = ""
        if isinstance(source, dict):
            source_path = source.get("path", "")
        if (
            len(entries) != 1
            or not isinstance(source_path, str)
            or not source_path
            or grok_path(source_path) != grok_path(path)
        ):
            wrong_source.append(name)
    unexpected = sorted(name for name in discovered if name.startswith("chef:") and name not in expected)
    level = "OK"
    detail = f"native 역할 검색 {len(expected) - len(missing) - len(wrong_source)}/{len(expected)}개"
    for label, names in (
        ("없음", missing),
        ("원본 경로 불일치·중복", wrong_source),
        ("예상 밖 역할", unexpected),
    ):
        if names:
            level = "WARN"
            detail += f" — {label}: {', '.join(names)}"
    detail += " — 검색 결과는 파견·모델·effort 실행 검증이 아님"
    report.add(level, "grok-agents", detail)
    plugins = inspection.get("plugins")
    selected = []
    if isinstance(plugins, list):
        selected = [entry for entry in plugins if isinstance(entry, dict) and entry.get("name") == "chef"]
    native = []
    for entry in selected:
        path = entry.get("path", "")
        if (
            isinstance(path, str)
            and path
            and grok_path(path) == grok_path(PLUGIN)
            and entry.get("enabled") is True
        ):
            native.append(entry)
    level = "WARN"
    if len(selected) == 1 and len(native) == 1:
        level = "OK"
    report.add(level, "grok-native", f"선택된 chef 경로·활성 상태 {level} — 기대 경로 {PLUGIN}")


def check_grok(report):
    executable = shutil.which("grok")
    if not executable:
        report.add("FAIL", "grok-cli", "PATH 에 Grok 실행 파일 없음")
        return
    try:
        version = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, encoding="utf-8", timeout=10
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        report.add("FAIL", "grok-cli", f"{executable}: 버전 조회 실패 ({type(exc).__name__})")
        return
    if version.returncode:
        report.add("FAIL", "grok-cli", f"{executable}: 버전 조회 종료 코드 {version.returncode}")
        return
    report.add("OK", "grok-cli", f"{executable}: {version.stdout.strip()}")
    try:
        result = subprocess.run(
            [executable, "inspect", "--json"], capture_output=True, text=True, encoding="utf-8", timeout=10
        )
        if result.returncode:
            report.add(
                "WARN", "grok-registration", f"inspect 종료 코드 {result.returncode} — 등록 상태 확인 못 함"
            )
            return
        inspection = json.loads(result.stdout)
        if not isinstance(inspection, dict):
            raise ValueError("inspect JSON object 필요")
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        report.add("WARN", "grok-registration", f"inspect 확인 실패 ({type(exc).__name__})")
        return
    skills = inspection.get("skills")
    discovered = set()
    if isinstance(skills, list):
        discovered = {
            entry.get("name")
            for entry in skills
            if isinstance(entry, dict) and isinstance(entry.get("name"), str)
        }
    skill_root = os.path.join(PLUGIN, "grok", "skills")
    expected = {
        name for name in os.listdir(skill_root) if os.path.isfile(os.path.join(skill_root, name, "SKILL.md"))
    }
    expected -= {"chef-watch", "chef-handoff"}
    missing = sorted(expected - discovered)
    level = "OK"
    detail = f"스킬 검색 {len(expected & discovered)}/{len(expected)}개"
    if missing:
        level = "WARN"
        detail += f" — 없음: {', '.join(missing)}"
    report.add(level, "grok-skills", detail)
    check_grok_agents(report, inspection)
    hooks = inspection.get("hooks")
    registered = []
    if isinstance(hooks, list):
        registered = [entry for entry in hooks if isinstance(entry, dict) and grok_han_hook(entry)]
    level = "WARN"
    if registered:
        level = "OK"
    report.add(level, "grok-hooks", f"chef 훅 검색 {len(registered)}개 — 검색 결과는 로드·실행 검증이 아님")
    trusted = inspection.get("projectTrusted")
    level, trust_text = "WARN", "확인 못 함"
    if trusted is True:
        level, trust_text = "OK", "신뢰됨"
    elif trusted is False:
        trust_text = "신뢰 안 됨"
    report.add(level, "grok-trust", f"현재 폴더 {trust_text} — 훅별 신뢰·활성·실행 여부는 별도 확인 필요")
    report.add(
        "WARN",
        "grok-capabilities",
        "슬롯 실행은 Grok 기본 압축 설정 사용 — Claude·Codex slots.autocompact 옵션은 전달하지 않음. 하위 에이전트 상태는 저장된 metadata·lifecycle 기준",
    )


def check_global_config(report):
    from chef.workers import config_cli, role_settings

    try:
        result = role_settings.ensure_global(repair=True)
        report.add("OK", "global-config", f"{result['path']} ({result['status']}); shared by Claude, Codex and Grok")
        rows = config_cli.inspect()["roles"]
        changed = [runtime + ":" + role for runtime, roles in rows.items() for role, value in roles.items()
                   if value.get("nativeSyncRequired") or value.get("nativeObservationRequired")]
        if changed:
            report.add("WARN", "model-settings", "Native settings differ from the global file: " + ", ".join(changed)
                       + "; use the same-service CLI, or sync Codex roles and reload the session")
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        report.add("FAIL", "global-config", str(error))


def run(runtime):
    report = Report()
    check_global_config(report)
    check_python(report)
    try:
        check_registry(report, runtime)
    except Exception as e:  # 점검 도구는 끝까지 출력
        report.add("FAIL", "registry", f"내부 오류 {type(e).__name__}: {e}")
    check_versions(report, runtime)
    try:
        if runtime == "codex":
            check_codex_agents(report)
    except OSError as e:
        report.add("WARN", "codex-agents", f"점검 실패 {type(e).__name__}: {e}")
    if runtime == "grok":
        check_grok(report)
    return report


def main(argv=None, runtime="claude"):
    with contextlib.suppress(AttributeError):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description="chef doctor (전역 config 초기화 외에는 읽기 전용)")
    parser.add_argument("--runtime", choices=("claude", "codex", "grok", "hermes"), default=runtime)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = run(args.runtime)
    if args.json:
        print(json.dumps({"ok": not report.failed, "rows": report.rows}, ensure_ascii=False, indent=1))
    else:
        for row in report.rows:
            print(f"{row['level']} {row['area']}: {row['text']}")
        print("결과: " + ("FAIL 있음" if report.failed else "정적 점검 완료. WARN과 onboard 결과를 확인한다. 실제 파견은 미검증"))
    return 1 if report.failed else 0


if __name__ == "__main__":
    sys.exit(main())
