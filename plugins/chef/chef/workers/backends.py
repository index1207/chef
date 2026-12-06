"""Explicit subscription CLI backends shared by all coordinator runtimes."""

import json
import hashlib
import os
import shutil
import subprocess
import tempfile
import time
import tomllib
import uuid
from pathlib import Path

from chef.infrastructure.fingerprints import execution_digest as implementation_digest
from chef.infrastructure.process import child_env
from chef.infrastructure.python import python_environment
from chef.infrastructure.storage import atomic_write_json, atomic_write_text, make_private_directory
from chef.locations import PLUGIN_ROOT
from chef.runtimes.hermes import claude
from chef.runtimes.hermes.workers import extra_arguments
from chef.runtimes import accounts
from chef.workers import context, edits, observations, process, read_operations, role_settings
from chef.roles import bindings

RUNTIMES = ("claude", "grok", "codex")
REGISTERED_VERIFICATION = "verify.registered"
ALIASES = bindings.ALIASES
ROLES = bindings.ROLES


class BeforeWorkFailure(RuntimeError):
    """A confirmed failure before the assigned work, safe to consider rerouting."""

    def __init__(self, runtime, evidence):
        self.runtime = runtime
        self.before_work = True
        self.evidence = evidence
        super().__init__(evidence.get("error") or runtime + " unavailable before work")


class RateLimited(BeforeWorkFailure):
    """A recognized quota failure before a worker session or any work."""


class AccountChanged(ValueError):
    """A saved account binding no longer identifies the dispatched account."""


class AccountUnavailable(BeforeWorkFailure):
    """Authentication failed before the worker task was started."""


def role_name(role):
    return bindings.role_name(role)


def environment(runtime, cwd, settings=None):
    env = child_env(cwd)
    for key in ("CHEF_HERMES_WORKER", context.ENV, "GROK_SESSION_ID", "GROK_HOOK_EVENT",
                "GROK_WORKSPACE_ROOT", "CLAUDE_PROJECT_DIR", "CLAUDE_ENV_FILE", "CLAUDE_PLUGIN_ROOT",
                "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE", "XAI_API_KEY", "XAI_BASE_URL",
                "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
                "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY"):
        env.pop(key, None)
    if settings and settings.get("activeProfile") is not None:
        env = accounts.apply(env, settings["activeProfile"])
    return env


def project_role(role, settings):
    return bindings.project_role(role, settings)


def native_observation_supported(actual, profile=None):
    return not profile and actual not in {"chef:" + role for role in ROLES}


def definition_path(runtime, role, settings):
    if runtime not in RUNTIMES:
        raise ValueError("worker runtime must be claude, codex or grok")
    actual = project_role(role, settings)
    frozen = settings.get("resolvedRoleDefinitions", {}).get(runtime, {}).get(role_name(role))
    if frozen is not None:
        path = Path(frozen)
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            raise ValueError("resolved role definition must be an absolute regular file")
        return path, True
    definition = actual.removeprefix("chef:")
    definitions = settings.get("roleDefinitions", {})
    if not isinstance(definitions, dict) or not isinstance(definitions.get(runtime, {}), dict):
        raise ValueError("worker role definitions must map runtimes to objects")
    selected = definitions.get(runtime, {})
    custom = selected.get(definition)
    if definition in selected:
        if not isinstance(custom, str) or not custom:
            raise ValueError("worker role definition must be an absolute regular file")
        path = Path(custom)
        if not path.is_absolute() or not path.is_file() or path.is_symlink():
            raise ValueError("worker role definition must be an absolute regular file")
    elif definition not in ROLES:
        raise ValueError("custom worker role has no target runtime definition")
    elif runtime == "codex":
        path = PLUGIN_ROOT / "codex/agents" / ("chef-" + definition + ".toml")
    else:
        path = PLUGIN_ROOT / ("agents" if runtime == "claude" else "grok/agents") / (definition + ".md")
    return path, definition in selected


def read_definition(runtime, path):
    return parse_definition(runtime, path.read_text(encoding="utf-8"))


