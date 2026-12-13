"""Each AI program's history is found on every kind of PC: editions and forks (Insiders, VSCodium, Code - OSS, Trae,
Kiro), remote servers (VS Code Server, Cursor server), Linux Flatpak, the Microsoft Store (MSIX) build and older data
folders. Matched with the same function the server uses on a listing (local_usage.match), per OS."""
import pytest

from grc.modules.ai_observability import local_usage as LU
from grc.modules.ai_observability import readers_files  # noqa: F401  (registers its sources)
from grc.modules.ai_observability import readers_sqlite  # noqa: F401
from grc.modules.compliance_plugins.services import ai_usage_agentless as A


@pytest.mark.parametrize("key,os_name,rel", [
    # GitHub Copilot Chat: Insiders, VSCodium, a distro build, the remote server, Flatpak
    ("vscode-copilot-chat", "windows", "AppData/Roaming/Code - Insiders/User/workspaceStorage/ab12/chatSessions/s.json"),
    ("vscode-copilot-chat", "darwin", "Library/Application Support/VSCodium/User/workspaceStorage/ab12/chatSessions/s.jsonl"),
    ("vscode-copilot-chat", "linux", ".config/Code - OSS/User/globalStorage/emptyWindowChatSessions/s.json"),
    ("vscode-copilot-chat", "linux", ".vscode-server/data/User/workspaceStorage/ab12/chatSessions/s.json"),
    ("vscode-copilot-chat", "linux", ".vscode-server-insiders/data/User/workspaceStorage/ab12/chatSessions/s.jsonl"),
    ("vscode-copilot-chat", "linux", ".var/app/com.visualstudio.code/config/Code/User/workspaceStorage/ab/chatSessions/s.json"),
    # Cline family: forks, remote servers, Flatpak
    ("cline", "windows", "AppData/Roaming/Trae/User/globalStorage/saoudrizwan.claude-dev/tasks/17/ui_messages.json"),
    ("cline", "linux", ".cursor-server/data/User/globalStorage/saoudrizwan.claude-dev/tasks/17/ui_messages.json"),
    ("cline", "linux", ".vscode-server/data/User/globalStorage/saoudrizwan.claude-dev/tasks/17/ui_messages.json"),
    ("roo-code", "darwin", "Library/Application Support/Kiro/User/globalStorage/rooveterinaryinc.roo-cline/tasks/t/ui_messages.json"),
    ("kilo-code-tasks", "linux", ".var/app/com.vscodium.codium/config/VSCodium/User/globalStorage/kilocode.kilo-code/tasks/t/ui_messages.json"),
    # Claude desktop from the Microsoft Store (MSIX: Roaming virtualised inside the package)
    ("claude-cowork", "windows", "AppData/Local/Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude/"
                                 "local-agent-mode-sessions/a/b/.claude/projects/p/s.jsonl"),
    ("claude-cowork", "windows", "AppData/Local/Claude-Data/anthropicpbc.claude_fnn82j28hfe8t/local-agent-mode-sessions/"
                                 "a/.claude/projects/p/s.jsonl"),
    ("claude-cowork", "windows", "AppData/Local/Packages/Claude_pzs8sxrjxfjjc/LocalCache/Local/Claude-3p/"
                                 "local-agent-mode-sessions/a/.claude/projects/p/s/subagents/x.jsonl"),
    ("claude-cowork", "linux", ".config/Claude-3p/local-agent-mode-sessions/a/b/.claude/projects/p/s.jsonl"),
    # older / alternative data folders
    ("claude-code", "linux", ".config/claude/projects/-home-bob-proj/s.jsonl"),
    ("claude-code", "darwin", ".config/claude/projects/p/s/subagents/agent-1.jsonl"),
    ("jan", "linux", "jan/threads/jan_17/messages.jsonl"),
    # Flatpak Zed, Open WebUI from uv / pipx
    ("zed", "linux", ".var/app/dev.zed.Zed/data/zed/threads/threads.db"),
    ("zed", "linux", ".var/app/dev.zed.Zed-Preview/data/zed/threads/threads.db"),
    ("open-webui", "windows", "AppData/Roaming/uv/data/tools/open-webui/Lib/site-packages/open_webui/data/webui.db"),
    ("open-webui", "linux", ".local/share/uv/tools/open-webui/lib/python3.11/site-packages/open_webui/data/webui.db"),
    ("open-webui", "darwin", "Library/Application Support/pipx/venvs/open-webui/lib/python3.12/site-packages/"
                             "open_webui/data/webui.db"),
    ("open-webui", "windows", "pipx/venvs/open-webui/Lib/site-packages/open_webui/data/webui.db"),
])
def test_sample_path_matches_its_source(key, os_name, rel):
    assert LU.match(rel, LU.os_globs(LU.USAGE_SOURCES[key]["globs"], os_name))


@pytest.mark.parametrize("rel", [
    ".vscode/extensions/x/chatSessions/s.json",                       # the extensions folder, not a server
    ".vscode-server/User/workspaceStorage/ab/chatSessions/s.json",    # the server keeps User/ under data/
    "AppData/Local/Packages/OtherApp_1/LocalCache/Roaming/Claude/local-agent-mode-sessions/a/.claude/projects/p/s.jsonl",
    "jan/threads/messages.jsonl",
    ".config/claude/projects/s.jsonl",
])
def test_lookalike_paths_do_not_match(rel):
    assert not any(LU.match(rel, LU.os_globs(s["globs"], o)) for s in LU.USAGE_SOURCES.values() for o in LU.OS_NAMES)


def _spec():
    return {"sources": [LU._source_spec(k, v) for k, v in LU.USAGE_SOURCES.items()],
            "since": "2026-12-09T00:00:00Z", "text": True, "string_cap": 512}


def test_agentless_listing_files_land_on_the_right_source():
    spec = _spec()
    win = ("10\t1796896800\tC:\\Users\\bob.CORP\\AppData\\Local\\Packages\\Claude_pzs8sxrjxfjjc\\LocalCache\\Roaming\\"
           "Claude\\local-agent-mode-sessions\\a\\b\\.claude\\projects\\p\\s.jsonl")
    got = A.parse_listing(win, spec, windows=True)
    assert [(f["key"], f["user"]) for f in got] == [("claude-cowork", "bob.CORP")]
    lin = ("10\t1796896800\t/home/amy/.vscode-server/data/User/globalStorage/saoudrizwan.claude-dev/tasks/1/ui_messages.json\n"
           "11\t1796896801\t/home/amy/.vscode-server/data/User/workspaceStorage/ab/chatSessions/s.json")
    assert sorted(f["key"] for f in A.parse_listing(lin, spec, windows=False)) == ["cline", "vscode-copilot-chat"]


def test_new_globs_stay_bounded_and_shell_safe():
    assert not any(g.startswith("~/**") or g.startswith("~/*/**") for v in LU.USAGE_SOURCES.values() for g in v["globs"])
    spec = _spec()
    assert A.linux_list_script(spec) and A.win_list_script(spec)     # every wildcard segment passes _SAFE_WILD
