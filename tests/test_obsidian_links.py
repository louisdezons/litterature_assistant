from urllib.parse import parse_qs, urlparse

import pytest

from litterature_assistant.core import PipelineError
from litterature_assistant.paper_workspace import obsidian_note_url
from test_agent_backends import write_config


def test_registered_vault_link_needs_no_obsidian_directory(tmp_path):
    cfg = write_config(tmp_path, [('vault_dir = "vault"',
        'vault_dir = "vault/Scholar inbox"\nobsidian_vault = "registered-id"\nobsidian_vault_root = "vault"')])
    note = cfg["vault_dir"] / "2026-10-22" / "Résumé + results #1.md"
    url = obsidian_note_url(cfg, note)
    assert parse_qs(urlparse(url).query) == {
        "vault": ["registered-id"], "file": ["Scholar inbox/2026-10-22/Résumé + results #1.md"]}
    assert "%20%2B%20" in url and "%231.md" in url and "+" not in url


def test_vault_alias_resolves_to_registered_root(tmp_path):
    canonical = tmp_path / "CloudStorage" / "vault"
    canonical.mkdir(parents=True)
    (tmp_path / "alias").symlink_to(canonical, target_is_directory=True)
    cfg = write_config(tmp_path, [('vault_dir = "vault"',
        'vault_dir = "alias/Scholar inbox"\nobsidian_vault = "registered-id"\nobsidian_vault_root = "alias"')])
    note = tmp_path / "alias" / "Scholar inbox" / "Paper.md"
    assert cfg["obsidian_vault_root"] == canonical
    assert parse_qs(urlparse(obsidian_note_url(cfg, note)).query)["file"] == ["Scholar inbox/Paper.md"]
    assert parse_qs(urlparse(obsidian_note_url({}, note)).query)["path"] == [str(canonical / "Scholar inbox/Paper.md")]
    with pytest.raises(PipelineError, match="outside"):
        obsidian_note_url(cfg, tmp_path / "Other.md")


@pytest.mark.parametrize("options", [
    'obsidian_vault = "id"',
    'obsidian_vault_root = "vault"',
    'obsidian_vault = ""\nobsidian_vault_root = "vault"',
    'obsidian_vault = "id"\nobsidian_vault_root = "elsewhere"',
])
def test_invalid_vault_settings_are_rejected(tmp_path, options):
    with pytest.raises(PipelineError, match="Set both|must be inside"):
        write_config(tmp_path, [('vault_dir = "vault"', 'vault_dir = "vault"\n' + options)])