def parse_definition(runtime, source):
    if runtime == "codex":
        value = tomllib.loads(source)
        config = {"model": value.get("model", ""), "effort": value.get("model_reasoning_effort", ""),
                  "instructions": value["developer_instructions"]}
    else:
        parts = source.split("---", 2)
        if len(parts) != 3 or parts[0].strip():
            raise ValueError("invalid worker role frontmatter")
        header = dict(line.split(":", 1) for line in parts[1].splitlines() if ":" in line)
        config = {"model": header.get("model", "").strip(), "effort": header.get("effort", "").strip(),
                  "instructions": parts[2].strip()}
    if any(not isinstance(value, str) or "\x00" in value for value in config.values()):
        raise ValueError("role model, effort and instructions must be text")
    return config


def role_config(runtime, role, settings=None):
    settings = settings or {}
    role = role_name(role)
    path, custom = definition_path(runtime, role, settings)
    config = read_definition(runtime, path)
    frozen = settings.get("resolvedRoleSettings")
    resolved = (frozen[runtime] if frozen is not None else role_settings.resolve(
        runtime, role, stage=settings.get("stage", "initial")))
    config.update(resolved)
    for key in ("model", "effort", "instructions"):
        if not isinstance(config[key], str) or "\x00" in config[key]:
            raise ValueError("invalid worker role " + key)
    config["instructions"] += ("\nYou are a leaf Chef role worker. Read AGENTS.md, CLAUDE.md and the exact "
        "references in your assigned brief. Preserve other changes. Return observed evidence and unverified "
        "scope. Do not delegate, change mission or approval state, submit, push, or broaden assigned files.")
    if role in context.READ_ONLY:
        config["instructions"] += (
            "\nRead-only execution: use the host's Read/Grep/Glob tools when available. "
            "For shell reads use literal rg, cat, Get-Content, Get-ChildItem, Select-String or git queries. "
            "Perforce queries (info, where, fstat, opened, diff, diff2, describe, print, changes, files, "
            "have, ignores, filelog, annotate, dirs) require the registered project read-query provider; print -o is forbidden. "
            "Do not read through python -c, arbitrary interpreter scripts, shell substitutions, redirection or write pipelines. "
            "If a required operation is denied, report the exact command and reason without retrying a wrapper.")
    config["instructions"] += read_operations.instructions(settings.get("readOnlyQueries", {}))
    return config


def role_policy(config):
    values = {key: config[key] for key in ("model", "effort", "instructions")}
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode("utf-8")).hexdigest()


def native_settings(runtime, role, settings, *, registered=True):
    """Read the native definition without treating a preference as proof of application."""
    settings = {key: value for key, value in settings.items() if key != "resolvedRoleDefinitions"}
    path, custom = definition_path(runtime, role_name(role), settings)
    if runtime == "codex" and not custom and registered:
        registered = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "agents" / path.name
        if registered.is_file():
            path = registered
    config = read_definition(runtime, path)
    return {name: config[name] or "inherit" for name in ("model", "effort")}


def observed_native_settings(runtime, role, settings):
    actual = project_role(role, settings)
    observed = settings.get("observedNativeRoles", {}).get(actual)
    # A just-written registration file does not update an already-open session.
    if observed is not None:
        return observed
    if settings.get("nativeReloadRequired"):
        return {"model": "unobserved", "effort": "unobserved"}
    bundled = native_settings(runtime, role, settings, registered=False)
    registered = native_settings(runtime, role, settings)
    return bundled if registered == bundled else {"model": "unobserved", "effort": "unobserved"}


