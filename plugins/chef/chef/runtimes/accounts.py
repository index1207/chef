"""CLI-owned account directories and observed, non-secret account identities."""

import base64
import hashlib
import json
import os
from pathlib import Path

HOME_VARIABLES = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME", "grok": "GROK_HOME"}
AUTH_OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN",
                  "CLAUDE_SECURESTORAGE_CONFIG_DIR", "ANTHROPIC_PROFILE",
                  "CODEX_API_KEY", "OPENAI_API_KEY", "GROK_API_KEY", "XAI_API_KEY")


def directory(value):
    if not isinstance(value, str) or not value.strip() or any(c in value for c in "\x00\r\n"):
        raise ValueError("profileDir must be a nonempty absolute path or start with ~/")
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise ValueError("profileDir must be absolute after expanding ~")
    return str(path.resolve())


def binding(runtime, value=None):
    variable = HOME_VARIABLES[runtime]
    selected = directory(value) if value is not None else os.environ.get(variable) or None
    if selected is not None:
        selected = directory(selected)
    # None is intentional: setting CLAUDE_CONFIG_DIR to ~/.claude changes the
    # location of .claude.json compared with the unset default.
    return {"runtime": runtime, "profileDir": selected}


def apply(env, profile):
    result = dict(env)
    variable = HOME_VARIABLES[profile["runtime"]]
    if profile["profileDir"] is None:
        result.pop(variable, None)
    else:
        result[variable] = profile["profileDir"]
    for key in AUTH_OVERRIDES:
        result.pop(key, None)
    return result


def native(profile):
    return (profile["profileDir"] == binding(profile["runtime"])["profileDir"]
            and not any(os.environ.get(key) for key in AUTH_OVERRIDES))


def location_key(profile):
    return hashlib.sha256(json.dumps([profile["runtime"], profile["profileDir"]]).encode()).hexdigest()


def identity(runtime, env, status):
    """Use only identity claims, never tokens, in persisted routing metadata.

    Codex's text login status omits identity. Its CLI-owned auth.json ID token
    supplies an account claim when file-backed credentials are in use. Opaque
    keychain/provider formats deliberately return no inferred identity.
    """
    try:
        value = json.loads(status)
        if not isinstance(value, dict):
            value = {}
    except ValueError:
        value = {}
    account = value.get("accountId") or value.get("account_id") or value.get("email")
    if runtime == "grok":
        user = value.get("userInfo")
        if isinstance(user, dict):
            account = user.get("userId") or user.get("email")
    if runtime == "codex":
        try:
            path = Path(env.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
            with path.open("rb") as stream:
                raw = stream.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                return None
            tokens = json.loads(raw).get("tokens", {})
            account = tokens.get("account_id")
            if not account:
                part = tokens.get("id_token", "").split(".")[1]
                claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
                account = claims.get("https://api.openai.com/auth", {}).get("chatgpt_account_id") or claims.get("sub")
        except (OSError, ValueError, TypeError, AttributeError, IndexError):
            return None
    if not isinstance(account, str) or not account.strip():
        return None
    return hashlib.sha256((runtime + ":" + account.strip().casefold()).encode()).hexdigest()
