import json
from pathlib import Path

import pytest

from llm_wiki import SCHEMA_VERSION, cli
from llm_wiki.registry import load_registry, permission_path


def run(*argv):
    cli.main(list(argv))


def test_new_creates_and_registers_wiki(tmp_path, capsys):
    root = tmp_path / "work"
    run("new", "work", str(root), "--scope", "Work stuff", "--topic", "tech=Technology", "--topic", "consulting")

    assert load_registry() == {"work": root.resolve()}
    assert f"schema_version = {SCHEMA_VERSION}" in (root / "wiki.toml").read_text()
    claude_md = (root / "CLAUDE.md").read_text()
    assert "wiki: work" in claude_md and "@" in claude_md and "schema/CLAUDE.md" in claude_md
    assert json.loads((root / ".claude" / "settings.local.json").read_text()) == {"model": "sonnet"}
    index = (root / "wiki" / "index.md").read_text()
    assert "| tech | Technology | 0 | [[index-tech]] |" in index and "| consulting | consulting | 0 | [[index-consulting]] |" in index
    assert "## Sources" not in index
    catalog = (root / "wiki" / "index-tech.md").read_text()
    assert "## Sources\n\n| Page | Author | Date | Status |" in catalog and "## Notes" in catalog
    log = json.loads((root / "wiki" / "log.jsonl").read_text())
    assert log["created"] == ["index", "index-tech", "index-consulting", "overview"]
    for sub in ("sources", "entities", "concepts", "comparisons", "howtos", "notes", "templates"):
        assert (root / "wiki" / sub).is_dir()
    assert not (root / "wiki" / ".obsidian").exists()
    obsidian = root / ".obsidian"
    assert json.loads((obsidian / "templates.json").read_text()) == {"folder": "wiki/templates"}
    app = json.loads((obsidian / "app.json").read_text())
    assert app["newFileFolderPath"] == "wiki/notes" and "raw/" in app["userIgnoreFilters"]
    assert (root / "wiki" / "templates" / "note.md").is_file()
    assert "human:bas" in (root / "wiki" / "templates" / "note.md").read_text()


def test_new_without_topics_starts_with_empty_registry(tmp_path):
    from llm_wiki.lint import lint

    root = tmp_path / "blank"
    run("new", "blank", str(root), "--scope", "Starts empty")
    index = (root / "wiki" / "index.md").read_text()
    topics_section = index.split("## Topics")[1]
    assert topics_section.strip().splitlines() == ["| Topic | Description | Pages | Index |", "|-------|-------------|-------|-------|"]
    assert list((root / "wiki").glob("index-*.md")) == []
    assert "No topics yet" in (root / "wiki" / "overview.md").read_text()
    assert lint(root) == []


def test_new_refuses_non_empty_directory(tmp_path):
    root = tmp_path / "busy"
    root.mkdir()
    (root / "file.txt").write_text("x")
    with pytest.raises(SystemExit) as exit_info:
        run("new", "busy", str(root), "--scope", "x", "--topic", "t")
    assert exit_info.value.code == 2