def auth(runtime, cwd, settings=None):
    settings = settings or {}
    path = shutil.which(runtime)
    if not path:
        raise ValueError(runtime + " CLI is not on PATH")
    env = environment(runtime, cwd, settings)
    status = ""
    if runtime == "claude":
        # Preserve only the subscription account in the operator's selected home.
        result = process.run([path, "auth", "status", "--json"], "", cwd=cwd, env=env, timeout=20)
        value = json.loads(result.stdout)
        status = result.stdout
        if result.returncode or value.get("loggedIn") is not True or value.get("authMethod") != "claude.ai":
            raise ValueError("Claude subscription login is required")
        version = process.run([path, "--version"], "", cwd=cwd, env=env, timeout=20)
        import re

        match = re.match(r"\s*(\d+)\.(\d+)\.(\d+)", version.stdout)
        if version.returncode or not match or tuple(map(int, match.groups())) < (2, 1, 295):
            raise ValueError("Claude 2.1.295 or newer is required for blocking worker hooks")
    elif runtime == "codex":
        result = process.run([path, "login", "status"], "", cwd=cwd, env=env, timeout=20)
        if result.returncode or "chatgpt" not in (result.stdout + result.stderr).lower():
            raise ValueError("Codex ChatGPT subscription login is required")
        extra_arguments({"workers": settings})
    elif runtime == "grok":
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": 1, "clientCapabilities": {}}},
                    {"jsonrpc": "2.0", "id": 2, "method": "authenticate",
                     "params": {"methodId": "cached_token", "_meta": {"headless": True}}}]
        result = process.run([path, "agent", "--no-leader", "stdio"],
                             "\n".join(json.dumps(row) for row in requests) + "\n", cwd=cwd, env=env, timeout=20,
                             complete=lambda output: any(row.get("id") == 2 for row in events(output.decode("utf-8", "replace"))))
        replies = {row.get("id"): row for row in events(result.stdout)}
        if "result" not in replies.get(1, {}) or "result" not in replies.get(2, {}):
            raise ValueError("Grok cached subscription login is required")
        if settings.get("activeProfile") is not None:
            who = process.run([path, "whoami", "--format", "json"], "", cwd=cwd, env=env, timeout=20)
            account = json.loads(who.stdout)
            if who.returncode or not isinstance(account, dict) or account.get("isAuthenticated") is not True:
                raise ValueError("Grok selected account login is required")
            status = who.stdout
    else:
        raise ValueError("unsupported worker runtime")
    if settings.get("activeProfile") is not None:
        profile = settings["activeProfile"]
        observed = accounts.identity(runtime, env, status) or accounts.location_key(profile)
        if profile.get("accountKey") and profile["accountKey"] != observed:
            raise AccountChanged("selected worker account changed after routing")
        profile["accountKey"] = observed
    return path


def tools_for(role):
    role = role_name(role)
    tools = ["Read", "Grep", "Glob"]
    tools.extend(("Bash", "PowerShell"))
    if role in ("dev-small", "dev-medium"):
        tools.extend(("Write", "Edit", "apply_patch"))
    return tools


def grok_tools(role, *, supervised=False):
    tools = ["Read", "Grep", "Glob"]
    if not supervised and role not in context.READ_ONLY:
        tools.append("Bash")
    return tools


def candidates(adapter, cwd, role, *, native=None, host_tools=(), allowed_runtimes=RUNTIMES,
               bound_verification=False):
    settings = bindings.settings(adapter, cwd, runtimes=allowed_runtimes)
    result = []
    definitions = settings.get("resolvedProfiles")
    entries = [(None, {"runtime": runtime}) for runtime in RUNTIMES] if definitions is None else list(definitions.items())
    for name, profile in entries:
        runtime = profile["runtime"]
        if runtime not in allowed_runtimes:
            continue
        item = {"runtime": runtime, "available": False, "roles": [role, role_name(role), "chef:" + role_name(role)],
                "tools": tools_for(role), "capabilities": tools_for(role), "model": "", "effort": ""}
        active = {**profile} if name is not None else None
        selected_settings = {**settings, "activeProfile": active} if active is not None else settings
        use_native = runtime == native and (active is None or accounts.native(active))
        if active is not None:
            item.update(profile=name, priority=active["priority"], binding=active, native=use_native)
        try:
            read_contract = read_operations.bind(settings, cwd)
            config = role_config(runtime, role, settings)
            registered = observed_native_settings(runtime, role, settings) if use_native else None
            if use_native and any(config[key] != registered[key] for key in ("model", "effort")):
                # A native role with fixed settings cannot honor this preference.
                # Use the same service's guarded CLI, never a different model.
                use_native = False
                item.update(native=False, nativeSyncRequired=True,
                            executionReason="native role settings differ from resolved configuration")
            if use_native:
                item["tools"] = list(host_tools)
                item["capabilities"] = list(host_tools)
                if active is not None:
                    auth(runtime, cwd, selected_settings)
            else:
                auth(runtime, cwd, selected_settings)
                if runtime == "claude":
                    item["tools"] = [tool for tool in item["tools"] if tool not in ("PowerShell", "apply_patch")]
                    item["capabilities"] = list(item["tools"])
                elif runtime == "grok":
                    item["tools"] = grok_tools(role_name(role), supervised=bound_verification and role_name(role) == "verifier")
                    if role_name(role) in ("dev-small", "dev-medium"):
                        # Structured edit proposals are applied by the supervisor.
                        item["tools"].extend(("Write", "Edit", "Delete"))
                    item["capabilities"] = list(item["tools"])
                if bound_verification and role_name(role) == "verifier":
                    item["tools"] = [tool for tool in item["tools"] if tool not in ("Bash", "PowerShell")]
                    item["capabilities"] = [*item["tools"], REGISTERED_VERIFICATION]
            item.update(available=True, model=config["model"], effort=config["effort"])
            item["capabilities"].extend(read_operations.capabilities(
                item["tools"], read_contract["queries"], structured=not use_native))
            item["sources"] = config["sources"]
            item["policy"] = role_policy(config)
            if active is not None:
                item["accountKey"] = active["accountKey"]
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            item["error"] = str(exc)
        result.append(item)
    return result


def events(stdout):
    for line in stdout.splitlines():
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            yield value


def parse_result(runtime, result, role, *, final_message=False):
    if runtime == "claude":
        parsed = claude.parse_result(result, role)
        parsed["session_id"] = next((row.get("session_id", "") for row in events(result.stdout)
                                    if row.get("type") == "result"), "")
        if not parsed["ok"]:
            parsed.update(rate_limit_evidence(result.stdout))
        return parsed
    messages = []
    terminal = False
    failed = False
    session = ""
    for event in events(result.stdout):
        if runtime == "codex":
            if event.get("type") == "thread.started":
                session = str(event.get("thread_id") or "")
            item = event.get("item") or {}
            if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                messages.append(str(item.get("text") or ""))
            terminal = terminal or event.get("type") == "turn.completed"
            failed = failed or event.get("type") in ("turn.failed", "error")
        else:
            session = str((event.get("params") or {}).get("sessionId") or event.get("session_id") or session)
            if event.get("type") == "tool_call":
                messages = []
            if event.get("type") == "text" and isinstance(event.get("data"), str):
                messages.append(event["data"])
            if event.get("type") == "end":
                session = str(event.get("sessionId") or session)
                terminal = event.get("stopReason") == "end_turn"
                failed = failed or not terminal
                if isinstance(event.get("structuredOutput"), dict):
                    messages = [json.dumps(event["structuredOutput"], ensure_ascii=False)]
            update = (event.get("params") or {}).get("update") or {}
            kind = update.get("sessionUpdate")
            if kind == "agent_message_chunk":
                messages.append(str((update.get("content") or {}).get("text") or ""))
            terminal = terminal or kind == "turn_completed"
            failed = failed or bool(event.get("error")) or kind == "error"
            # Headless JSON may finish with a Claude-compatible result event.
            if event.get("type") == "result":
                terminal = event.get("is_error") is not True and event.get("subtype") in (None, "success")
                failed = failed or event.get("is_error") is True
                if event.get("result"):
                    messages = [str(event["result"])]
                if isinstance(event.get("structured_output"), dict):
                    messages = [json.dumps(event["structured_output"])]
    ok = result.returncode == 0 and terminal and not failed
    if runtime == "codex" and final_message:
        messages = messages[-1:]
    parsed = {"ok": ok, "runtime": runtime, "role": "chef:" + role, "exit_code": result.returncode,
            "session_id": session,
            "result": "".join(messages) if runtime == "grok" else "\n".join(messages),
            "error": "" if ok else "Worker did not produce a successful terminal event. " + result.stderr[-1500:]}
    if not ok:
        parsed.update(rate_limit_evidence(result.stdout))
    return parsed