def test_permissions_deny_other_wikis_and_registry(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    run("new", "a", str(a), "--scope", "A", "--topic", "t")
    run("new", "b", str(b), "--scope", "B", "--topic", "t")

    settings_a = json.loads((a / ".claude" / "settings.json").read_text())
    deny = settings_a["permissions"]["deny"]
    assert f"Read({permission_path(b)}/**)" in deny
    assert f"Edit({permission_path(b)}/**)" in deny
    assert not any(permission_path(a) in rule for rule in deny)
    assert "Bash(llm-wiki list:*)" in deny
    assert "Bash(llm-wiki convert:*)" in settings_a["permissions"]["allow"]


def test_permissions_cover_symlinked_spellings(tmp_path, monkeypatch):
    """A wiki reachable through a home-directory symlink is denied under both spellings."""
    home = tmp_path / "home"
    cloud = tmp_path / "cloud" / "Box"
    home.mkdir()
    cloud.mkdir(parents=True)
    (home / "Box").symlink_to(cloud)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    run("new", "a", str(tmp_path / "a"), "--scope", "A", "--topic", "t")
    run("new", "b", str(home / "Box" / "b"), "--scope", "B", "--topic", "t")

    deny = json.loads((tmp_path / "a" / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    assert "Read(~/Box/b/**)" in deny
    assert f"Read({permission_path(cloud / 'b')}/**)" in deny


def test_sync_keeps_user_rules_and_does_not_duplicate(tmp_path):
    a = tmp_path / "a"
    run("new", "a", str(a), "--scope", "A", "--topic", "t")
    settings_path = a / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text())
    settings["permissions"]["allow"].append("Bash(git status)")
    settings_path.write_text(json.dumps(settings))

    run("sync-permissions")
    run("sync-permissions")
    allow = json.loads(settings_path.read_text())["permissions"]["allow"]
    assert "Bash(git status)" in allow
    assert allow.count("Bash(llm-wiki lint:*)") == 1


@pytest.mark.parametrize("command", [["list"], ["open", "a"], ["new", "x", "/tmp/x", "--scope", "s"], ["sync-permissions"]])
def test_registry_commands_refused_inside_session(monkeypatch, command, capsys):
    monkeypatch.setenv("LLM_WIKI_ACTIVE", "a")
    with pytest.raises(SystemExit) as exit_info:
        run(*command)
    assert exit_info.value.code == 2
    assert "not available inside a wiki session" in capsys.readouterr().err


def test_open_execs_agent_in_wiki_with_active_env(tmp_path, monkeypatch):
    a = tmp_path / "a"
    run("new", "a", str(a), "--scope", "A", "--topic", "t")
    calls = {}
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(cli.os, "execvpe", lambda file, argv, env: calls.update(file=file, argv=argv, env=env))
    monkeypatch.setattr(cli.os, "chdir", lambda path: calls.update(cwd=path))

    run("open", "a", "--continue")
    assert calls["cwd"] == a.resolve()
    assert calls["argv"] == ["claude", "--continue"]
    assert calls["env"]["LLM_WIKI_ACTIVE"] == "a"


def test_lint_refuses_other_wiki_inside_session(make_wiki, monkeypatch):
    other = make_wiki("other")
    monkeypatch.setenv("LLM_WIKI_ACTIVE", "alpha")
    with pytest.raises(SystemExit) as exit_info:
        run("lint", str(other))
    assert exit_info.value.code == 2


def test_convert_refuses_file_outside_active_wiki(make_wiki, tmp_path, monkeypatch):
    root = make_wiki("alpha")
    outside = tmp_path / "elsewhere.pdf"
    outside.write_bytes(b"%PDF")
    monkeypatch.chdir(root)
    monkeypatch.setenv("LLM_WIKI_ACTIVE", "alpha")
    with pytest.raises(SystemExit) as exit_info:
        run("convert", str(outside))
    assert exit_info.value.code == 2


def test_register_requires_matching_identity(make_wiki):
    root = make_wiki("alpha")
    with pytest.raises(SystemExit):
        run("register", "beta", str(root))
    run("register", "alpha", str(root))
    assert load_registry() == {"alpha": root.resolve()}


NFC_NAME = "vårenergi"  # `å` composed
NFD_NAME = "vårenergi"  # `å` as `a` plus a combining ring, as macOS may supply it


def test_new_accepts_unicode_name_without_scope(tmp_path):
    root = tmp_path / "OilGas" / NFC_NAME
    run("new", NFD_NAME, str(root))

    assert load_registry() == {NFC_NAME: root.resolve()}
    assert f'[wikis."{NFC_NAME}"]' in (tmp_path / "config" / "wikis.toml").read_text(encoding="utf-8")
    assert f'name = "{NFC_NAME}"' in (root / "wiki.toml").read_text(encoding="utf-8")
    for identity in ("CLAUDE.md", "AGENTS.md"):
        assert f"This directory is the **{NFC_NAME}** wiki.\n" in (root / identity).read_text(encoding="utf-8")


def test_scope_is_written_when_given(tmp_path):
    root = tmp_path / "w"
    run("new", "w", str(root), "--scope", "Client notes")
    assert "This directory is the **w** wiki: Client notes\n" in (root / "CLAUDE.md").read_text()


@pytest.mark.parametrize(("name", "reason"), [
    ("Vårenergi", "uppercase 'V'"),
    ("vår_energi", "contains '_'"),
    ("vår energi", "contains ' '"),
    ("1vår", "starts with '1'"),
    ("Vår_energi", "contains '_'; it contains uppercase 'V'"),
])
def test_invalid_names_say_which_character(tmp_path, capsys, name, reason):
    with pytest.raises(SystemExit) as exit_info:
        run("new", name, str(tmp_path / "x"))
    assert exit_info.value.code == 2
    assert reason in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_unicode_topic_seeds_a_catalog(tmp_path):
    root = tmp_path / "w"
    run("new", "w", str(root), "--topic", "båtliv=Boats")
    assert (root / "wiki" / "index-båtliv.md").is_file()


def test_open_register_and_unregister_accept_either_spelling(tmp_path, monkeypatch):
    root = tmp_path / NFC_NAME
    run("new", NFC_NAME, str(root))
    calls = {}
    monkeypatch.setattr(cli.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(cli.os, "execvpe", lambda file, argv, env: calls.update(env=env))
    monkeypatch.setattr(cli.os, "chdir", lambda path: None)
    run("open", NFD_NAME)
    assert calls["env"]["LLM_WIKI_ACTIVE"] == NFC_NAME

    run("unregister", NFD_NAME)
    assert load_registry() == {}
    # A hand-written wiki.toml may hold the decomposed spelling.
    toml = root / "wiki.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(NFC_NAME, NFD_NAME), encoding="utf-8")
    run("register", NFC_NAME, str(root))
    assert load_registry() == {NFC_NAME: root.resolve()}


def test_session_guard_compares_names_in_one_spelling(tmp_path, monkeypatch):
    root = tmp_path / NFC_NAME
    run("new", NFC_NAME, str(root))
    monkeypatch.setenv("LLM_WIKI_ACTIVE", NFD_NAME)
    with pytest.raises(SystemExit) as exit_info:
        run("lint", str(root))
    assert exit_info.value.code == 0


def test_registry_with_bare_keys_still_loads(tmp_path):
    path = tmp_path / "config" / "wikis.toml"
    path.parent.mkdir(parents=True)
    path.write_text('[wikis.work]\npath = "/x/work"\n')
    assert load_registry() == {"work": Path("/x/work")}


def test_registry_with_one_name_in_two_spellings_is_refused(tmp_path):
    from llm_wiki.registry import WikiError

    path = tmp_path / "config" / "wikis.toml"
    path.parent.mkdir(parents=True)
    path.write_text(f'[wikis."{NFC_NAME}"]\npath = "/a"\n\n[wikis."{NFD_NAME}"]\npath = "/b"\n', encoding="utf-8")
    with pytest.raises(WikiError, match="twice"):
        load_registry()


def test_permissions_cover_both_unicode_spellings_of_a_path(tmp_path):
    import unicodedata

    a, b = tmp_path / "a", tmp_path / "Vår" / "b"
    run("new", "a", str(a))
    run("new", "b", str(b))
    deny = json.loads((a / ".claude" / "settings.json").read_text())["permissions"]["deny"]
    for form in ("NFC", "NFD"):
        assert f"Read({unicodedata.normalize(form, permission_path(b.resolve()))}/**)" in deny