def rate_limit_evidence(stdout):
    for event in events(stdout):
        if event.get("type") not in ("result", "turn.failed", "error"):
            continue
        error = event.get("error") or {}
        code = error.get("code") if isinstance(error, dict) else ""
        message = str(event.get("result") or (error.get("message") if isinstance(error, dict) else error) or event.get("message") or "")
        known = code in (429, "rate_limit_exceeded", "rate_limited", "usage_limit_reached")
        failed = event.get("is_error") is True or event.get("type") in ("turn.failed", "error")
        text = message.lower()
        if known or failed and any(fragment in text for fragment in (
                "you've hit your 5-hour limit", "you've hit your weekly limit", "you've hit your usage limit",
                "rate limit exceeded", "usage limit reached", "quota exceeded")):
            value = {"errorCode": "rate_limited", "error": message or "service reported rate limit"}
            retry = error.get("retry_after_seconds") if isinstance(error, dict) else None
            if type(retry) in (int, float) and retry >= 0:
                value["retryAfter"] = retry
            return value
    return {}


def claude_worker_settings(path, tools, cwd, settings):
    """Retain native permission rules without importing a second hook set."""
    owned_tools = [tool for tool in tools if tool != "Bash"]
    effective = claude.fixed_settings(owned_tools)
    effective["forceLoginMethod"] = "claudeai"
    permissions = effective["permissions"]
    native_env = environment("claude", cwd, settings)
    for source in claude.selected_settings(cwd, native_env):
        if not source.exists():
            continue
        value = json.loads(source.read_text(encoding="utf-8-sig"))
        declared = value.get("permissions", {}) if isinstance(value, dict) else {}
        if not isinstance(declared, dict):
            continue
        # Let the host interpret these rules. In particular a Chef-owned
        # tool setting cannot override a real native deny or require a prompt.
        for key in ("allow", "ask", "deny", "additionalDirectories"):
            rules = declared.get(key)
            if isinstance(rules, list) and all(isinstance(rule, str) for rule in rules):
                permissions[key] = list(dict.fromkeys([*permissions.get(key, ()), *rules]))
    atomic_write_text(path, json.dumps(effective), creation_mode=0o600)
    return owned_tools


def command(runtime, executable, role, config, cwd, directory, settings, *, worker_data=None):
    supervised = bool(worker_data and worker_data.get("owner", {}).get("supervisedVerification"))
    if runtime == "claude":
        tools = [tool for tool in tools_for(role) if tool not in ("apply_patch", "PowerShell")]
        if supervised:
            tools = [tool for tool in tools if tool != "Bash"]
        effective = directory / "settings.json"
        owned_tools = claude_worker_settings(effective, tools, cwd, settings)
        argv = claude.command_for(executable, role, config, settings_path=effective, tools=tools)
        argv[argv.index("--allowedTools") + 1] = ",".join(owned_tools)
        argv.remove("--no-session-persistence")
        return argv + ["--resume" if config.get("resume") else "--session-id", config["session"]]
    if runtime == "codex":
        argv = [executable, "--no-daemon", "exec", "--json", "--color", "never", "--enable", "hooks",
                "--disable", "multi_agent", "--sandbox", "read-only" if supervised or role in context.READ_ONLY else "workspace-write",
                "--skip-git-repo-check", "-C", cwd, "-c", 'model_provider="openai"',
                "-c", 'forced_login_method="chatgpt"', "-c", "developer_instructions=" + json.dumps(config["instructions"])]
        if not supervised and role == "verifier" and worker_data and worker_data.get("owner", {}).get("verification"):
            from chef.workers.verification import writable_directories

            for path in writable_directories(worker_data, cwd):
                argv.extend(("--add-dir", path))
        if config["model"] not in ("", "inherit"):
            argv.extend(("--model", config["model"]))
        if config["effort"] not in ("", "inherit"):
            argv.extend(("-c", "model_reasoning_effort=" + json.dumps(config["effort"])))
        argv += extra_arguments({"workers": settings})
        argv += ["-c", "shell_environment_policy.set." + context.ENV + "="
                 + json.dumps(str(directory / "context.json"), ensure_ascii=False)]
        if config.get("resume"):
            argv += ["resume", config["session"]]
        return argv + ["-"]
    prompt = directory / "prompt.txt"
    tools = grok_tools(role, supervised=supervised)
    argv = [executable, "--cwd", cwd, "--prompt-file", str(prompt), "--rules", config["instructions"],
            "--output-format", "streaming-json", "--no-subagents", "--no-memory", "--permission-mode", "dontAsk",
            "--tools", ",".join(tools),
            "--resume" if config.get("resume") else "--session-id", config["session"]]
    if os.name != "nt":
        argv.extend(("--sandbox", "read-only" if supervised or role in context.READ_ONLY else "workspace"))
    for tool in tools:
        if tool != "Bash":  # Shell remains subject to the host's own permission choices.
            argv.extend(("--allow", tool))
    argv.extend(("--deny", "MCPTool(*)"))
    denied = ["PowerShell", "Write", "Edit", "MultiEdit", "NotebookEdit", "apply_patch", "spawn_subagent"]
    if "Bash" not in tools:
        denied.append("Bash")
    argv.extend(("--disallowed-tools", ",".join(denied)))
    if role in ("dev-small", "dev-medium"):
        argv.extend(("--json-schema", json.dumps(edits.SCHEMA)))
    if config["model"] not in ("", "inherit"):
        argv.extend(("--model", config["model"]))
    if config["effort"] not in ("", "inherit"):
        argv.extend(("--reasoning-effort", config["effort"]))
    return argv


def run_registered_verification(data, *, duration, directory, cancelled=None, on_start=None):
    """Run a single frozen Chef plan with no shell tools exposed to the worker."""
    from chef.verification.contracts import VerificationError
    from chef.workers.verification import invocation, supervisor_result, supervisor_result_path

    if data.get("phase") != "work" or data.get("verificationStatus") != "running":
        raise ValueError("registered verifier is not in its execution phase")
    target = supervisor_result_path(data)
    if target.exists() or target.is_symlink():
        raise ValueError("registered verifier already has an interpreter result")
    deadline = time.monotonic() + duration
    argv = invocation(data)
    cwd = data["cwd"]
    if duration <= 0:
        raise subprocess.TimeoutExpired(argv, duration)
    payload = {"tool_name": "ChefVerification", "cwd": cwd, "tool_input": {"argv": argv}}
    reason = context.project_denial(payload, data, supervisor=True)
    if reason:
        raise ValueError(reason)
    if cancelled and cancelled():
        raise process.Cancelled("registered verification cancelled before execution")
    # Execute as the owner with the frozen scope, never with the model account's HOME or auth.
    env = python_environment({**environment(data["owner"]["runtime"], cwd), context.ENV: data["contextPath"]},
                             cache_root=directory / "interpreters")
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise subprocess.TimeoutExpired(argv, duration)
    attempted = process.run(argv, "", cwd=cwd, env=env, timeout=remaining, cancelled=cancelled, on_start=on_start)
    atomic_write_text(directory / "verification.stdout.log", attempted.stdout)
    atomic_write_text(directory / "verification.stderr.log", attempted.stderr)
    if cancelled and cancelled():
        raise process.Cancelled("registered verification cancelled before accepting its result")
    try:
        return supervisor_result(data, attempted.returncode)
    except VerificationError as error:
        raise ValueError("registered verification did not produce authentic evidence: " + str(error)) from error


def run(runtime, role, prompt, *, cwd, owner, settings=None, timeout=600, context_dir,
        cancelled=None, on_start=None):
    settings = settings or {}
    role = role_name(role)
    supervised = bool(role == "verifier" and owner.get("supervisedVerification"))
    deadline = time.monotonic() + timeout if supervised else None
    config = role_config(runtime, role, settings)
    policy = role_policy(config)
    if owner.get("expectedPolicy") and owner["expectedPolicy"] != policy:
        raise ValueError("worker role policy changed after routing")
    resumed = owner.get("resumeSession")
    if resumed:
        uuid.UUID(resumed)
    config.update(session=resumed or str(uuid.uuid4()), resume=bool(resumed))
    try:
        executable = auth(runtime, cwd, settings)
    except AccountChanged:
        raise
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        if settings.get("activeProfile") is None:
            raise
        raise AccountUnavailable(runtime, {"errorCode": "account_unavailable", "error": str(error)}) from error
    durable_directory = Path(context_dir)
    make_private_directory(durable_directory)
    temporary = tempfile.TemporaryDirectory(prefix="chef-grok-hook-") if runtime == "grok" else None
    directory = Path(temporary.name) if temporary else durable_directory
    context_path = directory / "context.json"
    data = {"schema": 1, "pid": os.getpid(), "backend": runtime, "role": role,
            "owner": owner, "cwd": os.path.realpath(cwd), "digest": implementation_digest(),
            "phase": "work", "expectedSession": config["session"] if runtime != "codex" or resumed else None,
            "guard": settings.get("guardCommand"), "contextPath": str(context_path),
            "cancelPath": str(owner.get("cancelPath") or durable_directory / "cancel.json")}
    data["readOperations"] = read_operations.bind(settings, cwd)
    if role == "verifier" and owner.get("verification") and not supervised:
        from chef.workers.verification import invocation

        prompt += ("\nExecute the registered verification using exactly this argv: "
                   + json.dumps(invocation(data, python=data["readOperations"]["entrypoint"]["python"]), ensure_ascii=True)
                   + ". The verification executor closes stdin; do not add shell input/output redirection, "
                     "pipes, command chains or additional options. Return its receipt and observed result.")
    context_path.write_text(json.dumps(data), encoding="utf-8")
    context_path.chmod(0o600)
    if owner.get("lease"):
        from chef.workers.identity import bind_context

        bind_context(data)
    env = python_environment({**environment(runtime, cwd, settings), context.ENV: str(context_path)},
                             cache_root=directory / "interpreters")
    active_path = Path(owner["state"]) / "ACTIVE"
    protected = active_path.read_bytes()
    before = edits.snapshot(cwd, owner.get("files", [])) if runtime == "grok" else {}
    if runtime == "grok" and role in ("dev-small", "dev-medium"):
        prompt += ("\nReturn one JSON object with summary and changes. Each change has path, beforeSha256, "
                   "and complete UTF-8 content. Use content:null to delete an existing assigned file. "
                   "Renames require a deletion and creation with both exact assigned paths. "
                   "The parent applies validated edit proposals. "
                   "Use only these exact assigned files and preimage hashes: " + json.dumps(before))

    def execute(text):
        if role_policy(role_config(runtime, role, settings)) != policy:
            raise ValueError("worker role policy changed before execution")
        (directory / "prompt.txt").write_text(text, encoding="utf-8")
        argv = command(runtime, executable, role, config, cwd, directory, settings, worker_data=data)
        def should_stop():
            blocker = directory / "blocked.json"
            repeated = blocker.exists() and json.loads(blocker.read_text(encoding="utf-8")).get("count", 0) >= 2
            return repeated or bool(cancelled and cancelled())

        remaining = timeout if deadline is None else deadline - time.monotonic()
        result = process.run(argv, text if runtime != "grok" else "", cwd=cwd, env=env,
                             timeout=remaining, cancelled=should_stop, on_start=on_start)
        atomic_write_text(durable_directory / "work.stdout.jsonl", result.stdout)
        atomic_write_text(durable_directory / "work.stderr.log", result.stderr)
        return result

    try:
        if runtime == "codex" and role in ("dev-small", "dev-medium") and owner.get("lease"):
            from chef.workers import codex_hooks

            codex_hooks.require_writer_hooks(codex_hooks.inventory(
                executable, cwd, env, extra_arguments({"workers": settings})))
        context.project_lifecycle(data, "ChefWorkerPrepare")
        evidence = None
        if supervised:
            data["verificationStatus"] = "running"
            context_path.write_text(json.dumps(data), encoding="utf-8")
            try:
                evidence = run_registered_verification(data, duration=deadline - time.monotonic(),
                                                       directory=durable_directory, cancelled=cancelled, on_start=on_start)
            finally:
                data["verificationStatus"] = "finished"
                context_path.write_text(json.dumps(data), encoding="utf-8")
            if active_path.read_bytes() != protected:
                raise ValueError("protected state changed during registered verification")
            prompt += ("\nChef already executed this unit's registered verification. Do not execute it again. "
                       "Summarize the interpreter-owned evidence without changing its outcome: "
                       + json.dumps(evidence, ensure_ascii=False))
        try:
            completed = execute(prompt)
        except process.Cancelled:
            blocker = directory / "blocked.json"
            if not blocker.exists():
                raise
            blocked = json.loads(blocker.read_text(encoding="utf-8"))
            return {"ok": False, "runtime": runtime, "errorCode": "guard_blocked", "error": blocked["reason"],
                    "blocked": blocked, "result": "Stopped after repeated guard denials; inspect the recorded command and scope.",
                    **({"verification": evidence} if evidence is not None else {})}
        result = parse_result(runtime, completed, role, final_message=bool(owner.get("structuredReview")))
        if evidence is not None:
            result["verification"] = evidence
            if evidence["status"] != "pass" and result.get("ok") is True:
                result.update(ok=False, errorCode="verification_failed", error="registered verification did not pass")
        if cancelled and cancelled():
            raise process.Cancelled("worker cancelled before accepting result")
        if role_policy(role_config(runtime, role, settings)) != policy:
            raise ValueError("worker role policy changed before accepting result")
        from chef.workers.identity import observed_session

        try:
            worker_session = observed_session(data)
        except FileNotFoundError as error:
            # No second attempt after a native worker may have started or after
            # the supervisor could already have run a checkout or verification.
            prework = (not supervised and not (data.get("guard") and role in ("dev-small", "dev-medium"))
                       and not result.get("session_id") and result.get("errorCode") == "rate_limited"
                       and all(event.get("type") in ("error", "turn.failed") for event in events(completed.stdout)))
            if prework:
                raise RateLimited(runtime, {**result, "runtime": runtime}) from error
            message = "worker task hooks did not acknowledge SessionStart"
            if runtime in ("codex", "grok"):
                message += f"; review /hooks in this project using the selected {runtime} account"
            raise ValueError(message) from error
        if result.get("session_id") and result["session_id"] != worker_session:
            raise ValueError("worker output differs from the observed native session")
        result["session_id"] = worker_session
        if active_path.read_bytes() != protected:
            raise ValueError("worker changed protected mission ownership")
        if implementation_digest() != data["digest"]:
            raise ValueError("worker implementation changed during execution")
        atomic_write_json(durable_directory / "startup.json", {"event": "SessionStart", "runtime": runtime,
            "session": worker_session, "implementation": data["digest"]}, durable=True)
        if result["ok"] and runtime == "grok" and role in ("dev-small", "dev-medium"):
            result["result"] = edits.apply(result["result"], cwd=cwd, before=before, data=data, directory=durable_directory)
        if result["ok"]:
            context.project_lifecycle(data, "ChefWorkerFinalize")
        result.update(model=config["model"], effort=config["effort"], isolation="host-tool-policy")
        if runtime == "grok":
            result["isolation"] = "host-tool-policy-with-validated-edit-application"
        result.update(observations.collect(runtime, completed.stdout, result.get("session_id", ""),
                                           cwd=cwd, environment=env, directory=durable_directory))
        return result
    finally:
        data["revoked"] = True
        context_path.write_text(json.dumps(data), encoding="utf-8")
        if temporary:
            temporary.cleanup()
